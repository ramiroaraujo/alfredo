# Work Notifier — Slack self-DM with ✅-reaction-to-done

**Date:** 2026-06-24
**Status:** Design approved, ready for implementation plan
**Branch:** `alfredo-work-track`

## Goal

Surface open **work** action items (Slack track) into Ramiro's Slack **self-DM**,
one clickable message per item, and let reactions on those messages drive
completion: ✅ → `done`, ❌ → `dismissed`. No new infrastructure — reuses the
existing 4×/day + broad work-run cadence and the user xoxp token.

## Context

The work pipeline (`alfredo/work/pipeline.py::run_work_pipeline`) already does:
collect → classify → dedup → `apply_verdicts` → advance watermarks, then a guarded
follow-up pass. Items live in the **work DB** (`~/.alfredo/alfredo-work.db`), kinds
`accion` / `dudoso` / `seguimiento`, status `open` / `done` / `dismissed` / `merged`.
Presentation has been deferred until now.

The **personal** flow is the precedent (do not modify it):
- `alfredo/notifier.py` → one-line digest ping to the WhatsApp self-note.
- `alfredo/reminders_sync.py` → each `accion` becomes a **Mac Reminder** (the
  completable surface); ticking the reminder reconciles the item to `done`. Carries
  a `[alfredo:<id>]` marker and a Gmail link built from `rfc822msgid`.

This spec gives the **work** flow its own completable surface — Slack instead of Mac
Reminders — because work context and links live in Slack.

### Why ✅-reaction and not native Slack tasks

Slack's native interactive elements (Block Kit buttons / `checkboxes`, Slack Lists)
fire an interaction payload to a **request URL**, which requires an always-on public
HTTPS endpoint (a Slack app with an interactivity server). That is disproportionate
infrastructure for a single-user personal tool. An **emoji reaction** is read back
through the same polling we already run (`reactions.get`), needs **zero server**, and
is the exact analog of "tick the Mac Reminder → item done".

## Decisions (resolved during brainstorming)

| Question | Decision |
|---|---|
| Surface | Slack **self-DM** (resolved via `conversations.open(users=<self id>)`) |
| Completion mechanism | **Emoji reaction**, read via `reactions.get` on the stored message ts |
| Reaction vocabulary | ✅ (`white_check_mark`) → `done`; ❌ (`x`) → `dismissed` |
| Scope (what posts) | **All open items**: `accion` + `seguimiento` + `dudoso` |
| Message granularity | **One message per item** (required to react per-item) |
| Cadence | Piggyback the existing work-run cadence; no new scheduling |

## Architecture

New module **`alfredo/work/notifier.py`**. The personal `alfredo/notifier.py` is
untouched. All Slack I/O goes through new helpers in `alfredo/sources/slack.py`.

### New Slack helpers (`alfredo/sources/slack.py`)

All use the existing `_http` urllib wrapper + the user token; no new dependencies.

- `resolve_self_dm(*, user_id, token, http=_http) -> str`
  `conversations.open(users=user_id)` → returns the DM channel id. (Self-DM: opening
  a conversation with your own user id returns your personal "messages to yourself"
  channel.)
- `post_message(channel, text, *, token, http=_http) -> str`
  `chat.postMessage` → returns the message `ts`. `unfurl_links=false`,
  `unfurl_media=false` to keep messages compact.
- `get_reactions(channel, ts, *, token, http=_http) -> list[dict]`
  `reactions.get(channel, timestamp, full=true)` → returns the message's `reactions`
  list (`[{name, users:[...], count}]`); `[]` if none / message gone.
- `update_message(channel, ts, text, *, token, http=_http) -> None`
  `chat.update` → used by the close pass to strike-through a closed item.

`get_permalink(channel, message_ts, ...)` already exists (v2-2) and is reused.

### Schema (work DB only)

Add to the `WORK_ITEM_COLUMNS` migration tuple in `alfredo/config.py` (today
`("ext_status","TEXT"), ("ext_url","TEXT")`):

