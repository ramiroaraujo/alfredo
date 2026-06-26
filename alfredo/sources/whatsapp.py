"""WhatsApp collector via wacli."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd, run_wacli
from alfredo.sources.base import Candidate, Runner, SELF_SENDER


# wacli fills Text/MediaCaption with these placeholders when there's no real caption
# (e.g. voice notes). They're not content → ignored so we don't generate junk items.
_MEDIA_PLACEHOLDERS = {"[audio]", "[image]", "[video]", "[sticker]", "[gif]", "[document]"}

# Attachments enriched with vision (read as text).
_ENRICHABLE_MEDIA = {"document", "image"}
# Voice notes — enriched via transcription instead of vision (wacli MediaType "audio").
_AUDIO_MEDIA = {"audio"}
# video and sticker are still dropped (no enrichment path).

# wacli renders this when a non-media message has no useful text (reactions,
# empty replies, unsupported types). It's not content → skipped.
_EMPTY_TEXT_PLACEHOLDERS = {"(message)"}


def _media_text(m: dict) -> str:
    """Useful text of a message with an attachment: '[adjunto: <name>] <caption>'.
    The filename often carries the data (dates in invitations); the caption completes it.
    Returns '' if there's neither name nor caption (bare image → left for OCR)."""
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


_MAX_PAGES = 100   # safety cap: limit * _MAX_PAGES messages per channel/run


def _candidate_from_msg(m: dict, ext_id: str, name: str, is_dm: bool) -> Candidate | None:
    """Converts a raw wacli message into a Candidate, or None if discarded
    (revoked, own message in a group, non-enrichable media, or empty text)."""
    if m.get("Revoked"):
        return None
    from_me = m.get("FromMe")
    if from_me and not is_dm:
        return None   # in groups we ignore our own; in DMs we use it as ack context
    media_type = m.get("MediaType")
    if media_type:
        if media_type not in _ENRICHABLE_MEDIA and media_type not in _AUDIO_MEDIA:
            return None   # video/sticker: no enrichment path
        # Attachment to enrich: vision (image/document) or transcription (audio).
        # Initial text is '[adjunto: name] caption' (often empty for voice notes);
        # the enrichment step completes it.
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
    """Fetches all new messages from the chat since `after`, paginating: wacli caps
    at `limit`, so we advance --after until a short page. Dedup by MsgID
    (the boundary repeats with inclusive --after)."""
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
        # wacli may return data or messages as null (channel with no messages in the window).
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
        if len(messages) < limit:   # last page
            break
        if new_in_page == 0:        # full page but no new messages → don't advance (anti-loop)
            break
        cursor = last_ts
    return out


def fetch_message_ts(chat: str, msg_id: str, *, run: Runner = run_cmd) -> str | None:
    """Fetches the Timestamp (RFC3339) of a message by chat+MsgID via wacli. None if not found."""
    args = [config.WACLI_BIN, "messages", "show",
            "--chat", chat, "--id", msg_id, "--json"]
    payload = json.loads(run_wacli(args, run=run))
    if not payload.get("success"):
        return None
    return (payload.get("data") or {}).get("Timestamp") or None
