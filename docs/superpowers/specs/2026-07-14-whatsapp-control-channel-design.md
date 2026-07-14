# WhatsApp Control Channel — Design

- **Date:** 2026-07-14
- **Status:** Approved (brainstorm) — pending implementation plan
- **Topic:** Interactive Claude Code sessions driven by WhatsApp "message to self"

## 1. Motivation

Today Alfredo runs on fixed launchd schedules (personal track 2×/day, work track
4×/day). There is no way to ask Alfredo something *right now* or to make an ad-hoc
change without waiting for the next cron or opening a terminal.

We want a **control channel**: Ramiro writes a message to his own WhatsApp
"message to yourself" chat, and a durable background process interprets it as a
prompt to a persistent Claude Code session running in the Alfredo repo. That
session can answer queries and — with confirmation — change configuration or the
Alfredo application itself. It is effectively an interactive Claude Code session
reachable from the phone, with the same power a local session has.

## 2. Goals / Non-goals

**Goals**
- Near-real-time, interactive command/response over the self-chat (no waiting for cron).
- Persistent, multi-turn conversation (context carries across messages).
- Full capability (read, edit files, run bash, change config, modify Alfredo)
  **gated by a human confirmation for destructive actions**.
- Durable: survives reboots/crashes without a terminal open.
- Loop-safe: never reprocesses its own replies or Alfredo's digest notifications.

**Non-goals (v1)**
- Streaming/partial progress (we send an ack + final result; live confirm prompts
  double as progress signal).
- A "yes to all for this command" batch approval.
- Auto-reset of the conversation by age/turn count.
- Push transport via `wacli sync --follow`/webhook (v1 polls).
- Multi-user / anyone-but-me triggering (explicitly out — trigger is the self-chat only).

## 3. Locked decisions

| Decision | Choice | Rationale |
|---|---|---|
| Session model | **Durable bridge daemon** (`claude -p --resume <sid>`) | Survives reboot; context lives in the session id, not a process; no open terminal required. |
| Trigger | **Symbol prefix** (default `.`) on self-chat messages | Loop-safe (digest + daemon replies never carry the prefix); scopes intent (personal notes-to-self are ignored). |
| Permissions | **Two-tier with WhatsApp confirmation** | Safe ops auto-run; destructive ops confirm over the self-chat before executing. |

### Trust boundary

The trigger is airtight: only Ramiro can post to his own self-chat, and inbound
messages from other people land in *their* chats (different JID), so they never
trigger. Residual risk is a mis-typed destructive command or a compromised phone;
the confirmation gate on destructive tools is the mitigation, plus: the session
runs as the user (no privilege escalation), inside a git repo (edits are
recoverable), and every command + tool decision is logged.

## 4. Architecture

New module `alfredo/control/`. New CLI subcommand `alfredo control run`. New
launchd agent `com.ramiroaraujo.alfredo-control.plist` with `KeepAlive=true`
(long-running, not scheduled).

Four components:

1. **Daemon / watcher** — `alfredo/control/daemon.py` (`alfredo control run`)
2. **Claude runner** — `alfredo/control/runner.py`
3. **Permission MCP server** — `alfredo/control/permission_server.py`
4. **Config + state** — `[control]` table in `~/.alfredo/alfredo.local.toml`;
   defaults in `alfredo/config.py`; runtime state in `~/.alfredo/control-state.json`
   and `~/.alfredo/control-session.json`.

### Data flow

```
self-chat ──(msg with prefix)──▶ daemon ──▶ claude -p --resume <sid>
   ▲                               │                      │
   │                          wacli ack ⏳          (destructive tool)
   │                               │                      ▼
   │                        wacli reply ◀──── permission MCP ──▶ wacli send "⚠️ confirmo?"
   │                                                  ▲                     │
   └───────────────── (your prefix-less "sí" / "no") ─┴─────────────────────┘
```

Reuses existing primitives: `shell.run_wacli` (send/list with store-locked retry),
`config.own_jid()`, `config.CLAUDE_BIN`, the `claude -p --output-format json`
+ `strip_anthropic_key=True` pattern already used by `classifier.py`,
`deduper.py`, `media.py`.

## 5. Component detail

### 5.1 Daemon / watcher (`alfredo control run`)

Single-flight loop (one command at a time):

1. `wacli sync --once --idle-exit <n> --max-reconnect <n>` to pull new messages
   into the local store (same invocation family as `scripts/alfredo-cron.sh`).
2. `wacli messages list --chat <own_jid> --json --asc --after <cursor>` — read the
   self-chat since the persisted cursor.
