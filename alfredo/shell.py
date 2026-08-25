"""Subprocess wrapper: the single gateway to the external CLIs."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

# wacli serializes access to its store; if another instance (e.g. another session) holds
# it, it exits with this error. We retry instead of aborting the run.
_WACLI_LOCK_MARKERS = ("store is locked", "store locked")


class ShellError(Exception):
    def __init__(self, args_list: list[str], returncode: int, stderr: str):
        self.args_list = args_list
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{args_list[0]} exited with {returncode}: {stderr.strip()[:300]}")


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


_HEADLESS_GRAVE = Path.home() / ".claude" / "projects-headless"


def discard_transcript(session_id: str | None) -> None:
    """Move a one-shot claude -p transcript out of ~/.claude/projects so session
    browsers (Orca, /resume) don't list cron runs. Best-effort, never raises.
    Do NOT call for resumable sessions (control channel): --resume needs the
    transcript to stay in ~/.claude/projects."""
    if not session_id:
        return
    try:
        for src in (Path.home() / ".claude" / "projects").glob(f"*/{session_id}.jsonl"):
            dest = _HEADLESS_GRAVE / src.parent.name
            dest.mkdir(parents=True, exist_ok=True)
            src.rename(dest / src.name)
    except OSError:
        pass


def run_wacli(args, *, run=run_cmd, attempts: int = 6, base_delay: float = 1.0,
              _sleep=time.sleep, **kw) -> str:
    """Run a wacli command, retrying on 'store locked' (another wacli instance
    running in parallel). Linear backoff. Any other error propagates without retrying."""
    last: ShellError | None = None
    for i in range(attempts):
        try:
            return run(args, **kw)
        except ShellError as e:
            if not any(mk in str(e).lower() for mk in _WACLI_LOCK_MARKERS):
                raise
            last = e
            if i < attempts - 1:
                _sleep(base_delay * (i + 1))
    raise last
