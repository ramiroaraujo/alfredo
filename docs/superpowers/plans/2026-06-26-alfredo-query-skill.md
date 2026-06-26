# `alfredo` Query Skill — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a read-only Claude skill, versioned in this repo at `skills/alfredo/` and shippable via the `skills` CLI, that answers conversational questions about Alfredo's pending items across both tracks and drills into individual records.

**Architecture:** A knowledge skill (no application code): `SKILL.md` (lean: connection, vocabulary, common recipes, drill-in playbook, guardrails) + `reference.md` (full query cookbook + per-source fetch). The "tests" are empirical: every SQL recipe is run **read-only** against the live DBs and must return sensibly without error; the skill must be discoverable/installable via `npx skills`.

**Tech Stack:** Markdown skill files; `sqlite3 -readonly`; live DBs `~/.alfredo/alfredo.db` (personal) and `~/.alfredo/alfredo-work.db` (work); `wacli` / `gws-personal` / Slack permalink for source fetch; `npx skills` (vercel-labs/skills) for distribution.

## Global Constraints

- **Read-only.** Every DB access uses `sqlite3 -readonly`. No `UPDATE`/`INSERT`/`DELETE`. State changes are out of scope — the skill points the user to `alfredo item <id> done|dismiss` (personal) / `alfredo work item <id> done|dismiss` (work).
- **Layout for `skills` CLI:** the skill lives at `skills/alfredo/SKILL.md` (+ `reference.md`) at repo root. SKILL.md frontmatter MUST have `name: alfredo` (lowercase) and a `description` (with trigger phrases). The whole dir ships on install.
- **Vocabulary (English):** `kind` ∈ `action|notice|uncertain|followup` (`noise` never stored); `status` ∈ `open|pending_review|done|dismissed|merged`; **"active" = `status IN ('open','pending_review')`**; `urgency` ∈ `high|medium|low|none`; `due_date` is `YYYY-MM-DD` (nullable), `due_time` `HH:MM`.
- **Always join channels:** `FROM items i JOIN channels c ON c.id = i.channel_id` for the human channel name (and `c.ext_id`/`c.kind` for source fetch).
- **Both DBs share the core schema;** work DB adds `ext_status, ext_url (Slack permalink), dm_channel, dm_ts, dm_closed_at`.
- **Drill-in is row-fields-first;** fetch the original source only on explicit request, scoped to that one record.
- **Commit style:** end commit messages with the Co-Authored-By + Claude-Session trailers.

---

### Task 1: Scaffold the skill + valid frontmatter, confirm discovery

**Files:**
- Create: `skills/alfredo/SKILL.md`

**Produces:** a discoverable skill stub with the connection + vocabulary sections that later tasks extend.

- [ ] **Step 1: Create `skills/alfredo/SKILL.md` with frontmatter + skeleton**

```markdown
---
name: alfredo
description: Query and follow up on Alfredo's pending items across the personal track (WhatsApp + Gmail → Reminders/Calendar) and work track (Slack). Use when asked what's next / pending / due (today, this week, overdue), personal or work action items, amounts/spending, which birthday / who / where, "needs a decision", or to drill into a specific item (#id) and optionally fetch its original message. Read-only — it never changes state.
---

# Alfredo query skill

Read-only querying of Alfredo's two SQLite databases. Surfaces pending items and
drills into individual records. To CHANGE state (close/dismiss), tell the user the
exact CLI command — never write to the DB.

## Databases (open read-only)

- Personal: `~/.alfredo/alfredo.db`  (WhatsApp + Gmail)
- Work:     `~/.alfredo/alfredo-work.db`  (Slack)

Always read-only, always join channels for the human name:

​```bash
sqlite3 -readonly -box "$HOME/.alfredo/alfredo.db" "
SELECT i.id, i.title FROM items i JOIN channels c ON c.id=i.channel_id LIMIT 1;"
​```

## Vocabulary

- `kind`: `action` (needs you to do/answer something) · `notice` (dated/relevant,
  no explicit ask) · `uncertain` (needs a decision; has `agent_question`) ·
  `followup` (work: you're awaiting a reply). `noise` is discarded, never stored.
- `status`: `open` · `pending_review` (uncertain, awaiting triage) · `done` ·
  `dismissed` · `merged` (deduped into another item).
- **Active = `status IN ('open','pending_review')`** — the default universe.
- Useful fields: `due_date` (YYYY-MM-DD, nullable), `due_time` (HH:MM), `location`,
  `amount`, `who`, `urgency` (high/medium/low/none), `is_event` (0/1),
  `agent_question`, `source_excerpt`, `source_ref`. Work adds `ext_url` (Slack permalink).

See `reference.md` for the full query cookbook and source-fetch commands.

## Recipes

(added in Task 2)

## Drill into one item

(added in Task 3)

## Guardrails

(added in Task 4)
```

