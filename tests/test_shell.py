import pytest

from alfredo import shell


def test_run_cmd_returns_stdout():
    out = shell.run_cmd(["printf", "hola"])
    assert out == "hola"


def test_run_cmd_raises_on_failure():
    with pytest.raises(shell.ShellError) as exc:
        shell.run_cmd(["sh", "-c", "echo boom >&2; exit 3"])
    assert exc.value.returncode == 3
    assert "boom" in exc.value.stderr


def test_run_cmd_strips_anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-be-removed")
    out = shell.run_cmd(
        ["sh", "-c", 'echo "key=[${ANTHROPIC_API_KEY:-unset}]"'],
        strip_anthropic_key=True,
    )
    assert out.strip() == "key=[unset]"


def _lock_error(args):
    return shell.ShellError(args, 1, '{"success":false,"error":"store is locked (another wacli is running?)"}')


def test_run_wacli_returns_on_first_success():
    calls = []

    def run(args, **kw):
        calls.append(args)
        return "ok"

    assert shell.run_wacli(["wacli", "chats"], run=run, _sleep=lambda _s: None) == "ok"
    assert len(calls) == 1


def test_run_wacli_retries_on_store_lock_then_succeeds():
    n = {"i": 0}
    slept = []

    def run(args, **kw):
        n["i"] += 1
        if n["i"] < 3:
            raise _lock_error(args)
        return "ok"

    out = shell.run_wacli(["wacli", "messages", "list"], run=run, _sleep=slept.append)
    assert out == "ok"
    assert n["i"] == 3            # failed twice on lock, 3rd succeeded
    assert len(slept) == 2        # waited between retries


def test_run_wacli_does_not_retry_other_errors():
    calls = []

    def run(args, **kw):
        calls.append(args)
        raise shell.ShellError(args, 2, "unrelated boom")

    with pytest.raises(shell.ShellError):
        shell.run_wacli(["wacli", "chats"], run=run, _sleep=lambda _s: None)
    assert len(calls) == 1        # does not retry errors that are not lock errors


def test_run_wacli_gives_up_after_attempts_and_raises_lock_error():
    def run(args, **kw):
        raise _lock_error(args)

    with pytest.raises(shell.ShellError) as exc:
        shell.run_wacli(["wacli", "chats"], run=run, attempts=3, _sleep=lambda _s: None)
    assert "store is locked" in str(exc.value)
