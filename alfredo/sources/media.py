"""Attachment enrichment: download the media with wacli and read it with claude (vision).

The collector marks candidates with `media_type`; here we download them and pass them to
a multimodal `claude -p --allowedTools Read` call (no API key, same as the
classifier) to extract their content as text. Anything that adds nothing is discarded.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from alfredo import config
from alfredo.shell import ShellError, run_cmd, run_wacli
from alfredo.sources.base import Candidate, Runner

_VISION_TIMEOUT = 180        # seconds per attachment
_VISION_CONCURRENCY = 6      # parallel downloads+reads (I/O-bound: subprocess)
_NOTHING = "NADA"            # agreed-upon response when the attachment adds nothing

_VISION_PROMPT = (
    "Leé el archivo {path} (es un adjunto de un grupo de WhatsApp de colegio: puede ser "
    "una invitación, flyer, comunicado o comprobante). Resumí en 1-3 líneas qué dice, con "
    "foco en evento, fecha, hora, lugar, monto o acción requerida. Si no contiene nada útil "
    "(foto social, meme, sticker), respondé exactamente: NADA."
)


def describe_media(chat: str, msg_id: str, *, run: Runner = run_cmd,
                   model: str | None = None) -> str | None:
    """Downloads the attachment and reads it with claude. Returns a text summary, or None if the
    download fails, claude fails, or the content adds nothing."""
    try:
        dl = json.loads(run_wacli([config.WACLI_BIN, "media", "download",
                                   "--chat", chat, "--id", msg_id, "--json"], run=run))
    except (ShellError, ValueError):
        return None   # expired media (HTTP 410) / not downloadable → skip, don't abort
    if not dl.get("success"):
        return None
    path = (dl.get("data") or {}).get("path")
    if not path:
        return None

    args = [config.CLAUDE_BIN, "-p", _VISION_PROMPT.format(path=path),
            "--allowedTools", "Read", "--output-format", "json",
            "--model", model or config.VISION_MODEL]
    try:
        envelope = json.loads(run(args, strip_anthropic_key=True, timeout=_VISION_TIMEOUT))
    except Exception:
        return None   # transient blip from claude -p → degrade to skip, don't abort
    if envelope.get("is_error"):
        return None

    result = (envelope.get("result") or "").strip()
    if result.startswith("```"):           # claude sometimes wraps in fences
        result = result.strip("`").strip()
    if not result or result.upper() == _NOTHING:
        return None
    return result


def enrich(cands: list[Candidate], *, run: Runner = run_cmd,
           model: str | None = None) -> list[Candidate]:
    """Replaces the text of media candidates with their vision description.
    Text candidates pass through intact; media candidates without useful content are discarded.
    Preserves order."""
    media_idx = [i for i, c in enumerate(cands) if c.media_type]
    if not media_idx:
        return list(cands)

    def describe(i: int):
        c = cands[i]
        return describe_media(c.channel_ext_id, c.source_ref, run=run, model=model)

    with ThreadPoolExecutor(max_workers=min(_VISION_CONCURRENCY, len(media_idx))) as ex:
        descs = dict(zip(media_idx, ex.map(describe, media_idx)))

    out: list[Candidate] = []
    for i, c in enumerate(cands):
        if c.media_type is None:
            out.append(c)
            continue
        desc = descs.get(i)
        if not desc:
            continue   # attachment without useful content → discarded
        new_text = (c.text + "\n" + desc).strip() if c.text else desc
        out.append(c.with_text(new_text))
    return out
