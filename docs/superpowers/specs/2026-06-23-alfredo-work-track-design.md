# Alfredo — Work track (Slack + Willow Gmail + ClickUp) — Design

> Extend Alfredo from a *family butler* to also surface **work** action items that Ramiro personally
> needs to take, from three Willow sources: Slack (primary), Willow Gmail (catch missed integration
> mail), and ClickUp (his tickets + available work). Same engine, **separate track**: own datastore,
> own classifier rubric, own output — the mature personal flow stays untouched. This phase covers
> **ingestion → DB only**; presentation (Reminders / dashboard / notifier) is deferred, exactly like
> the personal flow was built. Language: English (work context). Date: 2026-06-23.

## 1. Problem / goal

At work Ramiro has *few* real action items, but misses them because Slack is the only surface he checks
often. He wants a butler that watches three work sources and distills only what needs **his** action:

- **Slack** — primary. Things directed at him (@mentions, DMs) that he must answer/act on.
- **Willow Gmail** — secondary. He rarely checks it; integration partners email him there and he misses it.
- **ClickUp** — lower priority than Slack. His tickets that need movement or a response (esp. **QA
  feedback left as comments**), plus *available* unassigned work he might grab. He explicitly does **not**
  want ClickUp's notification feed — read ticket **state** directly instead.

The personal Alfredo already has the machinery (collector → classifier → store, watermarks, semantic
dedup, SQLite source of truth, CLI, test harness). Reuse it; don't rebuild it.

## 2. Decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| Coexistence | unified vs separate | **Separate track, shared engine.** Own DB/config/prompt, CLI `alfredo work …`. Personal flow untouched. |
| Datastore | one DB vs two | **Separate file** `~/.alfredo/alfredo-work.db`, shared schema + work columns (`ext_status`, `ext_url`). |
| Slack surface | breadth | **Directed at me**: @mentions (workspace-wide via `search.messages`) + DMs (`im`) + group DMs (`mpim`) + threads I'm active in. No broad channel sweep. |
| Gmail surface | breadth | **Addressed directly to me**: `in:inbox` where my work address is a direct To/Cc recipient; classifier filters. No curated domain list. |
| ClickUp source | feed vs state | **State query**, never the notification feed. Query my assigned open tickets + unassigned `ready for dev`. Reconcile each run (stateful, not append). |
| ClickUp buckets | which count | **All four** picked: *in my court*, *waiting on me*, *available to grab*, *downstream/handed off* — differentiated by **urgency**, not include/exclude, so real actions surface above mere tracking. |
| ClickUp detail | how much info | **Fetch recent comments** for action-bucket tickets → good detail. A light pass flags **unanswered questions/feedback (esp. QA)** directed at me → elevate to high-urgency `action`. |
| Auth | tokens | `SLACK_BOT_TOKEN` (actually a **user** token: `im/mpim/groups/channels:history`, `search:read`) + `CLICKUP_API_TOKEN`, both from **env**, never repo/toml. Gmail via `gws-willow`. |
| Output | this phase | **DB only** + `alfredo work items` / `alfredo work tickets` to inspect. Presentation deferred. |

## 3. Architecture

Shared modules are **parameterized by track**, not branched. A small `WorkContext` (DB path, config
loader, classifier prompt, enabled sources) selects work vs personal. Personal callers pass the existing
defaults; the work CLI passes the work context.

### 3.0 Datastore (`db.py`, `schema.sql`)

Work DB = `~/.alfredo/alfredo-work.db`, same `channels` / `items` / `watermarks` / `decisions` tables.
Two new **nullable** columns on `items`, applied only to the work DB (personal DB untouched):

- `ext_status TEXT` — ClickUp status (`in dev`, `ps feedback`, …) or NULL for messages.
- `ext_url TEXT` — ClickUp task URL or Slack message permalink (`chat.getPermalink`), for traceability.

`channels.kind` gains `slack` and `clickup` (`email` reused for Willow Gmail). `init_db(db_path,
work=False)` applies the work columns when `work=True`.

### 3.1 Config (`config.py` + `~/.alfredo/alfredo-work.local.toml`)

New `config.load_work()` + accessors (separate file, no overlap with personal toml). Keys to seed:

- `work_email = "you@example.com"`
- `slack_user_id = "U00000000"`, `slack_workspace = "your-workspace"`
- `clickup_team_id = "9013445150"`, `clickup_assignee_id = "87990708"`,
  `clickup_space = "90132571861"` (Product Development)
- `clickup_status_buckets` — the status→bucket map (editable, see §4), so Ramiro can re-bucket statuses
  without code changes.
