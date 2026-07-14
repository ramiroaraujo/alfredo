# WhatsApp Control Channel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A durable background daemon that turns WhatsApp "message to self" messages (with a symbol prefix) into turns of a persistent Claude Code session running in the Alfredo repo, with destructive tools gated by a WhatsApp confirmation.

**Architecture:** A launchd `KeepAlive` daemon (`alfredo control run`) polls the self-chat via `wacli`, filters prefixed messages, and runs `claude -p --resume <sid>` in the repo. A stdio MCP server (`--permission-prompt-tool`) intercepts non-allowlisted tools and confirms them over the self-chat. Conversation continuity is via the persisted `session_id`; loop-safety is via the prefix (the daemon's own sends and confirm answers carry no prefix).

**Tech Stack:** Python 3.12+, `uv`, `argparse`, `pytest`, the `mcp` Python SDK (FastMCP), the external `wacli` and `claude` CLIs (already wrapped by `alfredo/shell.py`).

## Global Constraints

- Python `>=3.12`; package manager `uv`; tests via `uv run pytest` (pytest `addopts = -q`).
- All external CLIs go through `alfredo/shell.py` (`run_cmd`, `run_wacli`); never call `subprocess` directly elsewhere.
- `claude` is invoked as `claude -p <prompt> --output-format json --model <model> ...` with `strip_anthropic_key=True` (session auth, no API key in subprocess). Envelope shape: `{"is_error": bool, "result": str, "session_id": str, ...}`.
- `wacli send`: `[WACLI_BIN, "send", "text", "--to", <jid>, "--message", <text>]`. `wacli messages list`: `[WACLI_BIN, "messages", "list", "--chat", <jid>, "--json", "--asc", "--limit", <n>, "--after", <cursor>]`, returning `{"data": {"messages": [ {MsgID, Timestamp, FromMe, Text, DisplayText, ...} ]}}` (`data`/`messages` may be `null`).
- Own self-chat JID: `config.own_jid()` (from `~/.alfredo/alfredo.local.toml`).
- Follow existing style: `from __future__ import annotations`, small focused modules, injectable `run` for tests (`Runner = Callable[[list[str]], str]`).
- Tests are 100% synthetic (no real PII/JIDs) — use the `tmp_db` / `local_config` fixtures in `tests/conftest.py`.
- New source files live under `alfredo/control/`. Spec: `docs/superpowers/specs/2026-07-14-whatsapp-control-channel-design.md`.

---

### Task 1: Verification spike — pin the CLI contracts (updates spec §9)

Resolve the four open items in spec §9 empirically before building against them. No production code; the deliverable is confirmed facts recorded in the spec.

**Files:**
- Modify: `pyproject.toml` (add `mcp` dependency)
- Modify: `docs/superpowers/specs/2026-07-14-whatsapp-control-channel-design.md` (§9 → record findings)
- Scratch (throwaway, do NOT commit): `/private/tmp/claude-501/-Users-ramiroaraujo-Development-alfredo/6b792745-9c62-4fc6-8878-5b6039befcd7/scratchpad/perm_probe.py`

**Interfaces:**
- Produces: the confirmed permission-tool I/O contract and flag behavior that Tasks 6–9 depend on. If findings differ from the assumptions below, update those tasks' constants/signatures accordingly (single points of change noted per task).

- [ ] **Step 1: Add the `mcp` dependency**

Edit `pyproject.toml` `dependencies`:

```toml
dependencies = ["mlx-whisper", "mcp>=1.2"]
```

- [ ] **Step 2: Sync the environment**

Run: `uv sync`
Expected: resolves and installs `mcp` (and deps) with no error.

- [ ] **Step 3: Write a throwaway permission-probe MCP server**

Write to the scratchpad path `perm_probe.py`:

```python
import json, sys
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("probe")

@mcp.tool()
def confirm(tool_name: str, input: dict) -> str:
    # Log EXACTLY what we receive so we can confirm field names.
    sys.stderr.write("PROBE_INPUT " + json.dumps({"tool_name": tool_name, "input": input}) + "\n")
    sys.stderr.flush()
    # Deny everything so nothing actually runs during the probe.
    return json.dumps({"behavior": "deny", "message": "probe deny"})

if __name__ == "__main__":
    mcp.run()
```

- [ ] **Step 4: Probe the permission-prompt-tool + allowlist-first behavior**

Run (from the repo dir), asking Claude to do something that needs `Write` (not in the allowlist) plus a `Read` (in the allowlist):

```bash
uv run claude -p "Read pyproject.toml, then create a file /tmp/probe.txt with 'hi'." \
  --output-format json \
  --allowedTools Read \
  --permission-prompt-tool mcp__probe__confirm \
  --mcp-config "{\"mcpServers\":{\"probe\":{\"type\":\"stdio\",\"command\":\"$(pwd)/.venv/bin/python\",\"args\":[\"$(pwd)/../../../../private/tmp/.../perm_probe.py\"]}}}" \
  --debug 2>probe.stderr.log
```

(Use the actual absolute scratchpad path for `perm_probe.py`; use the venv python that has `mcp` installed.)

Expected / record in §9:
- `PROBE_INPUT` line shows the EXACT field names Claude passes (confirm `tool_name` + `input`, or note the real names).
- Confirm that `Read` ran WITHOUT hitting `confirm` (allowlist-first) while `Write` DID hit `confirm` (proves only non-allowlisted tools reach the prompt tool).
- Confirm the deny took effect (the file was not written).
- Note the required return shape that Claude accepted (`{"behavior":"allow","updatedInput":...}` / `{"behavior":"deny","message":...}`).

- [ ] **Step 5: Probe session persistence (`--resume` round-trip)**

```bash
uv run claude -p "Remember the codeword is BANANA. Reply OK." --output-format json | tee t1.json
SID=$(python3 -c "import json,sys;print(json.load(open('t1.json'))['session_id'])")
uv run claude -p "What is the codeword?" --resume "$SID" --output-format json | tee t2.json
```

Expected / record in §9:
- `t1.json` contains a `session_id`.
- `t2.json`'s `result` mentions BANANA (resume continues, not replays) and re-emits a `session_id`.
- Note whether the resumed `session_id` equals `$SID` or rotates (drives whether Task 5 re-persists it each turn).

- [ ] **Step 6: Probe wacli self-chat send + list cursor**

```bash
wacli send text --to "$(uv run python -c 'from alfredo import config; print(config.own_jid())')" --message "probe ping"
wacli messages list --chat "$(uv run python -c 'from alfredo import config; print(config.own_jid())')" --json --asc --limit 5
```

Expected / record in §9:
- `messages list` returns your `probe ping` with `FromMe: true`, a `MsgID`, and an RFC3339 `Timestamp`.
- Note whether `send` prints the new `MsgID` (if so, Task 7's poll can anchor on it instead of text-matching).
- Confirm `--after <ts>` is inclusive of the boundary message (matches `collect_whatsapp`'s dedup comment).

- [ ] **Step 7: Record findings and commit**

Replace spec §9's "to verify" wording with the confirmed contract (keep it as a "Confirmed contracts" subsection). Delete the scratch probe file references from the repo (it was never committed).

```bash
git add pyproject.toml docs/superpowers/specs/2026-07-14-whatsapp-control-channel-design.md
git commit -m "chore(control): pin claude/wacli contracts; add mcp dep"
```

---

### Task 2: `[control]` config accessors

**Files:**
- Modify: `alfredo/config.py` (append a "Control channel" section)
- Test: `tests/test_control_config.py`

**Interfaces:**
- Produces:
  - `config.CONTROL_MODEL: str`, `config.CONTROL_PREFIX: str`, `config.CONTROL_POLL_INTERVAL: int`, `config.CONTROL_CONFIRM_TIMEOUT: int`, `config.CONTROL_REPLY_CAP: int`, `config.CONTROL_DEFAULT_ALLOWED_TOOLS: list[str]`
  - `config.load_control() -> dict`
  - `config.control_enabled() -> bool`
  - `config.control_prefix() -> str`
  - `config.control_model() -> str`
  - `config.control_allowed_tools() -> list[str]`
  - `config.control_poll_interval() -> int`
  - `config.control_confirm_timeout() -> int`
  - `config.control_reply_cap() -> int`
  - `config.control_ack() -> bool`
  - `config.control_working_dir() -> str`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_control_config.py
from alfredo import config


def test_control_defaults_when_no_local(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.control_prefix() == "."
    assert config.control_model() == config.CONTROL_MODEL
    assert config.control_poll_interval() == config.CONTROL_POLL_INTERVAL
    assert config.control_enabled() is False          # opt-in: off unless enabled=true
    assert "Read" in config.control_allowed_tools()


def test_control_overrides_from_local(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {
        "enabled": True, "prefix": "@", "poll_interval_secs": 5,
        "model": "claude-sonnet-5", "allowed_tools": ["Read", "Grep"],
        "confirm_timeout_secs": 60, "reply_char_cap": 100, "ack": False,
        "working_dir": "/tmp/repo",
    }})
    assert config.control_enabled() is True
    assert config.control_prefix() == "@"
    assert config.control_poll_interval() == 5
    assert config.control_model() == "claude-sonnet-5"
    assert config.control_allowed_tools() == ["Read", "Grep"]
    assert config.control_confirm_timeout() == 60
    assert config.control_reply_cap() == 100
    assert config.control_ack() is False
    assert config.control_working_dir() == "/tmp/repo"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_control_config.py -v`
Expected: FAIL (`AttributeError: module 'alfredo.config' has no attribute 'control_prefix'`).

- [ ] **Step 3: Implement the config section**

Append to `alfredo/config.py`:

```python
# --- Control channel (WhatsApp self-chat → interactive Claude session) ---
# See docs/superpowers/specs/2026-07-14-whatsapp-control-channel-design.md.
CONTROL_MODEL = os.environ.get("ALFREDO_CONTROL_MODEL", "claude-opus-4-8")
CONTROL_PREFIX = "."
CONTROL_POLL_INTERVAL = 12       # seconds between polls
CONTROL_CONFIRM_TIMEOUT = 300    # seconds to await a destructive-op confirmation
CONTROL_REPLY_CAP = 3500         # max chars sent back to WhatsApp per reply
CONTROL_DEFAULT_ALLOWED_TOOLS = [
    "Read", "Grep", "Glob",
    "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)",
    "Bash(python -m alfredo items:*)", "Bash(python -m alfredo channels:*)",
]
# Repo root, used as the control session's working directory by default.
_REPO_ROOT = Path(__file__).resolve().parent.parent


def load_control() -> dict:
    return load_local().get("control", {})


def control_enabled() -> bool:
    return bool(load_control().get("enabled", False))


def control_prefix() -> str:
    return load_control().get("prefix", CONTROL_PREFIX)


def control_model() -> str:
    return load_control().get("model", CONTROL_MODEL)


def control_allowed_tools() -> list[str]:
    return load_control().get("allowed_tools", CONTROL_DEFAULT_ALLOWED_TOOLS)


def control_poll_interval() -> int:
    return int(load_control().get("poll_interval_secs", CONTROL_POLL_INTERVAL))


def control_confirm_timeout() -> int:
    return int(load_control().get("confirm_timeout_secs", CONTROL_CONFIRM_TIMEOUT))


def control_reply_cap() -> int:
    return int(load_control().get("reply_char_cap", CONTROL_REPLY_CAP))


def control_ack() -> bool:
    return bool(load_control().get("ack", True))


def control_working_dir() -> str:
    return load_control().get("working_dir", str(_REPO_ROOT))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_control_config.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/config.py tests/test_control_config.py
git commit -m "feat(control): [control] config accessors"
```

---

### Task 2 boundary note

The control package needs an `__init__.py`. Create it as part of Task 3 (the first module that lives in the package).

---

### Task 3: State persistence (cursor + session)

**Files:**
- Create: `alfredo/control/__init__.py` (empty)
- Create: `alfredo/control/state.py`
- Test: `tests/test_control_state.py`

**Interfaces:**
- Consumes: `config.ALFREDO_HOME` (monkeypatched by the `tmp_db` fixture).
- Produces:
  - `state.read_cursor() -> tuple[str | None, str | None]` — `(last_ts, last_msg_id)`, `(None, None)` if absent.
  - `state.write_cursor(ts: str, msg_id: str) -> None`
  - `state.read_session() -> str | None` — the `session_id`, or `None`.
  - `state.write_session(session_id: str, *, now: str) -> None`
  - `state.reset_session() -> None`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_control_state.py
from alfredo.control import state


def test_cursor_roundtrip(tmp_db):
    assert state.read_cursor() == (None, None)
    state.write_cursor("2026-07-14T10:00:00Z", "MSG1")
    assert state.read_cursor() == ("2026-07-14T10:00:00Z", "MSG1")


def test_session_roundtrip_and_reset(tmp_db):
    assert state.read_session() is None
    state.write_session("sess-abc", now="2026-07-14T10:00:00Z")
    assert state.read_session() == "sess-abc"
    state.reset_session()
    assert state.read_session() is None


def test_reset_is_idempotent(tmp_db):
    state.reset_session()   # no file yet → no error
    assert state.read_session() is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_control_state.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'alfredo.control'`).

- [ ] **Step 3: Create the package + implementation**

Create empty `alfredo/control/__init__.py`.

Create `alfredo/control/state.py`:

```python
"""Durable cursor + session-id for the control daemon (JSON files under ALFREDO_HOME)."""
from __future__ import annotations

import json
from pathlib import Path

from alfredo import config


def _state_path() -> Path:
    return config.ALFREDO_HOME / "control-state.json"


def _session_path() -> Path:
    return config.ALFREDO_HOME / "control-session.json"


def read_cursor() -> tuple[str | None, str | None]:
    p = _state_path()
    if not p.exists():
        return (None, None)
    d = json.loads(p.read_text())
    return (d.get("last_ts"), d.get("last_msg_id"))


def write_cursor(ts: str, msg_id: str) -> None:
    _state_path().write_text(json.dumps({"last_ts": ts, "last_msg_id": msg_id}))


def read_session() -> str | None:
    p = _session_path()
    if not p.exists():
        return None
    return json.loads(p.read_text()).get("session_id") or None


def write_session(session_id: str, *, now: str) -> None:
    p = _session_path()
    created = now
    if p.exists():
        created = json.loads(p.read_text()).get("created_at", now)
    p.write_text(json.dumps(
        {"session_id": session_id, "created_at": created, "last_used_at": now}))


def reset_session() -> None:
    _session_path().unlink(missing_ok=True)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_control_state.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/control/__init__.py alfredo/control/state.py tests/test_control_state.py
git commit -m "feat(control): cursor + session state persistence"
```

---

### Task 4: WhatsApp self-chat I/O

**Files:**
- Create: `alfredo/control/whatsapp_io.py`
- Test: `tests/test_control_whatsapp_io.py`

**Interfaces:**
- Consumes: `config.own_jid()`, `config.WACLI_BIN`, `shell.run_cmd`, `shell.run_wacli`.
- Produces:
  - `whatsapp_io.send_self(text: str, *, run: Runner = run_cmd) -> str | None` — sends via `wacli send text … --json` and returns the new `MsgID` (`data.id`), or `None`. (Task 1 spike confirmed `send --json` echoes the MsgID; Task 7 anchors its confirm poll on it.)
  - `whatsapp_io.list_self_messages(after: str | None, *, run: Runner = run_cmd, limit: int = 200) -> list[dict]` — raw wacli message dicts from the self-chat, oldest first, deduped by `MsgID`. NOTE: Task 1 confirmed `--after` is EXCLUSIVE at whole-second granularity (the MsgID dedup here is therefore defensive, not load-bearing).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_control_whatsapp_io.py
import json

from alfredo import config
from alfredo.control import whatsapp_io


def _fake_run(script):
    """script: list of stdout strings, returned in order per call. Records args."""
    calls = []
    def run(args, **kw):
        calls.append(args)
        return script[min(len(calls) - 1, len(script) - 1)]
    run.calls = calls
    return run


def test_send_self_builds_wacli_command_and_returns_id(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    run = _fake_run([json.dumps({"success": True, "data": {"id": "MID1", "sent": True}})])
    mid = whatsapp_io.send_self("hola", run=run)
    assert mid == "MID1"
    args = run.calls[0]
    assert args[:4] == [config.WACLI_BIN, "send", "text"]
    assert "--to" in args and "5490000000000@s.whatsapp.net" in args
    assert "--message" in args and "hola" in args
    assert "--json" in args


def test_send_self_returns_none_when_no_id(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    run = _fake_run([json.dumps({"success": True, "data": {}})])
    assert whatsapp_io.send_self("hola", run=run) is None


def test_list_self_messages_returns_raw_dicts(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    page = json.dumps({"data": {"messages": [
        {"MsgID": "A", "Timestamp": "2026-07-14T10:00:00Z", "FromMe": True, "Text": ". hi"},
    ]}})
    run = _fake_run([page])
    msgs = whatsapp_io.list_self_messages("2026-07-14T09:00:00Z", run=run)
    assert msgs == [{"MsgID": "A", "Timestamp": "2026-07-14T10:00:00Z", "FromMe": True, "Text": ". hi"}]
    args = run.calls[0]
    assert args[:3] == [config.WACLI_BIN, "messages", "list"]
    assert "--after" in args and "2026-07-14T09:00:00Z" in args


def test_list_self_messages_handles_null_payload(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    run = _fake_run([json.dumps({"data": {"messages": None}})])
    assert whatsapp_io.list_self_messages(None, run=run) == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_control_whatsapp_io.py -v`
Expected: FAIL (`ModuleNotFoundError: alfredo.control.whatsapp_io`).

- [ ] **Step 3: Implement**

Create `alfredo/control/whatsapp_io.py`:

```python
"""Raw WhatsApp self-chat I/O for the control daemon (send + list, via wacli)."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd, run_wacli
from alfredo.sources.base import Runner

_MAX_PAGES = 100


def send_self(text: str, *, run: Runner = run_cmd) -> str | None:
    """Send a message to the self-chat; return the new MsgID (wacli `send --json`
    echoes `data.id`), or None if absent."""
    raw = run_wacli([config.WACLI_BIN, "send", "text",
                     "--to", config.own_jid(), "--message", text, "--json"], run=run)
    try:
        return (json.loads(raw).get("data") or {}).get("id")
    except (json.JSONDecodeError, AttributeError):
        return None


def list_self_messages(after: str | None, *, run: Runner = run_cmd,
                       limit: int = 200) -> list[dict]:
    """All self-chat messages since `after` (RFC3339), oldest first, deduped by MsgID.
    Paginates like the collector: wacli caps at `limit`, so advance --after until a
    short page. `--after` is inclusive, so the boundary message repeats (deduped)."""
    jid = config.own_jid()
    out: list[dict] = []
    seen: set[str] = set()
    cursor = after
    for _ in range(_MAX_PAGES):
        args = [config.WACLI_BIN, "messages", "list",
                "--chat", jid, "--json", "--asc", "--limit", str(limit)]
        if cursor:
            args += ["--after", cursor]
        payload = json.loads(run_wacli(args, run=run))
        messages = (payload.get("data") or {}).get("messages") or []
        if not messages:
            break
        new_in_page = 0
        last_ts = cursor
        for m in messages:
            last_ts = m.get("Timestamp") or last_ts
            mid = m.get("MsgID")
            if mid in seen:
                continue
            seen.add(mid)
            new_in_page += 1
            out.append(m)
        if len(messages) < limit or new_in_page == 0:
            break
        cursor = last_ts
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_control_whatsapp_io.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/control/whatsapp_io.py tests/test_control_whatsapp_io.py
git commit -m "feat(control): raw self-chat send + list I/O"
```

---

### Task 5: Claude runner (session-resuming turn)

**Files:**
- Modify: `alfredo/shell.py` (add `cwd` passthrough to `run_cmd`)
- Create: `alfredo/control/runner.py`
- Test: `tests/test_control_shell_cwd.py`, `tests/test_control_runner.py`

**Interfaces:**
- Consumes: `config.control_model()`, `config.control_allowed_tools()`, `config.control_working_dir()`, `config.control_reply_cap()`, `config.CLAUDE_BIN`, `state.read_session/write_session`.
- Produces:
  - `shell.run_cmd(..., cwd: str | None = None)` (new kwarg, default None → unchanged behavior).
  - `runner.PERMISSION_TOOL = "mcp__alfredo_perm__confirm"`
  - `runner.build_mcp_config() -> str` — JSON string registering the permission server on the current interpreter.
  - `runner.build_args(prompt, *, session_id, model, allowed_tools, mcp_config) -> list[str]`
  - `runner._parse_envelope(raw: str) -> tuple[str, str | None, bool]` — `(result_text, session_id, is_error)`.
  - `runner.run_turn(prompt: str, *, run: Runner = run_cmd, now: str) -> str` — runs one claude turn, persists the session id, returns the (uncapped) reply text; on `is_error`/`ShellError` returns an `"❌ ..."` string and keeps the existing session.

- [ ] **Step 1: Write the failing test for `run_cmd` cwd**

```python
# tests/test_control_shell_cwd.py
import sys

from alfredo.shell import run_cmd


def test_run_cmd_honors_cwd(tmp_path):
    out = run_cmd([sys.executable, "-c", "import os; print(os.getcwd())"],
                  cwd=str(tmp_path))
    assert out.strip() == str(tmp_path)
```

- [ ] **Step 2: Run it, verify it fails**

Run: `uv run pytest tests/test_control_shell_cwd.py -v`
Expected: FAIL (`TypeError: run_cmd() got an unexpected keyword argument 'cwd'`).

- [ ] **Step 3: Add `cwd` to `run_cmd`**

In `alfredo/shell.py`, change the signature and the `subprocess.run` call:

```python
def run_cmd(
    args: list[str],
    *,
    strip_anthropic_key: bool = False,
    input_text: str | None = None,
    timeout: int = 300,
    cwd: str | None = None,
) -> str:
    """Run `args`, return stdout. Raises ShellError if returncode != 0."""
    env = os.environ.copy()
    if strip_anthropic_key:
        env.pop("ANTHROPIC_API_KEY", None)
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        env=env,
        input=input_text,
        timeout=timeout,
        cwd=cwd,
    )
    if proc.returncode != 0:
        raise ShellError(args, proc.returncode, proc.stderr)
    return proc.stdout
```

- [ ] **Step 4: Run it, verify it passes**

Run: `uv run pytest tests/test_control_shell_cwd.py -v`
Expected: PASS.

- [ ] **Step 5: Write the failing runner tests**

```python
# tests/test_control_runner.py
import json

from alfredo import config
from alfredo.control import runner, state


def test_build_args_first_turn_has_no_resume():
    args = runner.build_args("hi", session_id=None, model="m",
                             allowed_tools=["Read", "Grep"], mcp_config="{}")
    assert args[:3] == [config.CLAUDE_BIN, "-p", "hi"]
    assert "--resume" not in args
    assert args[args.index("--permission-prompt-tool") + 1] == runner.PERMISSION_TOOL
    assert args[args.index("--allowedTools") + 1] == "Read,Grep"
    assert args[args.index("--model") + 1] == "m"
    assert args[args.index("--settings") + 1] == runner.ISOLATED_SETTINGS
    assert "--strict-mcp-config" in args


def test_build_args_resumes_when_session_present():
    args = runner.build_args("hi", session_id="S1", model="m",
                             allowed_tools=["Read"], mcp_config="{}")
    assert args[args.index("--resume") + 1] == "S1"


def test_parse_envelope_success():
    raw = json.dumps({"is_error": False, "result": "done", "session_id": "S9"})
    assert runner._parse_envelope(raw) == ("done", "S9", False)


def test_run_turn_persists_session_and_returns_result(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {}})
    captured = {}
    def run(args, **kw):
        captured["args"] = args
        captured["cwd"] = kw.get("cwd")
        return json.dumps({"is_error": False, "result": "42", "session_id": "SESS"})
    out = runner.run_turn("what is 6*7?", run=run, now="2026-07-14T10:00:00Z")
    assert out == "42"
    assert state.read_session() == "SESS"
    assert captured["cwd"] == config.control_working_dir()


def test_run_turn_second_call_resumes(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {}})
    state.write_session("SESS0", now="2026-07-14T09:00:00Z")
    seen = {}
    def run(args, **kw):
        seen["args"] = args
        return json.dumps({"is_error": False, "result": "ok", "session_id": "SESS0"})
    runner.run_turn("again", run=run, now="2026-07-14T10:00:00Z")
    assert "--resume" in seen["args"] and "SESS0" in seen["args"]


def test_run_turn_error_envelope_returns_error_string(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {}})
    def run(args, **kw):
        return json.dumps({"is_error": True, "result": "boom"})
    out = runner.run_turn("x", run=run, now="2026-07-14T10:00:00Z")
    assert out.startswith("❌")
    assert "boom" in out
```

- [ ] **Step 6: Run them, verify they fail**

Run: `uv run pytest tests/test_control_runner.py -v`
Expected: FAIL (`ModuleNotFoundError: alfredo.control.runner`).

- [ ] **Step 7: Implement the runner**

Create `alfredo/control/runner.py`:

```python
"""Run one turn of the persistent control Claude session (headless, session-resuming)."""
from __future__ import annotations

import json
import sys

from alfredo import config
from alfredo.control import state
from alfredo.shell import ShellError, run_cmd
from alfredo.sources.base import Runner

PERMISSION_TOOL = "mcp__alfredo_perm__confirm"
# Pin our own permission surface. WITHOUT this, the user's global ~/.claude/settings.json
# (defaultMode:auto + a large allow list) auto-approves destructive tools and BYPASSES
# --permission-prompt-tool entirely — the confirm gate never fires (Task 1 spike §9.2).
# --strict-mcp-config prevents other configured MCP servers from loading into the turn.
ISOLATED_SETTINGS = '{"permissions":{"defaultMode":"default","allow":[]}}'
_TURN_TIMEOUT = 1800   # a turn may edit code + run tests + await confirmations


def build_mcp_config() -> str:
    """Register the permission server on the current interpreter (so `mcp` + `alfredo`
    are importable in the spawned server)."""
    return json.dumps({"mcpServers": {"alfredo_perm": {
        "type": "stdio", "command": sys.executable,
        "args": ["-m", "alfredo.control.permission_server"]}}})


def build_args(prompt: str, *, session_id: str | None, model: str,
               allowed_tools: list[str], mcp_config: str) -> list[str]:
    args = [config.CLAUDE_BIN, "-p", prompt,
            "--output-format", "json",
            "--model", model,
            "--settings", ISOLATED_SETTINGS,
            "--mcp-config", mcp_config,
            "--strict-mcp-config",
            "--permission-prompt-tool", PERMISSION_TOOL,
            "--allowedTools", ",".join(allowed_tools)]
    if session_id:
        args += ["--resume", session_id]
    return args


def _parse_envelope(raw: str) -> tuple[str, str | None, bool]:
    env = json.loads(raw)
    result = env.get("result")
    if not isinstance(result, str):
        result = json.dumps(result)
    return (result, env.get("session_id"), bool(env.get("is_error")))


def run_turn(prompt: str, *, run: Runner = run_cmd, now: str) -> str:
    session_id = state.read_session()
    args = build_args(prompt, session_id=session_id, model=config.control_model(),
                      allowed_tools=config.control_allowed_tools(),
                      mcp_config=build_mcp_config())
    try:
        raw = run(args, strip_anthropic_key=True, timeout=_TURN_TIMEOUT,
                  cwd=config.control_working_dir())
    except ShellError as e:
        return f"❌ claude falló: {str(e)[:500]}"
    result, new_sid, is_error = _parse_envelope(raw)
    if new_sid:
        state.write_session(new_sid, now=now)
    if is_error:
        return f"❌ error: {result[:500]}"
    return result
```

- [ ] **Step 8: Run all runner tests, verify they pass**

Run: `uv run pytest tests/test_control_runner.py tests/test_control_shell_cwd.py -v`
Expected: PASS.
(If Task 1's spike found different `--allowedTools` join semantics — space vs comma — or a rotating session id, adjust `build_args`/`run_turn` here. These are the single points of change.)

- [ ] **Step 9: Commit**

```bash
git add alfredo/shell.py alfredo/control/runner.py tests/test_control_runner.py tests/test_control_shell_cwd.py
git commit -m "feat(control): session-resuming claude runner"
```

---

### Task 6: Permission decision core (pure logic)

**Files:**
- Create: `alfredo/control/permission.py`
- Test: `tests/test_control_permission.py`

**Interfaces:**
- Produces:
  - `permission.summarize(tool_name: str, tool_input: dict) -> str` — a one-line human summary.
  - `permission.is_yes(text: str) -> bool`
  - `permission.decide(tool_name, tool_input, *, send, make_poll, sleep, now, timeout) -> dict` — sends a confirm (capturing its MsgID), builds an answer-poll anchored on that MsgID, and returns `{"behavior":"allow","updatedInput":tool_input}` or `{"behavior":"deny","message":...}`. `send(text) -> str | None` (returns the confirm MsgID); `make_poll(confirm_msg_id) -> Callable[[], dict | None]` (each poll() call yields the next answer message after the confirm, or None); `now()->float`; `sleep(secs)->None`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_control_permission.py
from alfredo.control import permission


def test_summarize_write_and_bash():
    assert "config.py" in permission.summarize("Write", {"file_path": "alfredo/config.py"})
    assert "git commit" in permission.summarize("Bash", {"command": "git commit -m x"})


def test_is_yes():
    assert permission.is_yes("sí")
    assert permission.is_yes("  SI ")
    assert permission.is_yes("ok")
    assert not permission.is_yes("no")
    assert not permission.is_yes("dale que no")  # only exact affirmatives


def test_decide_allow_on_yes():
    sent = []
    answers = [None, {"Text": "sí"}]
    res = permission.decide(
        "Write", {"file_path": "x"},
        send=lambda t: (sent.append(t) or "CID"),
        make_poll=lambda after_id: (lambda: answers.pop(0)),
        sleep=lambda s: None, now=lambda: 0.0, timeout=300)
    assert res == {"behavior": "allow", "updatedInput": {"file_path": "x"}}
    assert sent and sent[0].startswith("⚠️")


def test_decide_anchors_poll_on_confirm_msgid():
    seen = {}
    permission.decide(
        "Write", {"file_path": "x"},
        send=lambda t: "CONFIRM_ID",
        make_poll=lambda after_id: (seen.__setitem__("id", after_id),
                                    lambda: {"Text": "sí"})[1],
        sleep=lambda s: None, now=lambda: 0.0, timeout=300)
    assert seen["id"] == "CONFIRM_ID"   # poll was anchored on the confirm's MsgID


def test_decide_deny_on_no():
    res = permission.decide(
        "Bash", {"command": "rm -rf /"},
        send=lambda t: "CID",
        make_poll=lambda after_id: (lambda: {"Text": "no"}),
        sleep=lambda s: None, now=lambda: 0.0, timeout=300)
    assert res["behavior"] == "deny"


def test_decide_deny_on_timeout():
    clock = {"t": 0.0}
    def now():
        clock["t"] += 120.0
        return clock["t"]
    res = permission.decide(
        "Write", {"file_path": "x"},
        send=lambda t: "CID",
        make_poll=lambda after_id: (lambda: None),   # never answers
        sleep=lambda s: None, now=now, timeout=300)
    assert res["behavior"] == "deny"
    assert "timeout" in res["message"].lower() or "no confirm" in res["message"].lower()
```

- [ ] **Step 2: Run it, verify it fails**

Run: `uv run pytest tests/test_control_permission.py -v`
Expected: FAIL (`ModuleNotFoundError: alfredo.control.permission`).

- [ ] **Step 3: Implement**

Create `alfredo/control/permission.py`:

```python
"""Pure decision logic for the destructive-tool confirmation gate."""
from __future__ import annotations

from collections.abc import Callable

_AFFIRMATIVE = {"sí", "si", "ok", "dale", "yes", "s", "y"}
_POLL_INTERVAL = 2.0


def summarize(tool_name: str, tool_input: dict) -> str:
    if tool_name in ("Write", "Edit", "NotebookEdit"):
        target = tool_input.get("file_path") or tool_input.get("path") or "?"
        return f"✍️ {tool_name} `{target}`"
    if tool_name == "Bash":
        cmd = (tool_input.get("command") or "").strip()
        return f"⚙️ correr `{cmd[:200]}`"
    return f"🔧 {tool_name} {str(tool_input)[:200]}"


def is_yes(text: str) -> bool:
    return text.strip().lower() in _AFFIRMATIVE


def decide(tool_name: str, tool_input: dict, *,
           send: Callable[[str], str | None],
           make_poll: Callable[[str | None], Callable[[], dict | None]],
           sleep: Callable[[float], None],
           now: Callable[[], float],
           timeout: int) -> dict:
    confirm_id = send(f"⚠️ {summarize(tool_name, tool_input)} — respondé `sí` / `no`")
    poll = make_poll(confirm_id)
    deadline = now() + timeout
    while now() < deadline:
        msg = poll()
        if msg is not None:
            text = msg.get("Text") or msg.get("DisplayText") or ""
            if is_yes(text):
                return {"behavior": "allow", "updatedInput": tool_input}
            return {"behavior": "deny", "message": f"denegado por el usuario: {text[:100]}"}
        sleep(_POLL_INTERVAL)
    return {"behavior": "deny", "message": "timeout: sin confirmación"}
```

- [ ] **Step 4: Run it, verify it passes**

Run: `uv run pytest tests/test_control_permission.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/control/permission.py tests/test_control_permission.py
git commit -m "feat(control): permission decision core (summarize/is_yes/decide)"
```

---

### Task 7: Permission MCP server (FastMCP wrapper)

**Files:**
- Create: `alfredo/control/permission_server.py`
- Test: `tests/test_control_permission_server.py`

**Interfaces:**
- Consumes: `permission.decide`, `whatsapp_io.send_self`, `whatsapp_io.list_self_messages`, `config.own_jid()`, `config.control_confirm_timeout()`.
- Produces:
  - `permission_server.mcp` — a `FastMCP("alfredo_perm")` instance exposing tool `confirm`, registered `@mcp.tool(structured_output=False)` (Task 1 §9.1: a typed `-> str` return otherwise makes FastMCP emit structured content the CLI rejects).
  - `permission_server._make_poll(confirm_msg_id: str | None) -> Callable[[], dict|None]` — yields the next inbound answer that appears strictly AFTER the confirm message (by MsgID), skipping our own `⚠️`/`⏳`/`📋`/`✅`/`❌`/`🔄` outbound markers.
  - `permission_server.confirm_impl(tool_name: str, tool_input: dict) -> str` — the tool body (JSON string).
  - Runs as `python -m alfredo.control.permission_server` (calls `mcp.run()`).

Task 1 confirmed the full contract (spec §9): params `tool_name` + `input`; allow/deny JSON return; `structured_output=False` mandatory; `send --json` echoes the confirm MsgID; `--after` exclusive at whole-second granularity (hence MsgID-anchored polling).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_control_permission_server.py
import json

from alfredo.control import permission_server


def test_make_poll_skips_until_after_confirm_and_returns_answer(monkeypatch):
    # After the anchor: our own "⚠️" confirm (MsgID CID), then the user's "sí".
    seq = [
        {"MsgID": "CID", "FromMe": True, "Text": "⚠️ Write config — sí/no",
         "Timestamp": "2026-07-14T10:00:01Z"},
        {"MsgID": "U", "FromMe": True, "Text": "sí", "Timestamp": "2026-07-14T10:00:05Z"},
    ]
    monkeypatch.setattr(permission_server.whatsapp_io, "list_self_messages",
                        lambda after, **kw: seq)
    poll = permission_server._make_poll("CID")
    msg = poll()
    assert msg is not None and msg["Text"] == "sí"


def test_make_poll_ignores_messages_before_confirm(monkeypatch):
    # A pre-existing note BEFORE the confirm must not be mistaken for the answer.
    seq = [
        {"MsgID": "OLD", "FromMe": True, "Text": "comprar pan", "Timestamp": "2026-07-14T09:59:59Z"},
        {"MsgID": "CID", "FromMe": True, "Text": "⚠️ …", "Timestamp": "2026-07-14T10:00:01Z"},
        {"MsgID": "U", "FromMe": True, "Text": "no", "Timestamp": "2026-07-14T10:00:05Z"},
    ]
    monkeypatch.setattr(permission_server.whatsapp_io, "list_self_messages",
                        lambda after, **kw: seq)
    assert permission_server._make_poll("CID")()["Text"] == "no"


def test_confirm_impl_denies_and_returns_json(monkeypatch):
    monkeypatch.setattr(permission_server.whatsapp_io, "send_self", lambda t, **kw: "CID")
    seq = [
        {"MsgID": "CID", "FromMe": True, "Text": "⚠️ Bash rm x — sí/no", "Timestamp": "t1"},
        {"MsgID": "U", "FromMe": True, "Text": "no", "Timestamp": "t2"},
    ]
    monkeypatch.setattr(permission_server.whatsapp_io, "list_self_messages",
                        lambda after, **kw: seq)
    monkeypatch.setattr(permission_server.config, "control_confirm_timeout", lambda: 300)
    out = permission_server.confirm_impl("Bash", {"command": "rm x"})
    assert json.loads(out)["behavior"] == "deny"
```

- [ ] **Step 2: Run it, verify it fails**

Run: `uv run pytest tests/test_control_permission_server.py -v`
Expected: FAIL (`ModuleNotFoundError: alfredo.control.permission_server`).

- [ ] **Step 3: Implement**

Create `alfredo/control/permission_server.py`:

```python
"""stdio MCP server exposing the `confirm` permission-prompt tool (destructive-op gate)."""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from mcp.server.fastmcp import FastMCP

from alfredo import config
from alfredo.control import permission, whatsapp_io

mcp = FastMCP("alfredo_perm")

# Prefixes of our own outbound (daemon + this server) messages — never an answer.
_OWN_PREFIXES = ("⚠️", "⏳", "📋", "✅", "❌", "🔄")
_ANCHOR_BUFFER_SECS = 30   # list-window start (now-buffer): comfortably before the confirm send


def _make_poll(confirm_msg_id: str | None) -> Callable[[], dict | None]:
    """Return a poll() yielding the next inbound answer that appears strictly AFTER
    our confirm message (identified by `confirm_msg_id`), skipping our own outbound
    markers. Returns None until such a message exists.

    The list window is anchored ONCE here (now minus a small buffer) so it stays fixed
    across poll() calls and always includes the confirm. `--after` is EXCLUSIVE at
    whole-second granularity (Task 1 §9.4), so we dedup by walking forward to the
    confirm MsgID rather than trusting a second-granularity timestamp cursor."""
    anchor = (datetime.now(timezone.utc) - timedelta(seconds=_ANCHOR_BUFFER_SECS)
              ).strftime("%Y-%m-%dT%H:%M:%SZ")

    def poll() -> dict | None:
        seen_confirm = confirm_msg_id is None   # no id → fall back to prefix-skip only
        for m in whatsapp_io.list_self_messages(anchor):
            if not seen_confirm:
                if m.get("MsgID") == confirm_msg_id:
                    seen_confirm = True
                continue
            text = (m.get("Text") or m.get("DisplayText") or "").strip()
            if not text or text.startswith(_OWN_PREFIXES):
                continue
            return m
        return None
    return poll


def confirm_impl(tool_name: str, tool_input: dict) -> str:
    decision = permission.decide(
        tool_name, tool_input,
        send=whatsapp_io.send_self,      # returns the confirm's MsgID
        make_poll=_make_poll,            # anchored on that MsgID
        sleep=time.sleep,
        now=time.monotonic,
        timeout=config.control_confirm_timeout())
    return json.dumps(decision)


# NOTE: Claude's --permission-prompt-tool calls this with a FIXED payload — the params
# MUST be named exactly `tool_name` and `input` (Task 1 §9.1). `input` shadows the
# builtin locally; that's intentional. `structured_output=False` is MANDATORY — a plain
# typed `-> str` return otherwise makes FastMCP emit structured content the CLI rejects
# ("Expected a single text block…", Task 1 §9.1).
@mcp.tool(structured_output=False)
def confirm(tool_name: str, input: dict) -> str:
    """Permission-prompt tool: confirm a destructive tool over WhatsApp."""
    return confirm_impl(tool_name, input)


if __name__ == "__main__":
    mcp.run()
```

- [ ] **Step 4: Run it, verify it passes**

Run: `uv run pytest tests/test_control_permission_server.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/control/permission_server.py tests/test_control_permission_server.py
git commit -m "feat(control): permission-prompt MCP server"
```

---

### Task 8: Daemon loop + CLI wiring

**Files:**
- Create: `alfredo/control/daemon.py`
- Modify: `alfredo/cli.py` (add the `control` subcommand)
- Test: `tests/test_control_daemon.py`

**Interfaces:**
- Consumes: `state`, `whatsapp_io`, `runner`, `config.control_prefix()`, `config.control_ack()`, `config.control_reply_cap()`, `config.control_poll_interval()`.
- Produces:
  - `daemon.select_commands(msgs: list[dict], *, last_msg_id: str | None, prefix: str) -> list[dict]`
  - `daemon.strip_prefix(text: str, prefix: str) -> str`
  - `daemon.handle_command(text: str, *, run, now, send) -> None` — built-in (`/reset`, `/status`) or a claude turn; sends the reply (capped).
  - `daemon.poll_once(*, run=run_cmd, now: str, send=whatsapp_io.send_self) -> int` — one sync→list→dispatch cycle; returns the number of commands handled.
  - `daemon.run() -> int` — the launchd entrypoint loop.
  - CLI: `alfredo control run [--once]`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_control_daemon.py
import json

from alfredo import config
from alfredo.control import daemon, state


def _envelope(result):
    return json.dumps({"is_error": False, "result": result, "session_id": "S"})


def test_select_commands_filters_prefix_and_boundary():
    msgs = [
        {"MsgID": "A", "FromMe": True, "Text": ". hola", "Timestamp": "t1"},
        {"MsgID": "B", "FromMe": True, "Text": "comprar pan", "Timestamp": "t2"},   # note
        {"MsgID": "C", "FromMe": True, "Text": "⏳ trabajando", "Timestamp": "t3"},  # ack
        {"MsgID": "D", "FromMe": True, "Text": ". items", "Timestamp": "t4"},
    ]
    got = daemon.select_commands(msgs, last_msg_id=None, prefix=".")
    assert [m["MsgID"] for m in got] == ["A", "D"]


def test_select_commands_skips_boundary_repeat():
    msgs = [{"MsgID": "A", "FromMe": True, "Text": ". hola", "Timestamp": "t1"}]
    assert daemon.select_commands(msgs, last_msg_id="A", prefix=".") == []


def test_poll_once_runs_command_and_replies(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {
        "own_jid": "5490000000000@s.whatsapp.net", "control": {"ack": False}})
    # wacli sync (returns ""), then messages list, then claude turn.
    page = json.dumps({"data": {"messages": [
        {"MsgID": "A", "FromMe": True, "Text": ". what is 6*7?", "Timestamp": "2026-07-14T10:00:00Z"}]}})
    def run(args, **kw):
        if args[1:3] == ["messages", "list"]:
            return page
        if args[0] == config.CLAUDE_BIN:
            return _envelope("42")
        return ""   # wacli sync
    sent = []
    n = daemon.poll_once(run=run, now="2026-07-14T10:00:01Z", send=sent.append)
    assert n == 1
    assert "42" in sent[-1]
    assert state.read_cursor()[1] == "A"   # cursor advanced to the command


def test_handle_reset_is_builtin(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {}})
    state.write_session("OLD", now="2026-07-14T09:00:00Z")
    called = []
    def run(args, **kw):
        called.append(args); return _envelope("x")
    sent = []
    daemon.handle_command("/reset", run=run, now="2026-07-14T10:00:00Z", send=sent.append)
    assert state.read_session() is None
    assert called == []                    # built-in: claude NOT invoked
    assert "🔄" in sent[-1]
```

- [ ] **Step 2: Run it, verify it fails**

Run: `uv run pytest tests/test_control_daemon.py -v`
Expected: FAIL (`ModuleNotFoundError: alfredo.control.daemon`).

- [ ] **Step 3: Implement the daemon**

Create `alfredo/control/daemon.py`:

```python
"""Control daemon: poll the self-chat, dispatch prefixed commands to a Claude turn."""
from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

from alfredo import config
from alfredo.control import runner, state, whatsapp_io
from alfredo.shell import ShellError, run_cmd
from alfredo.sources.base import Runner

# Prefixes of our own outbound messages — never treated as commands.
_OWN_PREFIXES = ("⚠️", "⏳", "📋", "✅", "❌", "🔄")


def strip_prefix(text: str, prefix: str) -> str:
    return text[len(prefix):].strip()


def select_commands(msgs: list[dict], *, last_msg_id: str | None, prefix: str) -> list[dict]:
    """Messages that are commands: FromMe, prefixed, not our own markers, not the
    inclusive-boundary repeat of the last processed message."""
    out = []
    for m in msgs:
        if m.get("MsgID") == last_msg_id:
            continue
        if not m.get("FromMe"):
            continue
        text = (m.get("Text") or m.get("DisplayText") or "")
        if text.startswith(_OWN_PREFIXES):
            continue
        if text.startswith(prefix):
            out.append(m)
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def handle_command(text: str, *, run: Runner, now: str, send) -> None:
    """Dispatch one command (already prefix-stripped). Built-ins handled locally;
    everything else is a Claude turn. Sends the (capped) reply via `send`."""
    body = text.strip()
    if body == "/reset":
        state.reset_session()
        send("🔄 hilo nuevo")
        return
    if body == "/status":
        sid = state.read_session()
        send(f"ℹ️ sesión={'activa' if sid else 'nueva'} · cwd={config.control_working_dir()}")
        return
    if body.startswith("/"):
        send("❓ comandos: /reset · /status  (o escribí una consulta normal)")
        return
    if config.control_ack():
        send("⏳ trabajando…")
    reply = runner.run_turn(body, run=run, now=now)
    send(reply[:config.control_reply_cap()])


def poll_once(*, run: Runner = run_cmd, now: str | None = None, send=whatsapp_io.send_self) -> int:
    """One sync → list → dispatch cycle. Returns number of commands handled."""
    now = now or _now_iso()
    # Best-effort store sync; don't abort the poll if it hiccups.
    try:
        run([config.WACLI_BIN, "sync", "--once", "--idle-exit", "20s", "--max-reconnect", "3m"])
    except ShellError as e:
        print(f"control: wacli sync failed: {e}", file=sys.stderr)

    last_ts, last_id = state.read_cursor()
    msgs = whatsapp_io.list_self_messages(last_ts, run=run)
    commands = select_commands(msgs, last_msg_id=last_id, prefix=config.control_prefix())
    for m in commands:
        # At-most-once: advance the cursor past this command BEFORE running it.
        state.write_cursor(m["Timestamp"], m["MsgID"])
        text = strip_prefix(m.get("Text") or m.get("DisplayText") or "", config.control_prefix())
        try:
            handle_command(text, run=run, now=now, send=send)
        except Exception as e:   # never let one bad command kill the daemon
            print(f"control: command failed: {e}", file=sys.stderr)
            send(f"❌ error interno: {str(e)[:300]}")
    # Advance past trailing non-command messages so they aren't re-listed forever.
    if msgs:
        state.write_cursor(msgs[-1]["Timestamp"], msgs[-1]["MsgID"])
    return len(commands)


def run() -> int:
    if not config.control_enabled():
        print("control: disabled (set [control] enabled=true in alfredo.local.toml)",
              file=sys.stderr)
        return 1
    interval = config.control_poll_interval()
    print(f"control: daemon up, polling every {interval}s", file=sys.stderr)
    while True:
        try:
            poll_once()
        except Exception as e:   # keep the loop alive; launchd also restarts us
            print(f"control: poll failed: {e}", file=sys.stderr)
        time.sleep(interval)
```

- [ ] **Step 4: Wire the CLI**

In `alfredo/cli.py`, add a handler and subparser. Add near the other `_cmd_*`:

```python
def _cmd_control(args) -> int:
    from alfredo.control import daemon
    if args.once:
        daemon.poll_once()
        return 0
    return daemon.run()
```

In `main()`, after the `work` subparser block and before `args = p.parse_args(argv)`:

```python
    pctl = sub.add_parser("control", help="WhatsApp self-chat control daemon")
    ctlsub = pctl.add_subparsers(dest="control_cmd", required=True)
    pctlr = ctlsub.add_parser("run", help="run the control daemon loop")
    pctlr.add_argument("--once", action="store_true",
                       help="run a single poll cycle and exit (for testing)")
    pctlr.set_defaults(func=_cmd_control)
```

Also update the module docstring line 1 to include `control`.

- [ ] **Step 5: Run daemon tests + full suite**

Run: `uv run pytest tests/test_control_daemon.py -v`
Expected: PASS.
Run: `uv run pytest`
Expected: whole suite green (no regressions in existing tests).

- [ ] **Step 6: Commit**

```bash
git add alfredo/control/daemon.py alfredo/cli.py tests/test_control_daemon.py
git commit -m "feat(control): daemon poll loop + `alfredo control run` CLI"
```

---

### Task 9: launchd agent + end-to-end smoke

**Files:**
- Create: `scripts/alfredo-control.sh`
- Create: `scripts/com.ramiroaraujo.alfredo-control.plist`
- Test: manual (real WhatsApp self-chat)

**Interfaces:**
- Consumes: `alfredo control run`. Mirrors the existing `scripts/alfredo-work-cron.sh` / `com.ramiroaraujo.alfredo-work.plist` for env + PATH + interpreter resolution.

- [ ] **Step 1: Read the existing agent scripts to mirror env/PATH/python**

Run: `cat scripts/alfredo-work-cron.sh scripts/com.ramiroaraujo.alfredo-work.plist`
Expected: note how they source `~/.alfredo/work.env`, set PATH, and invoke python (`uv run` vs a venv path). Reuse that exact mechanism below.

- [ ] **Step 2: Write the wrapper script**

Create `scripts/alfredo-control.sh` (align the PATH/python line with what Step 1 showed):

```bash
#!/usr/bin/env bash
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
cd "$(dirname "$0")/.."
[ -f "$HOME/.alfredo/work.env" ] && set -a && . "$HOME/.alfredo/work.env" && set +a
exec uv run python -m alfredo control run
```

Run: `chmod +x scripts/alfredo-control.sh`

- [ ] **Step 3: Write the launchd plist (KeepAlive, not scheduled)**

Create `scripts/com.ramiroaraujo.alfredo-control.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ramiroaraujo.alfredo-control</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/ramiroaraujo/Development/alfredo/scripts/alfredo-control.sh</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/Users/ramiroaraujo/Development/alfredo</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key>
  <string>/Users/ramiroaraujo/.alfredo/control.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/ramiroaraujo/.alfredo/control.log</string>
</dict>
</plist>
```

- [ ] **Step 4: Enable the control channel in local config**

Add to `~/.alfredo/alfredo.local.toml` (NOT committed — it's outside the repo):

```toml
[control]
enabled = true
```

- [ ] **Step 5: Load the agent and verify it's up**

Run:
```bash
cp scripts/com.ramiroaraujo.alfredo-control.plist ~/Library/LaunchAgents/
launchctl unload ~/Library/LaunchAgents/com.ramiroaraujo.alfredo-control.plist 2>/dev/null || true
launchctl load ~/Library/LaunchAgents/com.ramiroaraujo.alfredo-control.plist
sleep 3 && tail -n 20 ~/.alfredo/control.log
```
Expected: log shows `control: daemon up, polling every 12s`.

- [ ] **Step 6: Smoke — safe query**

From your phone, send to your self-chat: `. ¿cuántos items abiertos tengo?`
Expected: within ~15s you receive `⏳ trabajando…` then a reply. Confirm in `~/.alfredo/control.log` that a claude turn ran.

- [ ] **Step 7: Smoke — destructive op + confirmation**

Send: `. creá un archivo /tmp/alfredo-control-smoke.txt con la palabra hola`
Expected: you receive `⚠️ ✍️ Write /tmp/alfredo-control-smoke.txt … — respondé sí / no`. Reply `sí`. Then a success reply; verify `cat /tmp/alfredo-control-smoke.txt` → `hola`. Repeat once replying `no` and confirm the file is NOT written.

- [ ] **Step 8: Smoke — reset**

Send: `. /reset` → expect `🔄 hilo nuevo`. Then `. ¿cuál era mi mensaje anterior?` should NOT recall pre-reset context.

- [ ] **Step 9: Commit the ops files**

```bash
git add scripts/alfredo-control.sh scripts/com.ramiroaraujo.alfredo-control.plist
git commit -m "feat(control): launchd agent + wrapper for the control daemon"
```

---

## Notes for the implementer

- **Order matters for de-risking:** Task 1 (spike) confirms the two contracts the rest assumes. If any assumption is wrong, the fix is localized: permission I/O shape → Task 6/7; `--allowedTools` join or session-id rotation → Task 5 `build_args`/`run_turn`; wacli cursor/anchor → Task 4 + Task 7 `_make_poll`.
- **Loop-safety invariant:** every message the daemon or permission server sends begins with one of `⚠️ ⏳ 📋 ✅ ❌ 🔄` (or otherwise never with the command prefix). `select_commands` and `_make_poll` both rely on this. Keep that invariant if you add new outbound messages.
- **`--dangerously-skip-permissions` is intentionally NOT used** — the permission-prompt tool is the gate. Do not add it.