(Note: the `​` zero-width marks around the inner ```bash fence are only to show
nesting here — write a normal ```bash fence in the actual file.)

- [ ] **Step 2: Verify the connection snippet works (read-only) against the live DB**

Run:
```bash
sqlite3 -readonly -box "$HOME/.alfredo/alfredo.db" "SELECT i.id,i.title FROM items i JOIN channels c ON c.id=i.channel_id LIMIT 1;"
```
Expected: one row prints, no error.

- [ ] **Step 3: Verify the skill is discoverable by the `skills` CLI**

Run:
```bash
cd /Users/ramiroaraujo/Development/alfredo && npx -y skills@latest add ./skills/alfredo --dry-run 2>&1 | head -20 || npx -y skills@latest list 2>&1 | head
```
Expected: the CLI recognizes `skills/alfredo` as a valid skill (valid frontmatter `name`+`description`); no "invalid SKILL.md / missing frontmatter" error. (If `--dry-run` is unsupported, a non-global `add` into a scratch dir or `list` after a local add confirms discovery — do NOT global-install yet.)

- [ ] **Step 4: Commit**

```bash
git add skills/alfredo/SKILL.md
git commit -m "$(printf 'feat(skill): scaffold alfredo query skill (frontmatter + connection)\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_01Gt3WChw9UmdoH46jbx18pZ')"
```

---

### Task 2: Query recipes — validate against live DBs, then write them

**Files:**
- Create: `skills/alfredo/reference.md`
- Modify: `skills/alfredo/SKILL.md` (fill the `## Recipes` section)

**Consumes:** the connection snippet + vocabulary from Task 1.
**Produces:** the recipe cookbook the drill-in playbook (Task 3) builds on.

- [ ] **Step 1: Validate the base "active" recipe (read-only) on BOTH DBs**

Run (personal, then repeat with `alfredo-work.db`):
```bash
sqlite3 -readonly -box "$HOME/.alfredo/alfredo.db" "
SELECT i.id,i.kind,i.status,i.urgency,i.due_date,i.due_time,i.who,i.amount,i.title,c.name AS channel
FROM items i JOIN channels c ON c.id=i.channel_id
WHERE i.status IN ('open','pending_review')
ORDER BY (i.due_date IS NULL), i.due_date,
         CASE i.urgency WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END, i.id;"
```
Expected: rows print, dated items first (ascending), then undated; no SQL error. Note any column that's entirely NULL — still fine.

- [ ] **Step 2: Validate the date-scoped + filter variants (read-only)**

Run each; expected: no error, plausible subset (some may be empty depending on data):
```bash
DB="$HOME/.alfredo/alfredo.db"
# Today
sqlite3 -readonly "$DB" "SELECT id,due_date,title FROM items WHERE status IN ('open','pending_review') AND due_date = date('now','localtime');"
# This week
sqlite3 -readonly "$DB" "SELECT id,due_date,title FROM items WHERE status IN ('open','pending_review') AND due_date BETWEEN date('now','localtime') AND date('now','localtime','+7 days') ORDER BY due_date;"
# Overdue
sqlite3 -readonly "$DB" "SELECT id,due_date,title FROM items WHERE status='open' AND due_date IS NOT NULL AND due_date < date('now','localtime') ORDER BY due_date;"
# Needs a decision
sqlite3 -readonly "$DB" "SELECT id,title,agent_question FROM items WHERE status='pending_review';"
# Spending / amounts
sqlite3 -readonly "$DB" "SELECT id,amount,who,location,due_date,title FROM items WHERE status IN ('open','pending_review') AND amount IS NOT NULL;"
# By who / by channel (LIKE)
sqlite3 -readonly "$DB" "SELECT id,who,title FROM items i WHERE status IN ('open','pending_review') AND who LIKE '%a%' LIMIT 5;"
# Work follow-ups (work DB) + permalink
sqlite3 -readonly "$HOME/.alfredo/alfredo-work.db" "SELECT id,title,ext_url FROM items WHERE status='open' AND kind='followup';"
```
Expected: every statement runs without error.

