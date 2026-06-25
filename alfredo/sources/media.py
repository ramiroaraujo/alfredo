"""Enriquecimiento de adjuntos: baja el media con wacli y lo lee con claude (visión).

El collector marca los candidatos con `media_type`; acá los bajamos y los pasamos a
una llamada multimodal `claude -p --allowedTools Read` (sin API key, igual que el
classifier) para extraer su contenido como texto. Lo que no aporta nada se descarta.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from alfredo import config
from alfredo.shell import ShellError, run_cmd, run_wacli
from alfredo.sources.base import Candidate, Runner

_VISION_TIMEOUT = 180        # segundos por adjunto
_VISION_CONCURRENCY = 6      # descargas+lecturas en paralelo (I/O-bound: subprocess)
_NOTHING = "NADA"            # respuesta acordada cuando el adjunto no aporta nada

_VISION_PROMPT = (
    "Leé el archivo {path} (es un adjunto de un grupo de WhatsApp de colegio: puede ser "
    "una invitación, flyer, comunicado o comprobante). Resumí en 1-3 líneas qué dice, con "
    "foco en evento, fecha, hora, lugar, monto o acción requerida. Si no contiene nada útil "
    "(foto social, meme, sticker), respondé exactamente: NADA."
)


def describe_media(chat: str, msg_id: str, *, run: Runner = run_cmd,
                   model: str | None = None) -> str | None:
    """Baja el adjunto y lo lee con claude. Devuelve un resumen de texto, o None si la
    descarga falla, claude falla, o el contenido no aporta nada."""
    try:
        dl = json.loads(run_wacli([config.WACLI_BIN, "media", "download",
                                   "--chat", chat, "--id", msg_id, "--json"], run=run))
    except (ShellError, ValueError):
        return None   # media expirado (HTTP 410) / no descargable → saltear, no abortar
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
        return None   # blip transitorio de claude -p → degradar a skip, no abortar
    if envelope.get("is_error"):
        return None

    result = (envelope.get("result") or "").strip()
    if result.startswith("```"):           # claude a veces envuelve en fences
        result = result.strip("`").strip()
    if not result or result.upper() == _NOTHING:
        return None
    return result


def enrich(cands: list[Candidate], *, run: Runner = run_cmd,
           model: str | None = None) -> list[Candidate]:
    """Reemplaza el texto de los candidatos con media por su descripción de visión.
    Los de texto pasan intactos; los de media sin contenido útil se descartan.
    Mantiene el orden."""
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
            continue   # adjunto sin contenido útil → se descarta
        new_text = (c.text + "\n" + desc).strip() if c.text else desc
        out.append(c.with_text(new_text))
    return out
