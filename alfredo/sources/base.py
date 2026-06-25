"""Tipos compartidos por los collectors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Runner = Callable[[list[str]], str]

EXCERPT_LEN = 280

SELF_SENDER = "Ramiro (vos)"   # etiqueta de los mensajes propios (FromMe) en DMs


@dataclass
class Candidate:
    channel_kind: str       # 'whatsapp' | 'email'
    channel_ext_id: str     # jid o dominio/email
    channel_name: str
    source_ref: str         # MsgID o id de Gmail
    sender: str
    ts: str                 # RFC3339 (WhatsApp) o 'YYYY-MM-DD' (Gmail)
    text: str
    excerpt: str
    media_type: str | None = None   # 'document'|'image' si es adjunto a enriquecer con visión

    @classmethod
    def from_text(cls, *, channel_kind, channel_ext_id, channel_name,
                  source_ref, sender, ts, text, media_type=None) -> "Candidate":
        return cls(
            channel_kind=channel_kind,
            channel_ext_id=channel_ext_id,
            channel_name=channel_name,
            source_ref=source_ref,
            sender=sender,
            ts=ts,
            text=text,
            excerpt=text[:EXCERPT_LEN],
            media_type=media_type,
        )

    def with_text(self, text: str) -> "Candidate":
        """Devuelve copia con texto (y excerpt) reemplazados — usado tras enriquecer media."""
        from dataclasses import replace
        return replace(self, text=text, excerpt=text[:EXCERPT_LEN])