- [ ] **Step 3: Write `skills/alfredo/reference.md` (full cookbook)**

Write a cookbook with these sections, each containing the validated SQL above and one line of when-to-use:
1. **Base active query** (the workhorse, with the urgency `CASE` ordering).
2. **Date scopes:** today / this week / overdue (the exact `WHERE` additions).
3. **Filters:** by `kind`, `who LIKE`, `location LIKE`, `urgency`, channel (`c.name LIKE`), `is_event=1`.
4. **Needs a decision:** `status='pending_review'`, select `agent_question`.
5. **Spending/amounts:** `amount IS NOT NULL`, select `amount,who,location,due_date`.
6. **Work follow-ups:** work DB, `kind='followup'`, select `ext_url`.
7. **Track note:** personal vs work = which DB file; run both and label when unscoped.
8. **Gotchas:** `due_date` nullable (undated items sort last via `(due_date IS NULL)`); dates compared as text `YYYY-MM-DD`; use `date('now','localtime')`.

- [ ] **Step 4: Fill `## Recipes` in `SKILL.md` (the common 4–5, lean)**

Put the base active query, today, this week, overdue, and needs-a-decision inline
in SKILL.md (with `sqlite3 -readonly`), and add: "Full cookbook (filters by who /
location / amount / channel, work follow-ups, gotchas) → `reference.md`." Default
presentation: a short conversational summary grouped by track, each line carrying
`#id`, due date/time, who, and a one-line title — not raw table dumps.

- [ ] **Step 5: Commit**

```bash
git add skills/alfredo/SKILL.md skills/alfredo/reference.md
git commit -m "$(printf 'feat(skill): add validated query recipes + reference cookbook\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_01Gt3WChw9UmdoH46jbx18pZ')"
```

---

### Task 3: Drill-in playbook + per-source fetch — validate, then write

**Files:**
- Modify: `skills/alfredo/SKILL.md` (fill `## Drill into one item`)
- Modify: `skills/alfredo/reference.md` (add the source-fetch section)

**Consumes:** the recipes (Task 2). **Produces:** the follow-up behavior.

- [ ] **Step 1: Validate the single-item row query (read-only)**

Pick a real id from Task 2 output and run:
```bash
sqlite3 -readonly -box "$HOME/.alfredo/alfredo.db" "
SELECT i.*, c.name AS channel, c.kind AS channel_kind, c.ext_id AS channel_ext_id
FROM items i JOIN channels c ON c.id=i.channel_id WHERE i.id = 1;"
```
Expected: the full row + channel name/kind/ext_id; confirm `who`, `location`,
`detail`, `amount`, `source_excerpt`, `agent_question` are visible (this is the
default answer for "which birthday / what address / how much").

- [ ] **Step 2: Validate the on-request source fetch for each kind**

WhatsApp (use a real `channel_ext_id` JID + `source_ref` MsgID from a `whatsapp`-kind channel):
```bash
wacli messages show --chat "<channel_ext_id>" --id "<source_ref>" --json | head -40
```
Expected: JSON with the original message (`Text`/`DisplayText`), or `success:false` if purged.

Slack (work): the permalink is already stored — just show `ext_url`:
```bash
sqlite3 -readonly "$HOME/.alfredo/alfredo-work.db" "SELECT id,ext_url FROM items WHERE ext_url IS NOT NULL LIMIT 1;"
```
Expected: a `https://…slack.com/archives/…` URL to open.

Gmail (channel kind `email`; `source_ref` is the RFC822 message-id):
```bash
gws-personal gmail messages list --params '{"q":"rfc822msgid:<source_ref>","maxResults":1}'
# then read the returned id:
gws-personal gmail +read --id "<id>" --headers --format json | head -40
```
Expected: the listing returns one id, and `+read` returns the message. (If no
`email`-kind item with a usable ref exists, note that and skip the live run.)

