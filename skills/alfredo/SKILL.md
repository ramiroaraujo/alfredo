---
name: alfredo
description: Query and follow up on Alfredo's pending items across the personal track (WhatsApp + Gmail → Reminders/Calendar) and the work track (Slack). Use when asked what's next / pending / due (today, this week, overdue), personal or work action items, amounts or spending, which birthday / who / where, "what needs a decision", or to drill into a specific item (#id) and optionally fetch its original message. Read-only — it never changes state.
---

# Alfredo query skill

Read-only querying of Alfredo's two SQLite databases. Surface what's pending and
drill into individual records. **Never write to the DB.** To change state
(close/dismiss), tell the user the exact CLI command instead (see Guardrails).

## Databases

- **Personal** (WhatsApp + Gmail): `~/.alfredo/alfredo.db`
- **Work** (Slack): `~/.alfredo/alfredo-work.db`

Open **read-only** and join `channels` for the human name. The `-readonly` flag
guarantees no writes; `-box` is just nicer output:

```bash
sqlite3 -readonly -box "$HOME/.alfredo/alfredo.db" "
SELECT i.id, i.kind, i.urgency, i.due_date, i.due_time, i.who, i.amount, i.title,
       c.name AS channel
FROM items i JOIN channels c ON c.id = i.channel_id
WHERE i.status IN ('open','pending_review')
ORDER BY (i.due_date IS NULL), i.due_date,
         CASE i.urgency WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END,
         i.id;"
```

That base query — **active items, soonest first, undated last** — is the
workhorse. Most questions are it plus one `WHERE` clause or a different DB.

## Vocabulary

- **`kind`**: `action` (needs the user to do/answer something) · `notice`
  (dated/relevant, no explicit ask) · `uncertain` (needs a decision; carries an
  `agent_question`) · `followup` (work only: awaiting a reply). `noise` is
  discarded by the pipeline and never stored.
- **`status`**: `open` · `pending_review` (an `uncertain` item awaiting triage) ·
  `done` · `dismissed` · `merged` (deduped into another item).
- **Active = `status IN ('open','pending_review')`** — the default universe for
  "what's pending / next". `done`/`dismissed`/`merged` are history.
- **Fields worth selecting**: `due_date` (`YYYY-MM-DD`, may be NULL), `due_time`
  (`HH:MM`), `location`, `amount`, `who`, `urgency` (`high|medium|low|none`),
  `is_event` (0/1), `agent_question`, `source_excerpt` (quoted original),
  `source_ref`. The work DB adds `ext_url` (the Slack permalink).
- **Track = which DB.** "personal" → `alfredo.db`; "work" → `alfredo-work.db`.
  If the user doesn't say, query **both** and present them clearly separated.

## Recipes (common)

All read-only. `$DB` is one of the two paths above. Full cookbook (filters by
who / location / amount / channel, work follow-ups, gotchas) → `reference.md`.

```bash
DB="$HOME/.alfredo/alfredo.db"   # or .../alfredo-work.db

# Due today
sqlite3 -readonly -box "$DB" "SELECT i.id,i.due_time,i.who,i.title,c.name channel
  FROM items i JOIN channels c ON c.id=i.channel_id
  WHERE i.status IN ('open','pending_review') AND i.due_date = date('now','localtime')
  ORDER BY i.due_time;"

# Due this week
sqlite3 -readonly -box "$DB" "SELECT i.id,i.due_date,i.who,i.title FROM items i
  WHERE i.status IN ('open','pending_review')
    AND i.due_date BETWEEN date('now','localtime') AND date('now','localtime','+7 days')
  ORDER BY i.due_date;"

# Overdue (open + past due)
sqlite3 -readonly -box "$DB" "SELECT i.id,i.due_date,i.who,i.title FROM items i
  WHERE i.status='open' AND i.due_date IS NOT NULL AND i.due_date < date('now','localtime')
  ORDER BY i.due_date;"

# Needs a decision (uncertain, awaiting triage)
sqlite3 -readonly -box "$DB" "SELECT i.id,i.title,i.agent_question FROM items i
  WHERE i.status='pending_review' ORDER BY i.due_date;"
```

Present results as a short summary **grouped by track**, each line carrying the
`#id`, due date/time, who, and a one-line title — not raw table dumps. The `#id`
lets the user drill in or run a CLI command.

## Drill into one item

The default answer comes from the row's own fields — no external calls.

```bash
sqlite3 -readonly -box "$HOME/.alfredo/alfredo.db" "
SELECT i.*, c.name AS channel, c.kind AS channel_kind, c.ext_id AS channel_ext_id
FROM items i JOIN channels c ON c.id = i.channel_id WHERE i.id = <ID>;"
```

Answer "which birthday / what address / how much / what time / who" from
`who`, `location`, `detail`, `amount`, `due_time`, `is_event`, `source_excerpt`,
`agent_question`. **If the needed field is empty, say so** and offer to fetch the
original.

**Fetch the original (only when the user asks, one record), by `channel_kind`:**

- **`whatsapp`** → `wacli messages show --chat "<channel_ext_id>" --id "<source_ref>" --json`
- **`email`** (Gmail) → `source_ref` is the RFC822 message-id; two steps:
  `gws-personal gmail messages list --params '{"q":"rfc822msgid:<source_ref>","maxResults":1}'`
  then `gws-personal gmail +read --id "<id>" --headers --format json`
- **work `slack`** → just open/show `ext_url` (the stored permalink). Deeper
  thread context needs `SLACK_BOT_TOKEN` (advanced; mention, don't require).

Never re-scan all channels — a drill-in touches exactly that one record's source.
See `reference.md` for the full fetch details.

## Guardrails

- **Read-only, always.** Every query uses `sqlite3 -readonly`; SELECT only. (The
  handle physically rejects writes: "attempt to write a readonly database".)
- **To change state, hand the user the command** — never edit the DB:
  - Personal: `alfredo item <id> done` / `alfredo item <id> dismiss`
  - Work: `alfredo work item <id> done` / `alfredo work item <id> dismiss`
- **No fabrication.** If a field is NULL/empty, say so and offer the source fetch.
- **Scoped fetch.** Fetching an original is per-record, never a broad re-scan.
- **Both tracks** when the track is unspecified, clearly separated.