3. Filter to **command messages**: `FromMe == true` (all self-chat messages are)
   AND `Text` starts with the configured `prefix`. Everything else (personal notes,
   Alfredo's digest, the daemon's own ack/replies/confirm prompts) is skipped —
   they don't carry the prefix.
4. For each command message, in order:
   a. **Advance the cursor past this message and persist it first** (at-most-once —
      see §7). Log the command.
   b. Handle built-in `. /...` commands locally (see §6) OR send `⏳` ack and invoke
      the Claude runner (§5.2).
   c. Send the result (or error) back via `wacli send text --to <own_jid>`.
5. Sleep `poll_interval_secs` (default 12s), repeat.

**Cursor init:** on first ever start (no `control-state.json`), set the cursor to
"now" so historical self-chat is not reprocessed. State stored separately from
Alfredo's `watermarks` table so the control channel never interferes with the
pipeline.

### 5.2 Claude runner (`alfredo/control/runner.py`)

Builds and runs, with `cwd = working_dir` (the Alfredo repo) and
`strip_anthropic_key=True`:

```
claude -p "<message text without prefix>"
  --output-format json
  --model <control.model>            # default claude-opus-4-8
  --mcp-config <inline json>          # registers the permission server
  --permission-prompt-tool mcp__alfredo_perm__confirm
  --allowedTools <safe set>           # see §6
  [--resume <session_id>]             # omitted on first turn / after /reset
```

- **First turn:** no `--resume`; parse `session_id` from the JSON envelope and
  persist to `control-session.json` (`{session_id, created_at, last_used_at}`).
- **Subsequent turns:** pass `--resume <session_id>`.
- **Envelope parsing:** on `is_error` or non-zero exit, return an error result;
  keep the same `session_id` so the next message can retry in-context.
- **Reply formatting:** take `result`, trim, and truncate to a WhatsApp-friendly
  length (configurable cap) with a "… (truncated)" marker.

Inline MCP config:

```json
{"mcpServers":{"alfredo_perm":{"type":"stdio","command":"python",
  "args":["-m","alfredo.control.permission_server"]}}}
```

### 5.3 Permission MCP server (`alfredo/control/permission_server.py`)

A minimal stdio MCP server exposing one tool, `confirm`, referenced as
`mcp__alfredo_perm__confirm`. Claude calls it for any tool not resolved by the
allowlist. Contract (**pinned by the Task 1 spike — see §9.1**):

- **Input:** `{ tool_name: str, input: object }`.
- **Output (JSON-stringified):** allow → `{"behavior":"allow","updatedInput": <input>}`;
  deny → `{"behavior":"deny","message": "<reason>"}`.
- Register as `@mcp.tool(structured_output=False)` — a plain typed return otherwise
  makes FastMCP emit structured content the CLI rejects (§9.1 gotcha).

Behavior:

1. Format a human-readable summary from `tool_name` + `input`
   (e.g. `Write` → "✍️ escribir `config.py`"; `Bash` → "⚙️ correr `git commit -m …`").
2. `wacli send text --to <own_jid> --message "⚠️ <summary> — respondé `sí` / `no`"`.
   Record the send timestamp.
3. Poll `wacli messages list --chat <own_jid> --after <send_ts>` for the **next
   self-chat message** (the confirmation answer). Interpret `sí/si/ok/dale/yes`
   → allow; anything else → deny. Answers are **prefix-less** by convention (they
   are replies, not commands), so the daemon's prefix filter ignores them and the
   MCP is the only reader — no cross-process cursor coordination needed. A `sí`
   sent when no confirm is pending is simply an ignored note.
4. Timeout after `confirm_timeout_secs` (default 300) → deny with a message.

The server reads its config via `config.load_local()` (own_jid, prefix,
confirm_timeout, wacli bin) and reuses `shell.run_wacli`. It only *reads* the
store to poll; it never advances the daemon's cursor.

