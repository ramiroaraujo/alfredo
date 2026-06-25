# Alfredo — Reminders Sync (Phase 2) — Design

> Integrate Alfredo's action-item output with **Mac Reminders**: a dedicated
> "Alfredo" list with **two-way** sync, urgency as priority. Replaces pushing actions over
> WhatsApp (which is left only for "to review"). Design doc; the implementation plan is separate.
> Date: 2026-06-21. Decisions made in a brainstorming session with the user.

## 1. Objective

Have Alfredo's **action items** (`kind=action`, `status=open`) automatically show up in a
dedicated Mac Reminders list, with a date and urgency level, and have **completing/deleting** a reminder
there reflect back into Alfredo (SQLite remains the source of truth). It is the evolution of the
`notifier` step and of the handoff seam "dated notices → events".

## 2. Decisions made (locked)

| # | Decision | Choice |
|---|----------|--------|
| What gets synced | scope to Reminders | **Only `action` (open).** Notices → future calendar; uncertain → review queue (WhatsApp/DB). |
| List | dedicated vs base | **Dedicated list "Alfredo"** (not the default "Reminders"), created by code. |
| Direction | one-way vs two-way | **Two-way**: complete reminder → item `done`; delete reminder → item `dismissed`. Reminders is the real work interface. |
| Tooling | osascript / EventKit / CLI | **reminders-cli** (`keith/reminders-cli`). Verified it supports everything: `new-list`, `add --priority --due-date --notes`, `show --format json --include-completed` (emits `externalId`, `isCompleted`, etc.), `complete`/`delete` by **externalId**. |
| Urgency | mechanical vs LLM | **Judged by the classifier** (new field `urgency`: none/low/medium/high) → `--priority`. |
| WhatsApp note | role after Reminders | **Only "to review"**: counts `pending_review` (uncertain) + notices with an upcoming date. Actions no longer go over WhatsApp. |

Open points resolved with a default (revisable): `[alfredo:<id>]` marker at the foot of the reminder's
notes (visible, acceptable); push with no special ordering (by id); the already-classified items without `urgency`
(the 13 from the seed) go with priority `none`, without re-classifying (YAGNI).

## 3. Architecture

New `reminders_sync` step in the pipeline, after `store` and before (or instead of) the action push in the
`notifier`:

```
discover → collect → classify (+urgency) → store (+urgency)
  → reminders_sync (ensure_list · reconcile · forward-CLI · push)
  → notify (WhatsApp: only uncertain + notices with an upcoming date)
```

### 3.1 Module `alfredo/reminders.py`

Single responsibility: talk to `reminders` (CLI) behind the injectable `run` (just like wacli/gws →
testable with fakes, without touching the real app). Interface:

- `LIST_NAME = "Alfredo"`
- `ensure_list(*, run) -> None` — if "Alfredo" is not in `reminders show-lists`, run `reminders new-list "Alfredo"`. Idempotent.
- `add_reminder(*, title, notes, due_date, due_time, priority, run) -> None` — `reminders add "Alfredo" "<title>" --notes "<notes>"` + `--due-date "<date>"` if present + `--priority <none|low|medium|high>`. (Note: `add` does not return the externalId; the mapping is resolved by a marker in the notes, see §3.3.)
- `list_reminders(*, run) -> list[dict]` — `reminders show "Alfredo" --format json --include-completed` → parses to `[{external_id, is_completed, notes, title}]` (the `externalId`/`isCompleted`/`notes` fields from the JSON).
- `complete_reminder(external_id, *, run) -> None` — `reminders complete "Alfredo" <external_id>`.
- `delete_reminder(external_id, *, run) -> None` — `reminders delete "Alfredo" <external_id>`.

`run` defaults to `alfredo.shell.run_cmd` (without `strip_anthropic_key`). Configurable binary
`config.REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")`.

### 3.2 Data changes (idempotent migration)

`db.init_db` runs, in addition to `schema.sql`, a migration that adds columns to `items` if they are missing
(checking `PRAGMA table_info(items)`):

- `reminder_id TEXT` — the reminder's `externalId` (NULL until known).
- `reminder_synced_at TEXT` — timestamp of the first push (NULL = not pushed).
- `urgency TEXT` — `none|low|medium|high` (from the classifier; NULL on old items → treated as `none`).

The classifier adds `urgency` to the rubric (`classifier_prompt.md`), to the `Verdict` (field `urgency: str = "none"`)
and to the mapping in `_classify_chunk`. `store.apply_verdicts` persists `urgency`.

### 3.3 Mapping item ↔ reminder (key to the two-way)

`reminders add` does not return the created reminder's externalId. To map robustly (survives
reordering/editing in Reminders), **a marker is embedded in the notes**:

```
notes = "<detail>\n\nvía <channel>\n[alfredo:<item_id>]"
```

