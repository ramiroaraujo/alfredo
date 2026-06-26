"""Local speech-to-text for WhatsApp voice notes via mlx-whisper.

In-process, no API key, no cloud — audio never leaves the machine. The model is
pulled from the HuggingFace cache on first use and reused (mlx_whisper caches the
loaded model with an internal lru_cache, so sequential calls don't reload it).
"""
from __future__ import annotations

from collections.abc import Callable

from alfredo import config

Backend = Callable[[str], str]   # audio path -> raw transcript text (may be empty)

_MIN_CHARS = 4   # below this, treat as a silence/music hallucination → discard


def _mlx_backend(path: str) -> str:
    import mlx_whisper   # lazy: heavy, Apple-Silicon-only; only imported when audio appears
    res = mlx_whisper.transcribe(
        path, path_or_hf_repo=config.WHISPER_MODEL, language=config.TRANSCRIBE_LANG)
    return (res.get("text") or "").strip()


def transcribe(path: str, *, backend: Backend = _mlx_backend) -> str | None:
    """Transcribes the audio at `path`. Returns the text, or None if the backend
    fails or the result is too short to be real content."""
    try:
        text = backend(path).strip()
    except Exception:
        return None   # model load / decode failure → skip, don't abort the run
    return text if len(text) >= _MIN_CHARS else None