```python
("dm_channel", "TEXT"),   # self-DM channel the item was posted to
("dm_ts",      "TEXT"),   # ts of the posted message (identity for reactions/update)
("dm_closed_at","TEXT"),  # set once the message has been strike-through annotated
```

`dm_ts IS NULL` ⇒ never posted. `dm_closed_at IS NULL` on a closed item ⇒ message not
yet annotated.

### Store helpers (`alfredo/store.py`)

- `mark_dm_posted(conn, item_id, *, channel, ts)` — set `dm_channel`, `dm_ts`.
- `mark_dm_closed(conn, item_id)` — set `dm_closed_at=datetime('now')`.
- `items_to_post(conn) -> rows` — `status='open'` AND `dm_ts IS NULL`, kinds in
  (`accion`,`seguimiento`,`dudoso`). Joins channel name; selects
  `id, kind, title, detail, source_ref, source_ts, ext_url, channel`.
- `items_awaiting_reaction(conn) -> rows` — `status='open'` AND `dm_ts IS NOT NULL`
  (id, dm_channel, dm_ts).
- `items_to_annotate_closed(conn) -> rows` — `status IN ('done','dismissed','merged')`
  AND `dm_ts IS NOT NULL` AND `dm_closed_at IS NULL` (id, dm_channel, dm_ts, title).

Completion itself reuses the existing `store.mark_item(conn, id, 'done'|'dismissed')`
(already writes a `decisions` audit row).

### Notifier module (`alfredo/work/notifier.py`)

```python
WHITE_CHECK = "white_check_mark"   # ✅ → done
X_MARK      = "x"                  # ❌ → dismissed

def notify_work(conn, *, token=None, http=slack._http, run=run_cmd,
                now=None) -> dict:
    # 1. reconcile_reactions  (open + posted → read reactions → done/dismissed)
    # 2. annotate_closed      (closed + posted + not annotated → strike-through)
    # 3. post_new             (open + unposted → post one message, store dm_ts)
    return {"posted": p, "done": d, "dismissed": x, "annotated": a}
```

Order matters: reconcile first (so a just-reacted item closes), then annotate, then
post new. Each of the three steps is independently wrapped so one Slack error logs and
skips that item without aborting the rest (same posture as the per-channel guard in
`collect_work`).

#### Message format

```
{emoji} [{kind}] {title}
{detail}
vía {channel} · {dd/mm HH:MM}
🔗 {permalink}
```

- `{emoji}`: 📋 for `accion`, 🔎 for `dudoso`, ↩️ for `seguimiento`.
- `{detail}` line omitted when empty.
- Time: `source_ts` → `dd/mm HH:MM` in `America/Argentina/Buenos_Aires` (reuse the
  `_local_hhmm` logic from `reminders_sync`; omit the line when ts is naive/absent).
- `🔗 {permalink}`: `ext_url` if present (seguimiento always has it); otherwise split
  `source_ref` on the **last** `:` → `(channel_id, ts)`, call
  `slack.get_permalink(channel_id, ts)`, and **cache** the result back into `ext_url`
  via a small `store.set_ext_url(conn, id, url)` so it is computed once. Omit the line
  if no link can be built.
- Gmail / ClickUp links: a `_extra_links(item)` helper returns `[]` today (Slack-only
  sources). It is the seam where Gmail (`rfc822msgid`) and ClickUp task URLs attach
  when those sources land — explicitly out of scope here, present only as a stub.

#### Completion (reconcile_reactions)

For each open posted item: `get_reactions(dm_channel, dm_ts)`. If a reaction named
`white_check_mark` includes `self_user_id` in its `users` → `mark_item(id,'done')`.
Else if `x` includes `self_user_id` → `mark_item(id,'dismissed')`. ✅ wins if both
present. `self_user_id = config.work_slack_user_id()`.

#### Close annotation (annotate_closed)

For each closed, posted, unannotated item: `update_message(dm_channel, dm_ts, ...)`
re-rendering the body with a `~strikethrough~` title and a leading ✅/✖️ marker
(✅ for done, ✖️ for dismissed/merged), keeping the permalink line. Then
`mark_dm_closed(id)`. This covers both reaction-driven and CLI-driven closes, so the
self-DM always reflects state.