- [ ] **Step 3: Write the drill-in playbook into `SKILL.md`**

Document the two-step playbook:
- **Step 1 (default):** run the single-item row query, answer from `detail`,
  `location`, `who`, `amount`, `due_time`, `is_event`, `source_excerpt`,
  `agent_question` + channel. If the needed field is empty, say so and offer Step 2.
- **Step 2 (only on explicit request, one record):** branch on `channel_kind` →
  `whatsapp`: `wacli messages show --chat <channel_ext_id> --id <source_ref> --json`;
  `email`: the `gws-personal` rfc822msgid search → `+read`; work `slack`: show `ext_url`
  (advanced: thread via Web API — needs `SLACK_BOT_TOKEN`; mention, don't require).
  Never re-scan all channels.

- [ ] **Step 4: Add the source-fetch commands section to `reference.md`** (the exact commands from Step 2, with the `channel_kind` → command mapping and the Gmail two-step note).

- [ ] **Step 5: Commit**

```bash
git add skills/alfredo/SKILL.md skills/alfredo/reference.md
git commit -m "$(printf 'feat(skill): add drill-in playbook + per-source fetch\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_01Gt3WChw9UmdoH46jbx18pZ')"
```

---

### Task 4: Guardrails, read-only proof, local install, trigger check

**Files:**
- Modify: `skills/alfredo/SKILL.md` (fill `## Guardrails`)

- [ ] **Step 1: Write the `## Guardrails` section in `SKILL.md`**

Content: read-only (always `sqlite3 -readonly`, SELECT only); to change state, tell
the user `alfredo item <id> done|dismiss` (personal) or `alfredo work item <id>
done|dismiss` (work); never fabricate — empty field → say so and offer the source
fetch; source fetch is per-record, never a broad re-scan; when the track is
unspecified, query both DBs and present results clearly separated by track.

- [ ] **Step 2: Prove the read-only handle rejects a write**

Run:
```bash
sqlite3 -readonly "$HOME/.alfredo/alfredo.db" "UPDATE items SET title=title WHERE id=1;" ; echo "exit=$?"
```
Expected: errors with "attempt to write a readonly database" and non-zero exit — confirms the guardrail.

- [ ] **Step 3: Install locally via the `skills` CLI and confirm it lists**

Run:
```bash
cd /Users/ramiroaraujo/Development/alfredo
npx -y skills@latest add ./skills/alfredo -g
npx -y skills@latest list 2>&1 | grep -i alfredo
```
Expected: install succeeds; `alfredo` appears in the global skills list (`~/.claude/skills/alfredo/` exists with `SKILL.md` + `reference.md`).

- [ ] **Step 4: Confirm it triggers**

In a fresh Claude Code prompt, type `/alfredo` (should appear) and ask a natural
query ("what's pending this week?"). Expected: the skill activates and produces a
grouped, read-only summary. (Manual check — note the result.)

- [ ] **Step 5: Commit**

```bash
git add skills/alfredo/SKILL.md
git commit -m "$(printf 'feat(skill): add guardrails; verify read-only + skills-CLI install\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>\nClaude-Session: https://claude.ai/code/session_01Gt3WChw9UmdoH46jbx18pZ')"
```

---

## Self-Review notes

- **Spec coverage:** §3 connection → Task 1; §4 vocabulary → Task 1; §5 recipes → Task 2; §6 drill-in/fetch → Task 3; §7 guardrails + read-only proof → Task 4; §8 structure/distribution (layout, frontmatter, npx install) → Tasks 1 & 4; §10 verification → validation steps in every task.
- **No new app code;** `skills/` is a new top-level dir, isolated from the `alfredo/` package and `pytest` (`testpaths=["tests"]`).
- **Not TDD** in the unit-test sense — this is a knowledge artifact; the analog is running every recipe/command read-only against the live DBs and proving the read-only + install guarantees. Intentional deviation from the template.
- **Push** (and committing this plan + the spec) is left to the user — the repo's rule is to push only when asked.