- `gmail_willow_account_index` — for the Gmail traceability URL (`/mail/u/<n>/…`).
- Env binaries: reuse `ALFREDO_*_BIN`; add `gws-willow` as the work Gmail wrapper. Tokens read from
  `os.environ["SLACK_BOT_TOKEN"]` / `["CLICKUP_API_TOKEN"]` at call time (fail loudly if missing).

### 3.2 CLI (`cli.py`)

New `work` subcommand group mirroring personal commands, all targeting the work DB/config/sources:

| Command | Purpose |
|---------|---------|
| `alfredo work run [--no-...]` | Full work pipeline: discover → collect (Slack/Gmail/ClickUp) → classify → dedup → store/reconcile |
| `alfredo work items [--status]` | List work items (messages: action/notice/noise) |
| `alfredo work tickets [--bucket]` | List ClickUp-derived items grouped by status/bucket |
| `alfredo work channels [set …]` | List/triage discovered Slack conversations (tiers) |
| `alfredo work seed` | Seed the work channels/config and run once |

### 3.3 Source — Slack (`sources/slack.py`)

User-token Web API (`https://slack.com/api`). Two collection modes, both feeding `Candidate`:

1. **Conversations** (`im`, `mpim`): `conversations.list(types=im,mpim)` → discovery registers each as a
   channel (kind `slack`, tier `watch`). Per channel, `conversations.history(after=watermark_ts)`; for
   messages with replies, `conversations.replies`. Own messages (`user == slack_user_id`) included as
   context with `sender = SELF_SENDER` (the existing ack-signal trick) — never a source of action.
2. **Mentions** (pseudo-channel `slack:mentions`, tier `core`): `search.messages(query="<@U00000000>",
   after=watermark)` → each hit becomes a Candidate; capture origin channel name for context + thread via
   `conversations.replies`. Watermark = last search hit `ts`.

`Candidate`: `channel_kind="slack"`, `channel_ext_id`=conversation id (or `slack:mentions`), `source_ref`
= `<conversation>:<ts>` (unique), `sender`=resolved display name (`users.info` cached), `ts`=RFC3339 from
Slack `ts`, `text`/`excerpt`, plus `ext_url` = `chat.getPermalink`. Watermark per channel as usual.

### 3.4 Source — Willow Gmail (`sources/gmail.py`, parameterized)

Reuse the existing Gmail reader, parameterized by wrapper (`gws-willow`) and query builder. One channel
`email:willow-inbox` (kind `email`, tier `core`), watermark by date. Query: `in:inbox to:me` (Gmail
resolves `me` to the authed account) — restricts to mail where Ramiro is a direct recipient; classifier
decides action vs noise. Read/parse/date-normalization logic unchanged from personal. `ext_url` = Gmail
`rfc822msgid` search link (Fase-4 style) using `gmail_willow_account_index`.

### 3.5 Source — ClickUp (`sources/clickup.py`) — stateful, not append

REST (`https://api.clickup.com/api/v2`), one channel `clickup:product-dev` (kind `clickup`, tier `core`).
**No watermark** — each run re-reads current state and reconciles:

1. **My tickets**: `GET /team/{team}/task?assignees[]={me}&include_closed=false&subtasks=true` (paged).
2. **Available**: `GET /team/{team}/task?statuses[]=ready%20for%20dev` filtered to those with **no
   assignee**, in the **current sprint** (the sprint list under the configured space whose date range
   contains today).
3. For each ticket → map `status` → bucket → base urgency (§4). `source_ref` = ticket id, `title` =
   ticket name, `ext_status` = status, `ext_url` = ticket url, `due_date` from ClickUp `due_date`.
4. **Comment enrichment** (action buckets only — *in my court* + *waiting on me*): `GET
   /task/{id}/comment`; if there are comments newer than the last run / newer than Ramiro's last comment,
   feed them to the ClickUp pass (§3.6) for a good `detail` summary + pending-question detection.

ClickUp items **bypass the message classifier** — state is the truth.

### 3.6 Classifier (`classifier.py` + `classifier_work_prompt.md`)

Separate work prompt; same chunked `claude -p` machinery (`strip_anthropic_key=True`). Two roles:

