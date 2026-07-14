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


def test_run_turn_shell_error_returns_error_string(tmp_db, monkeypatch):
    from alfredo.shell import ShellError
    monkeypatch.setattr(config, "load_local", lambda: {"control": {}})
    state.write_session("KEEP", now="2026-07-14T09:00:00Z")
    def run(args, **kw):
        raise ShellError(args, 1, "boom")
    out = runner.run_turn("x", run=run, now="2026-07-14T10:00:00Z")
    assert out.startswith("❌")
    assert state.read_session() == "KEEP"