#### Idempotency / first run

`post_new` only posts items with `dm_ts IS NULL`, so re-runs never duplicate. The first
run posts the entire current open backlog (including `dudoso`) as a burst. Posting is
serialized; on a `429`/rate-limit the Slack call already retries with backoff (confirm
in `_http`; if absent, the post loop sleeps and retries the same item). A large first
burst is expected and acceptable.

### Pipeline wiring (`alfredo/work/pipeline.py`)

After the existing guarded follow-up pass, add a guarded notifier pass.
`run_work_pipeline` gains a `notify: bool = True` parameter; the result dict gains a
`notify` sub-dict built from a distinct local to avoid shadowing the flag:

```python
notify_res = {"posted":0,"done":0,"dismissed":0,"annotated":0}
if notify:
    try:
        notify_res = notifier.notify_work(conn, token=token, http=http, run=run, now=now)
    except Exception as e:
        print(f"notifier pass falló: {e}", file=sys.stderr)
# ... return {..., "notify": notify_res}
``` `_cmd_work_run` passes `notify=not args.no_notify` — wiring the
existing `--no-notify` flag (currently a no-op) to actually skip the pass. CLI prints
`posteados={posted} hechos={done} descartados={dismissed}`.

## Error handling

- Every per-item Slack call (post, reactions, update) is individually guarded: log to
  stderr and continue; one bad item never aborts the pass.
- The whole notifier pass is wrapped in `pipeline.run_work_pipeline` so a network
  failure self-heals on the next scheduled run (same posture as the follow-up pass).
- A deleted self-DM message → `reactions.get`/`chat.update` returns `message_not_found`;
  treat as "nothing to do" for that item (it stays open, no `dm_ts` reset — it simply
  won't reconcile; acceptable, the item is still visible via CLI).

## Testing (100% synthetic)

No real Slack ids, emails, channel names, or tokens in tests. Use `U_TEST`, `C9`,
`D1`, etc., and a fake `http` callable returning canned Slack JSON. Cover:

- `resolve_self_dm` returns the DM channel id from a stubbed `conversations.open`.
- `post_message` returns ts; `get_reactions` parses the reactions list; `update_message`
  sends the expected payload.
- Message format: each kind's emoji/label, detail-omitted case, BA-time rendering,
  `ext_url` reuse vs `source_ref` split+permalink+cache, link omitted when unbuildable.
- `reconcile_reactions`: ✅-by-self → done; ❌-by-self → dismissed; ✅ beats ❌; a
  reaction by *another* user id is ignored; no reaction → unchanged.
- `annotate_closed`: a done item with `dm_ts` and null `dm_closed_at` is updated once
  and not re-updated on a second pass.
- `post_new`: posts only unposted open items, stores `dm_ts`; re-run posts nothing.
- Pipeline: notifier pass runs after the follow-up pass; a raised Slack error is
  swallowed and the run still returns; `notify=False` skips it.

## Out of scope

- Gmail and ClickUp **sources** (the `_extra_links` stub is the only seam).
- Native Slack interactive buttons / checkboxes / Slack Lists (rejected: needs a server).
- Editing a posted message when the underlying item's title/detail changes (only the
  close annotation updates a message). A YAGNI re-sync-on-edit can come later if needed.
- Threading, grouping, or a digest header message — one flat message per item.
- Any change to the personal `notifier.py` / `reminders_sync.py`.

## Security constraints (binding)

- The Slack token is read from the environment (`SLACK_BOT_TOKEN`) only. It is **never**
  written to the repo, a toml, the DB, or logs.
- Real Slack/Willow identifiers (user id, workspace, emails, channel names) live only in
  the untracked `~/.alfredo/alfredo-work.local.toml`. Tests use synthetic ids exclusively.
- The notifier writes to **Ramiro's own self-DM** only — it never posts into shared
  channels or other users' DMs.