- **Messages (Slack/Gmail)** — rubric: `action` = needs Ramiro's response/decision/work (answer a
  mention/DM, reply to a work email, do/decide something asked of him); `notice` = dated work event
  (meeting/deadline) without explicit action; `noise` = FYI/automated/social/handled-by-others; `uncertain`
  → `pending_review` (conservative — when unsure, don't guess). Context injected: "You are Ramiro
  (you@example.com, Slack @you), a developer at Willow." `SELF_SENDER` messages signal the
  ask is already handled → lower urgency / `noise`.
- **ClickUp comment pass** — input: ticket title/status + recent comments. Output per ticket:
  `{detail_summary, pending_response: bool, question}`. `pending_response=true` (e.g. unanswered QA
  feedback or a question addressed to Ramiro) → kind `action`, urgency `high`, `detail` = the question.

### 3.7 Store, lifecycle & reconcile (`store.py`)

- Messages: `apply_verdicts` as today (insert by `(channel_id, source_ref)`), semantic `deduper` reused
  for Slack/Gmail (same ask via mention + DM → one item). Statuses: `pending_review|open|done|dismissed|merged`.
- **ClickUp reconcile** (new, mirrors the reminders reconcile): upsert one item per current action-bucket
  ticket (keyed by ticket id); any existing `open` ClickUp item whose ticket is **no longer in an action
  bucket** (moved on / closed / reassigned away) → auto-`done` (with a `decisions` audit row). Downstream
  & available items are refreshed in place. No LLM, no dedup needed (1:1 with ticket id).

### 3.8 Pipeline (`alfredo work run`)

```
discover (Slack convos)  →  collect (Slack msgs + mentions, Gmail, ClickUp state+comments)
   →  classify (messages; ClickUp comment pass)  →  dedup (messages only)
   →  store + ClickUp reconcile  →  advance watermarks (messages)
```

## 4. Item model — kinds, urgency, buckets

ClickUp **status → bucket → (kind, base urgency)** (lives in `clickup_status_buckets`, editable):

| Bucket | Statuses | kind | urgency |
|--------|----------|------|---------|
| In my court | `to do`, `ready for dev`, `in dev`, `in progress`, `in design` | action | medium |
| Waiting on me | `ps feedback`, `ps review`, `final review`, `bug` (+ any ticket with pending QA/question comment) | action | high |
| Available to grab | unassigned `ready for dev` (current sprint) | notice | low |
| Downstream / handed off | `ready for qa staging`, `ready for testing pr env`, `testing in pr env`, `testing in preprod`, `ready to deploy preprod`, `ready for production`, `a/b testing` | notice | low (track) |

Message urgency: Slack `action` → **high** (directed at me); Gmail `action` → **medium**. Cross-source
ranking: Slack ≥ Gmail ≥ ClickUp at equal kind (ClickUp is explicitly lowest priority), except a ClickUp
`pending_response` (QA/question) which is genuinely time-sensitive → high.

## 5. Privacy / security

- Tokens (`SLACK_BOT_TOKEN`, `CLICKUP_API_TOKEN`) read from env only — never written to repo, toml, DB,
  or logs. The token has broad read scope (DMs, private channels); the work DB stores only distilled
  items + excerpts, same as personal.
- Work config (ids, email) lives in `~/.alfredo/alfredo-work.local.toml` (untracked). Tests are 100%
  synthetic (fake ids/tokens, mocked HTTP/CLI), matching the personal-track convention.

## 6. Testing (fakes, no real data)

- `sources/slack.py`: history/search/replies parsing from fixture JSON; `SELF_SENDER` for own messages;
  watermark advance; permalink capture.
- `sources/gmail.py` (willow variant): `to:me` query built; willow wrapper invoked; reuse parse tests.
- `sources/clickup.py`: bucket mapping from fixture tasks; unassigned-available filter; comment fetch;
  reconcile (ticket leaves bucket → item `done`); 1:1 keying (no dup).
- `classifier`: work prompt placeholders resolve; ClickUp comment pass returns `pending_response`.
- `store`: ClickUp reconcile auto-done + audit row; deduper runs on messages only, not ClickUp.
- `cli`: `alfredo work run` end-to-end with all three sources mocked; `work items` / `work tickets`.

## 7. Out of scope (later phases)

- **Presentation** — Reminders (separate "Work" list?), notifier, or dashboard. Deferred by decision;
  this phase ends at the DB.
- Real-time Slack (socket mode / events) — batch only for now.
- ClickUp **writes** (moving statuses, replying to comments) — read-only this phase.
- Curated Slack channel sweep (beyond directed-at-me) — easy add later via the tier system.
- Calendar/meeting extraction from work `notice`.

## 8. Relationship to the personal track

Reuses: `Candidate`/`Runner` types, `classifier` chunking + `claude -p` invocation, `deduper`, `store`
upsert + watermarks, `db` schema/migration, `shell`, CLI scaffolding, the test-fixture pattern. Adds:
`WorkContext` parameterization, three work sources, a work classifier prompt + ClickUp comment pass, the
ClickUp reconcile, two nullable item columns, and the `alfredo work …` subcommands. Personal DB, prompt,
notifier, and Reminders sync are not modified.
