# Alfredo — Semantic dedup (Phase 3) — Design

> Collapse multiple messages about the same action into **a single** item/reminder. Today the classifier
> makes one item per message and, with chunking, one thread (e.g. the 7th-grade kiosk) generates several
> duplicate items. Resolves the "dedup by title similarity" that the handoff anticipated and the MVP deferred.
> Date: 2026-06-21. Decisions from a brainstorming session.

## 1. Problem

The classifier emits one item per message and classifies in chunks of 50, so messages from the same thread fall
into different chunks and each one creates its item. Real result (run of 06/21): 3 duplicate clusters in
the "Alfredo" list in Reminders:
- 7th-grade kiosk: 4 items (sign up / sign up Leo / there's room…) → should be 1.
- Beltrán day camp: 2 items (decide enrollment / confirm attendance) → 1.
- Vote for Osos gift: 3 items (vote / one vote per family / votes missing) → 1.

The current dedup is only exact by `(channel_id, source_ref)` (same message). What's missing is **semantic**
dedup (same action, different text).

## 2. Decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| Merge result | what the single item is | **Merge: 1 item with the best of each** (most specific title, a date if any message brings one, highest urgency, consolidated detail). |
| Across runs | new messages about an already-open action | **Update the existing one** (refresh fields + re-sync its reminder). |
| Retroactive | dupes that already exist | **Clean them up too**, via the `alfredo dedupe` command (one-time). |
| Mechanism | how it's detected | **Dedup step with an LLM** (understands semantic equivalence + consolidates fields). |
| Scope | what gets compared | **Per channel**, only `kind='action'` items. (Notices = FYI, extensible later.) |
| Safety | golden rule | **Conservative**: when in doubt, do NOT merge (better a dup than losing a distinct action). Never merges across different `kind`s. |
| Cadence | when it runs | New-vs-existing dedup: **automatic in `run`**. Full re-dedup of existing ones: **`alfredo dedupe` command** (not on every run, to avoid overpaying). |

## 3. Architecture

### 3.1 Module `alfredo/deduper.py`

Makes the semantic judgment via LLM (`claude -p`, same pattern as the classifier: behind the injectable
`run`, `strip_anthropic_key=True`, envelope parsing). Two public functions:

- `resolve(conn, verdicts, *, run) -> ResolveResult` — **per-run** dedup. Groups the `Verdict`s with
  `kind='action'` by channel; for each channel with new candidates, it joins the new ones + the existing `open`
  `action` items of that channel and makes 1 LLM clustering call. Returns:
  - `new_items: list[Verdict]` — one consolidated Verdict per new cluster (fields = the best of the cluster; `source_ref` = that of the cluster's representative message).
  - `updates: list[Update]` — `{item_id, title, detail, due_date, due_time, urgency}` for existing items that a new message refreshes.
  - The `Verdict`s that aren't `action` (notice/uncertain) pass straight through, untouched.
- `dedupe_existing(conn, *, run) -> int` — **retroactive** cleanup. Per channel, it clusters the current `open`
  `action` items among themselves; each cluster of >1 → picks a survivor, consolidates its fields, and marks
  the others as `merged`. Returns how many were merged.

Shared internal helper: `_cluster(items, *, run) -> list[Cluster]` — the LLM call that receives items with
ids/indices + titles/details and returns the groups with consolidated fields. Prompt in
`alfredo/deduper_prompt.md`. Instructed to be conservative (does not group unless it's clear it's the same action).

### 3.2 Flow in `run_pipeline`

```
classify → deduper.resolve → store (insert new_items / apply updates)
  → reminders_sync (push new ones · re-sync the updated ones) → notify
```

`deduper.resolve` is inserted between `classify` and the store, wrapped in try/except (if the dedup LLM fails,
it falls back to the no-dedup behavior: insert the verdicts as-is — degradation, not a crash).

### 3.3 Store / schema

- New item state: **`merged`** (lifecycle: `open` → `merged` when absorbed into another). Distinct from
  `dismissed` so as not to contaminate the "noise" learning. The `merged` item stores in `decisions`
  `kind='merge'` (with note `merged_into:<id>`).
- `store.apply_resolve(conn, cands, result)` (or an extension of the store path):
  - `new_items` → normal insert (with `urgency`), one item per cluster.
  - `updates` → `update_item_fields(conn, item_id, **fields)`: updates title/detail/date/urgency and
    **triggers a re-sync** by setting `reminder_synced_at = NULL` (keeping `reminder_id` so that
    reminders_sync deletes the old reminder before recreating).
- `store.mark_merged(conn, item_id, into_id)` — status `merged` + decision `kind='merge'`.

### 3.4 reminders_sync — re-sync of updated items

reminders-cli does not edit priority/date (only text). To "update" a reminder it is **deleted and recreated**.
This is unified with the existing push via the `reminder_synced_at IS NULL` flag:

```
for each open/action item with reminder_synced_at IS NULL:
    if item.reminder_id:            # old reminder (from an update) → delete it first
        delete_reminder(reminder_id); set_reminder_id(id, NULL)
    add_reminder(...)               # create with the current (consolidated) fields
    mark_reminder_pushed(id)        # synced_at = now
```

For `merged` items: forward-CLI already deletes their reminder (non-open status + live reminder → delete),
reusing the existing path (extend the forward to include `merged` in addition to `dismissed`).

### 3.5 CLI

- `alfredo dedupe` — runs `deduper.dedupe_existing` over all channels (retroactive cleanup), then
  runs `reminders_sync` to delete the reminders of the `merged` ones. Prints how many it merged.
- `alfredo run` — no interface changes; internally it now goes through `deduper.resolve`.

## 4. LLM model and cost

- Model: `config.CLASSIFIER_MODEL` (Sonnet 4.6), same headless path.
- Cost: +1 call per channel with activity per run (~$0.05 each). Typical 1–3 channels/run → +$0.1–0.3.
- `dedupe_existing` (one-time): 1 call per channel with open items → ~$0.3 total, once.

## 5. Conservatism and safety

- The prompt instructs: group ONLY clearly equivalent actions (the same concrete task); when in doubt,
  leave them separate. Under-merging is preferable to losing a distinct action.
- Never merges across different `kind`s nor across different channels.
- The merge is the only destructive operation: the `merged` ones stay in the DB (auditable), they are not deleted; only
  their reminder is deleted. They can be reviewed with `alfredo items --status merged`.

## 6. Testing

LLM edge behind `run` (fakes that return cluster JSON). Cases:
- `resolve`: 4 verdicts from the same thread (kiosk) → 1 consolidated new_item (specific title, max urgency).
- `resolve`: a new message that matches an existing open item → 1 `update` (no new_item).
- `resolve` conservative: 2 distinct actions → 2 items (does not merge).
- `resolve`: notice/uncertain pass straight through, untouched.
- `dedupe_existing`: 3 open items from the same cluster → 1 survivor + 2 `merged`.
- store: `update_item_fields` sets synced_at=NULL keeping reminder_id; `mark_merged` status+decision.
- reminders_sync: item with synced_at NULL + reminder_id → delete old + add new; `merged` → delete.
- run_pipeline: isolation (deduper fails → falls back to inserting verdicts without dedup, no crash).

## 7. Out of scope (Phase 3)

- Dedup of `notice` (FYI; extensible by reusing the same deduper with `kind='notice'`).
- Cross-channel dedup (the same action announced in two groups).
- Undoing a merge (un-merge). The `merged` ones stay auditable but with no reversal command.
- Embeddings / similarity without an LLM.

## 8. Relationship to previous phases

Built on top of Phase 1 (classifier/store) + Phase 2 (reminders_sync). The retroactive cleanup
(`alfredo dedupe`) resolves the ~9 current dupes in the "Alfredo" list. The cron (2x/day) already runs `run`,
which now includes the automatic dedup.
