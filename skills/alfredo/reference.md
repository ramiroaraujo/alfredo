# Alfredo query skill — reference

Full query cookbook and source-fetch details. All reads use `sqlite3 -readonly`.
`$DB` is `~/.alfredo/alfredo.db` (personal) or `~/.alfredo/alfredo-work.db` (work).

## Schema (items)

Core columns (both DBs): `id, channel_id, kind, status, title, detail, due_date,
due_time, location, amount, who, confidence, agent_question, source_ref,
source_excerpt, reminder_id, reminder_synced_at, urgency, source_ts, is_event,
calendar_event_id, calendar_synced_at, created_at, updated_at, done_at`.

Work DB adds: `ext_status, ext_url` (Slack permalink), `dm_channel, dm_ts,
dm_closed_at`.

`channels`: `id, kind ('whatsapp'|'email'|'slack'), ext_id (JID / domain / Slack
id), name, tier`.

## 1. Base active query (the workhorse)

```sql
SELECT i.id, i.kind, i.status, i.urgency, i.due_date, i.due_time,
       i.who, i.location, i.amount, i.title, c.name AS channel
FROM items i JOIN channels c ON c.id = i.channel_id
WHERE i.status IN ('open','pending_review')
ORDER BY (i.due_date IS NULL), i.due_date,
         CASE i.urgency WHEN 'high' THEN 0 WHEN 'medium' THEN 1
                        WHEN 'low' THEN 2 ELSE 3 END, i.id;
```

Active items, dated soonest-first, undated last, then by urgency.

## 2. Date scopes

Add to the base `WHERE` (dates are text `YYYY-MM-DD`; use local time):

- **Today:** `AND i.due_date = date('now','localtime')`
- **This week:** `AND i.due_date BETWEEN date('now','localtime') AND date('now','localtime','+7 days')`
- **Overdue:** `AND i.status='open' AND i.due_date IS NOT NULL AND i.due_date < date('now','localtime')`
- **Next N days:** `… '+N days'` in the upper bound.

## 3. Filters

- **By kind:** `AND i.kind = 'action'` (or `notice`/`uncertain`/`followup`)
- **By who:** `AND i.who LIKE '%<name>%'`
- **By location/place:** `AND i.location LIKE '%<place>%'`
- **By urgency:** `AND i.urgency = 'high'`
- **By channel:** `AND c.name LIKE '%<channel>%'`
- **Events only (calendar):** `AND i.is_event = 1`

## 4. Needs a decision

```sql
SELECT i.id, i.title, i.agent_question, i.due_date, c.name AS channel
FROM items i JOIN channels c ON c.id = i.channel_id
WHERE i.status = 'pending_review'
ORDER BY (i.due_date IS NULL), i.due_date;
```

These are `uncertain` items the pipeline flagged — surface `agent_question`.

## 5. Spending / amounts

```sql
SELECT i.id, i.amount, i.who, i.location, i.due_date, i.title, c.name AS channel
FROM items i JOIN channels c ON c.id = i.channel_id
WHERE i.status IN ('open','pending_review') AND i.amount IS NOT NULL
ORDER BY (i.due_date IS NULL), i.due_date;
```

## 6. Work follow-ups (work DB)

```sql
SELECT i.id, i.title, i.due_date, i.ext_url
FROM items i
WHERE i.status = 'open' AND i.kind = 'followup'
ORDER BY (i.due_date IS NULL), i.due_date;
```

Things the user is awaiting a reply on; `ext_url` is the Slack permalink to the
original ask.

## 7. Counts / overview

```sql
SELECT status, kind, count(*) FROM items
WHERE status IN ('open','pending_review') GROUP BY status, kind ORDER BY status, kind;
```

## 8. Drill into one item

```sql
SELECT i.*, c.name AS channel, c.kind AS channel_kind, c.ext_id AS channel_ext_id
FROM items i JOIN channels c ON c.id = i.channel_id WHERE i.id = <ID>;
```

Answer from the row's own fields first (`who`, `location`, `detail`, `amount`,
`due_time`, `is_event`, `source_excerpt`, `agent_question`). Fetch the original
only on request (next section).

## 9. Fetch the original message (on request, one record)

Branch on `channel_kind` from the drill-in row:

- **`whatsapp`:**
  ```bash
  wacli messages show --chat "<channel_ext_id>" --id "<source_ref>" --json
  ```
  Returns the original message JSON (`Text`/`DisplayText`/`Timestamp`), or
  `{"success": false}` if the message was purged.

- **`email`** (Gmail) — `source_ref` is the RFC822 message-id, so look it up,
  then read it:
  ```bash
  gws-personal gmail messages list --params '{"q":"rfc822msgid:<source_ref>","maxResults":1}'
  gws-personal gmail +read --id "<returned id>" --headers --format json
  ```

- **work `slack`:** the permalink is already stored in `ext_url` — open/show it.
  For full thread text (advanced) you need `SLACK_BOT_TOKEN` and the Web API
  (e.g. `alfredo.sources.slack.fetch_conversation_tail`); only do this if asked.

## 10. Gotchas

- `due_date` is nullable — many `notice` items have no date. Sort undated last
  with `ORDER BY (i.due_date IS NULL), i.due_date`.
- Dates are compared as text in `YYYY-MM-DD`; always anchor "today" with
  `date('now','localtime')`, not UTC.
- Binaries are env-overridable in `alfredo/config.py` (`ALFREDO_WACLI_BIN`,
  `ALFREDO_GWS_BIN`); defaults are `wacli` and `gws-personal`.
- To change item state, use the CLI (`alfredo item <id> done|dismiss`,
  `alfredo work item <id> done|dismiss`) — this skill never writes.
