"""Wrapper de subprocess: única puerta a las CLIs externas."""
from __future__ import annotations

import os
import subprocess
import time

# wacli serializa el acceso a su store; si otra instancia (p.ej. otra sesión) lo tiene
# tomado, sale con este error. Reintentamos en vez de abortar la corrida.
_WACLI_LOCK_MARKERS = ("store is locked", "store locked")


class ShellError(Exception):
    def __init__(self, args_list: list[str], returncode: int, stderr: str):
        self.args_list = args_list
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{args_list[0]} salió con {returncode}: {stderr.strip()[:300]}")


def run_cmd(
    args: list[str],
    *,
    strip_anthropic_key: bool = False,
    input_text: str | None = None,
    timeout: int = 300,
) -> str:
    """Corre `args`, devuelve stdout. Levanta ShellError si returncode != 0."""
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
    )
    if proc.returncode != 0:
        raise ShellError(args, proc.returncode, proc.stderr)
    return proc.stdout


def run_wacli(args, *, run=run_cmd, attempts: int = 6, base_delay: float = 1.0,
              _sleep=time.sleep, **kw) -> str:
    """Corre un comando wacli reintentando ante 'store locked' (otra instancia de wacli
    corriendo en paralelo). Backoff lineal. Cualquier otro error se propaga sin reintentar."""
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
