"""Collector de WhatsApp vía wacli."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd, run_wacli
from alfredo.sources.base import Candidate, Runner, SELF_SENDER


# wacli rellena Text/MediaCaption con estos placeholders cuando no hay caption real
# (ej. notas de voz). No son contenido → se ignoran para no generar items basura.
_MEDIA_PLACEHOLDERS = {"[audio]", "[image]", "[video]", "[sticker]", "[gif]", "[document]"}

# Adjuntos que vale la pena leer con visión. audio (transcripción), video y sticker
# quedan afuera (sin valor de visión / otro problema).
_ENRICHABLE_MEDIA = {"document", "image"}

# wacli renderiza esto cuando un mensaje no-media no tiene texto útil (reacciones,
# replies vacíos, tipos no soportados). No es contenido → se saltea.
_EMPTY_TEXT_PLACEHOLDERS = {"(message)"}


def _media_text(m: dict) -> str:
    """Texto útil de un mensaje con adjunto: '[adjunto: <nombre>] <caption>'.
    El filename suele traer la data (fechas en invitaciones); el caption la completa.
    Devuelve '' si no hay ni nombre ni caption (imagen pelada → queda para OCR)."""
    caption = (m.get("MediaCaption") or m.get("Text") or "").strip()
    if caption.lower() in _MEDIA_PLACEHOLDERS:
        caption = ""
    filename = (m.get("Filename") or "").strip()
    bits = []
    if filename:
        bits.append(f"[adjunto: {filename}]")
    if caption:
        bits.append(caption)
    return " ".join(bits).strip()


_MAX_PAGES = 100   # tope de seguridad: limit * _MAX_PAGES mensajes por canal/corrida


def _candidate_from_msg(m: dict, ext_id: str, name: str, is_dm: bool) -> Candidate | None:
    """Convierte un mensaje crudo de wacli en Candidate, o None si se descarta
    (revocado, propio en grupo, media no-visual, o texto vacío)."""
    if m.get("Revoked"):
        return None
    from_me = m.get("FromMe")
    if from_me and not is_dm:
        return None   # en grupos ignoramos lo propio; en DMs lo usamos como contexto de ack
    media_type = m.get("MediaType")
    if media_type:
        if media_type not in _ENRICHABLE_MEDIA:
            return None   # audio/video/sticker: sin valor de visión
        # Adjunto a enriquecer: texto inicial '[adjunto: nombre] caption' (puede quedar
        # vacío); el paso de enriquecimiento lo completa con visión.
        text = _media_text(m)
    else:
        media_type = None
        text = (m.get("DisplayText") or m.get("Text") or "").strip()
        if not text or text.lower() in _EMPTY_TEXT_PLACEHOLDERS:
            return None
    sender = SELF_SENDER if from_me else (m.get("SenderName") or m.get("SenderJID") or "?")
    return Candidate.from_text(
        channel_kind="whatsapp", channel_ext_id=ext_id, channel_name=name,
        source_ref=m["MsgID"], sender=sender, ts=m["Timestamp"],
        text=text, media_type=media_type,
    )


def collect_whatsapp(
    ext_id: str,
    name: str,
    *,
    after: str | None,
    run: Runner = run_cmd,
    limit: int = 200,
) -> list[Candidate]:
    """Trae todos los mensajes nuevos del chat desde `after`, paginando: wacli corta
    en `limit`, así que avanzamos --after hasta una página corta. Dedup por MsgID
    (el borde se repite con --after inclusivo)."""
    is_dm = ext_id.endswith("@s.whatsapp.net")
    out: list[Candidate] = []
    seen: set[str] = set()
    cursor = after
    for _ in range(_MAX_PAGES):
        args = [config.WACLI_BIN, "messages", "list",
                "--chat", ext_id, "--json", "--asc", "--limit", str(limit)]
        if cursor:
            args += ["--after", cursor]
        payload = json.loads(run_wacli(args, run=run))
        # wacli puede devolver data o messages como null (canal sin mensajes en la ventana).
        messages = (payload.get("data") or {}).get("messages") or []
        if not messages:
            break
        new_in_page = 0
        last_ts = cursor
        for m in messages:
            last_ts = m.get("Timestamp") or last_ts
            if m.get("MsgID") in seen:
                continue
            seen.add(m.get("MsgID"))
            new_in_page += 1
            cand = _candidate_from_msg(m, ext_id, name, is_dm)
            if cand is not None:
                out.append(cand)
        if len(messages) < limit:   # última página
            break
        if new_in_page == 0:        # página llena pero sin mensajes nuevos → no avanzar (anti-loop)
            break
        cursor = last_ts
    return out


def fetch_message_ts(chat: str, msg_id: str, *, run: Runner = run_cmd) -> str | None:
    """Trae el Timestamp (RFC3339) de un mensaje por chat+MsgID vía wacli. None si no está."""
    args = [config.WACLI_BIN, "messages", "show",
            "--chat", chat, "--id", msg_id, "--json"]
    payload = json.loads(run_wacli(args, run=run))
    if not payload.get("success"):
        return None
    return (payload.get("data") or {}).get("Timestamp") or None
