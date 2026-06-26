# Design: `alfredo` query skill

**Date:** 2026-06-26
**Status:** approved (pending spec review)

## 1. Goal

A read-only Claude **skill** that lets Ramiro ask, conversationally, about his
Alfredo items across both tracks — "what's next / pending / due today",
"how much / where" (amount/location), "personal or work action items" — and
**drill into any record** ("which birthday is this? what's the address?"),
fetching the original source message only when asked.

It is a **knowledge skill** (no new application code): it teaches the agent
where the databases are, the schema/vocabulary, a set of query recipes, and a
follow-up playbook. All reads; no writes.

## 2. Decisions (locked)

| # | Decision | Choice |
|---|---|---|
| Actions | query-only vs mutate | **Query + follow-up only.** Read-only SELECTs. Closing an item stays in the existing CLI (`alfredo item <id> done\|dismiss`, `alfredo work item <id> …`). |
| Follow-up depth | how far drill-in reaches | **Row fields first; fetch original on request.** Answer from the row's own fields by default; fetch the original WhatsApp/Slack/Gmail message for that one record only when explicitly asked. |
| Name | skill / slash command | **`alfredo`** (e.g. `/alfredo what's due today`). |
| Source & distribution | where it lives / how it ships | **Versioned in this repo at `skills/alfredo/`** and distributed via the `skills` CLI ([vercel-labs/skills](https://github.com/vercel-labs/skills)). Installed with `npx skills add ramiroaraujo/alfredo/alfredo -g` (global), the full GitHub tree URL, or the local checkout while iterating. |

## 3. Databases & connection

- Personal: `~/.alfredo/alfredo.db`. Work: `~/.alfredo/alfredo-work.db`.
- Open **read-only**: `sqlite3 'file:'"$HOME"'/.alfredo/alfredo.db?mode=ro' -header -column "<SELECT…>"`.
- Always join channels for the human name:
  `FROM items i JOIN channels c ON c.id = i.channel_id`.
- The two DBs share the core `items` schema; the work DB adds `ext_status`,
  `ext_url` (Slack permalink), `dm_channel`, `dm_ts`, `dm_closed_at`.

## 4. Vocabulary (English, post-translation)

- `kind`: `action` (needs a personal action) · `notice` (dated/relevant, no ask)
  · `uncertain` (needs a decision; has `agent_question`) · `followup`
  (work: awaiting a reply) · (`noise` is discarded, never stored).
- `status`: `open` · `pending_review` (uncertain, awaiting triage) · `done` ·
  `dismissed` · `merged` (deduped into another).
- **"Active" = `status IN ('open','pending_review')`** — the default universe
  for "what's pending / next".
- Other fields: `due_date` (`YYYY-MM-DD`, may be null), `due_time` (`HH:MM`),
  `location`, `amount`, `who`, `urgency` (`high\|medium\|low\|none`),
  `is_event` (0/1), `source_excerpt` (quoted original snippet),
  `source_ref` (WhatsApp MsgID / Gmail message-id), `agent_question`.

## 5. Query recipes (representative; full cookbook in `reference.md`)

Date math uses local time: `date('now','localtime')`.

- **What's next / active** (default), grouped by track, due first, then urgency:
  ```sql
  SELECT i.id,i.kind,i.status,i.title,i.due_date,i.due_time,i.urgency,i.who,c.name AS channel
  FROM items i JOIN channels c ON c.id=i.channel_id
  WHERE i.status IN ('open','pending_review')
  ORDER BY (i.due_date IS NULL), i.due_date,
           CASE i.urgency WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END;
  ```
- **Today**: `… AND i.due_date = date('now','localtime')`.
- **This week**: `… AND i.due_date BETWEEN date('now','localtime') AND date('now','localtime','+7 days')`.
- **Overdue**: `… AND i.status='open' AND i.due_date < date('now','localtime')`.
- **By track**: choose the personal or work DB (or run both and label).
- **By kind / who / location / urgency / channel**: add the matching `WHERE`.
- **Needs a decision**: `… AND i.status='pending_review'` (surface `agent_question`).
- **Work awaiting follow-ups**: work DB, `… AND i.kind='followup'`; show `ext_url`.
- **Spending / amounts**: filter `amount IS NOT NULL`; show `amount`, `who`, `location`.

Default presentation: a short conversational summary grouped by track, not raw
rows; include `#id` so the user can reference an item for drill-in or the CLI.

## 6. Follow-up / drill-in playbook

**Step 1 — row fields (default).** Select the full row for the referenced `#id`
(plus channel name) and answer from `detail`, `location`, `who`, `amount`,
`due_time`, `is_event`, `source_excerpt`, `agent_question`. This covers most
follow-ups ("which kid / what address / how much / what time"). If the needed
field is empty, say so and offer to fetch the original.

**Step 2 — fetch original (only on request), scoped to that one record** via
`source_ref` and the channel's `ext_id`:
- **WhatsApp** (channel kind `whatsapp`): `wacli messages show --chat <c.ext_id> --id <i.source_ref> --json`.
- **Slack** (work): open / show `i.ext_url` (the stored permalink); deeper thread
  context via the Web API thread fetch if asked.
- **Gmail** (channel kind `email`): read via `gws` by message-id
  (`gws gmail messages list` with an `rfc822msgid:` query → `gws gmail +read --id <id>`),
  since `source_ref` stores the RFC822 Message-ID.

Never re-scan all channels; a drill-in touches exactly the one record's source.

## 7. Guardrails

- **Read-only.** Only SELECTs; open the DB in `?mode=ro`. To change state, the
  skill tells the user the exact CLI command (`alfredo item <id> done|dismiss`).
- **No fabrication.** If a field is null/empty, say so; offer Step 2.
- **Scoped fetch.** Source fetch is per-record, never a broad re-scan.
- **Both tracks** shown when the track is unspecified, clearly separated;
  scopeable to personal or work on request.

## 8. Skill structure & distribution

Lives in the repo (versioned), following the `skills`-CLI flat layout
(`skills/<name>/SKILL.md`, walked one level deep). The **whole directory** is
copied on install, so bundled files ship too.

`skills/alfredo/`:
- `SKILL.md` — frontmatter with **`name: alfredo`** (lowercase, the CLI's
  unique id) and a **`description`** carrying the trigger phrases ("what's
  next/pending/due, today/this week/overdue, personal/work action items,
  amounts/spending, which birthday/address, follow up on an item"). Body:
  overview, the read-only connection snippet, vocabulary, the common recipes,
  and the drill-in playbook (kept lean).
- `reference.md` — the full query cookbook and per-source fetch commands,
  loaded on demand to keep `SKILL.md` short.

No `.claude-plugin/` manifest is needed; the flat `skills/` layout is
auto-discovered. Adding a top-level `skills/` directory does not collide with
the `alfredo/` Python package, `tests/`, or `pytest` config.

**Install (vercel-labs/skills CLI):**
- After push: `npx skills add ramiroaraujo/alfredo/alfredo -g` (global, to
  `~/.claude/skills/`), or the full tree URL
  `https://github.com/ramiroaraujo/alfredo/tree/main/skills/alfredo`.
- While iterating locally: `npx skills add ./skills/alfredo -g` from the repo.
- Updating: re-run `npx skills add … -g` to pull the latest version.

## 9. Non-goals

- No mutations / state changes (delegated to the existing CLI).
- No new application code in `alfredo/`.
- No broad re-scan of channels during follow-up.
- Not a replacement for the pipeline; it only reads what the pipeline produced.

## 10. Verification

- Run each recipe (active / today / this week / overdue / needs-decision /
  work follow-ups / by-who / amounts) read-only against the live DBs and confirm
  sensible, correctly-grouped output with `#id`s.
- Confirm a drill-in on a real `#id` answers from row fields, and that an
  on-request WhatsApp/Slack/Gmail fetch returns the original for that record.
- Confirm the read-only handle rejects a write (sanity: an `UPDATE` via the
  `?mode=ro` handle errors).
- Confirm the skill triggers on natural phrasings ("what's pending this week",
  "any work follow-ups", "what's the address for #1").
- Confirm distribution: `skills/alfredo/SKILL.md` frontmatter is valid; the
  skill is discoverable and installable via `npx skills add ./skills/alfredo -g`
  (local) and appears in `npx skills list`; a `/alfredo` invocation works after
  install.