In `list_reminders`, from each reminder we parse `[alfredo:<id>]` out of `notes` → a map
`item_id → {external_id, is_completed}`. This gives everything needed without depending on the return value of `add`.
The first time a reminder for an item is seen, `items.reminder_id` is backfilled with its `external_id`
(for forward ops without a re-show).

### 3.4 Logic of `reminders_sync(conn, *, run)`

1. **`ensure_list(run=run)`**.
2. **`map = list_reminders(run=run)`** indexed by `item_id` (from the marker).
3. **Reconcile (reverse)** — for each item with `reminder_synced_at IS NOT NULL` and `status='open'`:
   - in `map` and `is_completed` → `store.mark_item(item_id, "done")`.
   - **not** in `map` (deleted in Reminders) → `store.mark_item(item_id, "dismissed")`.
   - in `map` and not completed → nothing (and backfill `reminder_id` if it was missing).
4. **Forward of actions via CLI** — for each item `status='done'` or `'dismissed'` that has a `reminder_id`
   and still shows up in `map` without being reflected: `done` → `complete_reminder`; `dismissed` → `delete_reminder`.
5. **Push (forward)** — for each item `status='open'`, `kind='action'`, `reminder_synced_at IS NULL`:
   `add_reminder(...)` with title/notes/date/priority; set `reminder_synced_at = now`.

Order: reconcile before push (so we don't re-push what was just reconciled). The push only touches items without
`reminder_synced_at`, so it is idempotent across runs.

### 3.5 Urgency → priority

The classifier's `urgency` → reminders-cli's `--priority` flag (accepts `none|low|medium|high` directly):

| urgency | --priority |
|---|---|
| high | high |
| medium | medium |
| low | low |
| none / NULL | none |

### 3.6 Reminder contents

- **title** = `item.title`.
- **notes** = `item.detail` (if present) + a `vía <channel.name>` line + a `[alfredo:<item_id>]` line.
- **due-date** = `item.due_date` + `item.due_time` if present (a format reminders-cli accepts, e.g. `"2026-06-25 09:00"`); no date → no `--due-date`.
- **priority** = from `urgency` (§3.5).

### 3.7 Change in `notifier`

`build_digest` stops counting actions; now it only counts: `pending_review` (uncertain) + `notice` items that are `open` with
a `due_date` within `DUE_SOON_DAYS`. If both are zero → None (sends no note). E.g.:
`📋 3 to review · 1 notice due soon (Year-end ceremony)`.

## 4. Setup and risks

- **New dependency**: `brew install keith/formulae/reminders-cli` (external CLI, like wacli/gws). The
  runtime is no longer "stdlib + wacli/gws only" and adds `reminders`.
- **TCC (Reminders permission)**: reminders-cli uses EventKit → on the first run macOS asks for permission
  to access Reminders. Interactive: 1 prompt. **Headless (LaunchAgent)**: the permission must already be
  granted for the binary/process; if it fails, `reminders_sync` catches the error and logs a clear message
  (does not break the rest of the pipeline). Tested manually before wiring up the cron (Task 12 of Phase 1, deferred).
- **Reminders purges old completed items**: if you complete a reminder and Reminders purges it before the next
  run, reconcile would see it as "deleted" → `dismissed` instead of `done`. Low risk with a cadence of
  2x/day (completed items persist for hours). Mitigation: `--include-completed` brings them in while they exist.

## 5. Error isolation

`reminders_sync` must not abort the pipeline if `reminders`/TCC fails: wrap in try/except, log, and
continue with `notify`. (General improvement: today `run_pipeline` does not isolate errors per step; here the
pattern is introduced for the Reminders step.)

## 6. Testing

`reminders` edge behind `run` (fakes with CLI/JSON output). Unit tests:
- `ensure_list`: creates only if missing (fake `show-lists` with/without "Alfredo").
- `list_reminders`: parses the JSON + extracts `[alfredo:<id>]` from the notes field.
- reconcile: given a fake list state, the correct items move to `done`/`dismissed`/stay.
- forward-CLI: done/dismissed item with a live reminder → `complete`/`delete` by external_id.
- push: only `open action` items without `reminder_synced_at` → `add` with the correct title/date/priority; marks synced.
- urgency→priority: mapping of the 4 levels.
- classifier: `urgency` parsed from the verdict; default `none`.
- notifier: digest excludes actions, counts uncertain + upcoming notices.
- real `reminders`: only in a manual/integration check (create list, push, complete, reconcile).

## 7. Out of scope (Phase 2)

- Notices → Calendar events (future, separate spec).
- Real-time sync (here it's batch 2x/day; reconcile is per run).
- Re-classifying old items to backfill `urgency`.
- Editing a reminder's title/notes and reflecting it back (only complete/delete are two-way).

## 8. Relationship to Phase 1

Built on top of the Phase 1 pipeline (validated: seed of 596 candidates → 45 items). The cron (Task 12 of
Phase 1) is deferred until Phase 2 is finished, to wire the LaunchAgent only once with the final pipeline
(which includes `reminders_sync` and the trimmed `notify`). Merge to main when closing Phase 2.