**Note:** MCP tools flagged `_meta["anthropic/requiresUserInteraction"]=true` are
force-denied by `--permission-prompt-tool`; our `confirm` tool must NOT set that
flag (it isn't itself the interactive target — it approves *other* tools).

### 5.4 Config (`[control]` in `~/.alfredo/alfredo.local.toml`)

```toml
[control]
enabled = true
prefix = "."
poll_interval_secs = 12
working_dir = "/Users/ramiroaraujo/Development/alfredo"
confirm_timeout_secs = 300
model = "claude-opus-4-8"
reply_char_cap = 3500
ack = true
allowed_tools = [
  "Read", "Grep", "Glob",
  "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)",
  "Bash(python -m alfredo items:*)", "Bash(python -m alfredo channels:*)",
]
```

Repo-level defaults live in `config.py` (`CONTROL_MODEL`, default allowlist,
default intervals); the local table overrides.

## 6. Permission classification & built-in commands

**Safe (auto, via `--allowedTools`):** read/search tools and read-only Alfredo
CLIs. Assumption: allow rules are evaluated first and only unresolved tool calls
reach the permission tool (SDK behavior; see §9).

**Destructive (→ `confirm` → WhatsApp):** `Write`, `Edit`, `Bash(*)` outside the
safe set, mutating Alfredo CLIs (`item … done/dismiss`), config edits,
`git commit/push`, etc.

**Built-in `. /...` commands** (handled by the daemon, not sent to Claude):
- `. /reset` — rotate `control-session.json`; next turn starts fresh. Reply "🔄 hilo nuevo".
- `. /status` — reply with session age, cwd, enabled state.
- unknown `. /...` — reply a short usage hint.

## 7. Error handling & delivery semantics

- **At-most-once cursor:** the daemon advances + persists the cursor *before*
  invoking Claude. A crash mid-command drops that command (re-send manually)
  rather than silently re-running something destructive on restart. The dropped
  command is logged.
- **Claude error** (`is_error`/exit≠0): reply "❌ error: `<truncated result>`",
  keep the session id for retry, no loop.
- **wacli store-locked:** handled by `run_wacli` retry. Reply-send failure: log +
  bounded retries.
- **Daemon crash:** launchd `KeepAlive=true` restarts it; it resumes from the
  persisted cursor.
- **Confirm timeout/deny:** the `confirm` tool returns deny; Claude sees the denial
  and reports; the command completes with a partial result.
- **Confirm answers are prefix-less:** the daemon is blocked inside `claude -p`;
  the pending `confirm` poll reads the next self-chat message as the answer
  (sí→allow, else→deny). Because answers carry no prefix, the daemon never
  re-reads them as commands (its cursor only advances to the processed command
  message), so a genuinely queued prefixed command sent during the turn survives
  and is processed on the next poll. Sending a *new prefixed command* while a
  confirm is pending is undefined/discouraged (it may be read as a non-`sí`
  answer → deny); the `⏳`/`⚠️` state signals "answer first."

## 8. Packaging & ops

- `alfredo/control/__init__.py`, `daemon.py`, `runner.py`, `permission_server.py`.
- `alfredo/cli.py`: add `control` subparser → `run` (and expose `--once` for
  testing a single poll iteration).
- `scripts/com.ramiroaraujo.alfredo-control.plist`: `KeepAlive=true`,
  `RunAtLoad=true`, loads `~/.alfredo/*.env` like the other agents, logs to a
  dedicated file.
- `scripts/alfredo-control.sh` (optional wrapper) mirroring `alfredo-cron.sh`.

## 9. Confirmed contracts (verified 2026-07-14, Task 1 spike)

Pinned empirically against `claude` CLI 2.1.197 (`mcp==1.28.1`) and the installed
`wacli`. Probe method: a throwaway FastMCP server used as `--permission-prompt-tool`,
plus real `wacli send`/`messages list` round-trips against the self-chat. Each fact
below is marked **CONFIRMED** (observed) or **ASSUMED** (best-known, to re-check at
the Task 9 end-to-end smoke).

### 9.1 Permission-tool I/O shape — CONFIRMED

Claude invokes the permission tool with **exactly** these two named params:

- `tool_name` — string (e.g. `"Write"`, `"Bash"`).
- `input` — object (the tool's own input, e.g. `{"file_path": "...", "content": "..."}`
  for `Write`; `{"command": "...", "description": "..."}` for `Bash`).

The tool must return a **JSON-stringified** decision (as the tool's text result):

- allow → `{"behavior":"allow","updatedInput": <input>}`
- deny  → `{"behavior":"deny","message": "<reason>"}`

A returned `deny` was accepted cleanly: the run finished with `is_error:false`, the
blocked tool appeared under `permission_denials`, and the file was **not** written.

**Gotcha (must apply in `permission_server.py`):** with FastMCP a plain `-> str`
return auto-generates an `outputSchema`, so FastMCP emits *structured* content and
the CLI rejects it: *"Permission prompt tool returned an invalid result. Expected a
single text block param with type=\"text\" and a string text value."* Register the
tool as `@mcp.tool(structured_output=False)` (verified: this drops the outputSchema
and the deny/allow is accepted). Do **not** set
`_meta["anthropic/requiresUserInteraction"]=true` on `confirm` (would force-deny).

### 9.2 Allowlist-first — CONFIRMED

With `--allowedTools Read`, a prompt that reads a file **and** writes one: `Read`
ran automatically and **never** reached `confirm`; `Write` and `Bash` **both**
reached `confirm`. So `--allowedTools` entries are auto-approved and only the
remainder hit `--permission-prompt-tool`, exactly as §6 assumes.

**Environment gotcha for the daemon/runner (and for local repro):**
- Must run with `ANTHROPIC_API_KEY` stripped from the child env (the codebase's
  `strip_anthropic_key=True` / `shell.run_wacli` pattern). With the key set, the
  nested `claude -p` errors `400 "Credit balance is too low"` and never reasons.
- The user's global `~/.claude/settings.json` (`permissions.defaultMode:"auto"`,
  `skipAutoPermissionPrompt:true`, a 640-entry allow list) will auto-approve
  destructive tools and **bypass** `--permission-prompt-tool` entirely. The runner
  must pin its own permission surface so the global settings don't leak in — pass an
  explicit `--settings` (minimal `{"permissions":{"defaultMode":"default","allow":[]}}`)
  and rely on `--allowedTools` + `--mcp-config`/`--strict-mcp-config`. Under these
  isolated settings the confirm gate fires as designed.

### 9.3 Session `--resume` round-trip (`-p` + `--output-format json`) — CONFIRMED

- Turn 1 envelope contains `session_id`.
- `claude -p "..." --resume <sid> --output-format json` **continues** (not replays):
  a codeword set in turn 1 was recalled in turn 2.
- The resumed envelope **re-emits `session_id`**, and in this CLI version it **does
  not rotate** (turn-2 `session_id` equals turn-1's). Task 5 should still read the
  returned `session_id` each turn and persist it (cheap, and robust if a future CLI
  version rotates), but no rotation was observed.

### 9.4 `wacli` self-chat send + list cursor — CONFIRMED

- `wacli send text --to <own_jid> --message ... --json` returns
  `{"success":true,"data":{"id":"<MsgID>","sent":true,"to":...}}` — **`send` echoes
  the new `MsgID`** (`data.id`). Plain (non-JSON) output also prints `... (id <MsgID>)`.
  Task 7's confirm poll can anchor on this MsgID instead of text-matching.
- `messages list --chat <own_jid> --json --asc` returns messages with `MsgID`,
  `FromMe` (bool; `true` for self-chat), RFC3339 `Timestamp` (whole-second precision,
  e.g. `2026-07-14T18:36:27Z`), and `Text`. **Envelope shape varies:** plain list is
  `{"success":true,"data":{"messages":[...]}}`, but a full-text-search path can nest
  as `{"data":{"fts":true,"messages":[...]}}`; the existing `sources/whatsapp.py`
  reader (`(payload.get("data") or {}).get("messages")`) handles both.
- **`--after <ts>` is EXCLUSIVE of the boundary second** (CONFIRMED, and this
  **corrects** the "boundary repeats with inclusive --after" comment in
  `sources/whatsapp.py`): passing the exact whole-second `Timestamp` of a message
  returns only strictly-later messages, not that message. Implication for the confirm
  poll: `--after <send_ts>` will *not* re-read the confirm prompt just sent, and any
  answer landing in a *later* second is returned — but an answer in the *same whole
  second* as the send could be missed. Prefer anchoring on the send's `MsgID`
  (or the send `Timestamp`) rather than relying on second-granularity `--after`.
  (Note: whole-second truncation means messages sharing a cursor second can also be
  skipped by the existing collector; out of scope for this task, flagged for later.)
- `wacli sync --follow` exists (default true), so the v2 push-transport upgrade in
  §11 is viable.

## 10. Testing

- **Unit:** prefix filtering (fires command / ignores digest + replies + notes),
  cursor advance + persistence, session-file read/write/reset, Claude runner arg
  construction (mock `run_cmd`), envelope parsing (ok / is_error), reply
  formatting/truncation, built-in command dispatch.
- **Permission server:** confirm flow against a mocked wacli (send + poll returning
  "sí"/"no"/timeout) → asserts the allow/deny JSON.
- **Smoke (manual, real):** end-to-end in the self-chat — a safe query and a
  destructive op to exercise the confirm round-trip and session persistence across
  two messages. No live `claude` in CI (matches `test_deduper` / `test_media`).

## 11. Future (v2+)

- Push transport via `wacli sync --follow`/webhook (lower latency than polling).
- Streaming relay of intermediate progress (`--output-format stream-json`).
- "Sí a todo por este comando" batch approval.
- Auto-reset of the session by age/turn-count.
