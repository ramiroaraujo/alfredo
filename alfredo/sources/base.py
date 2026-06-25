"""Types shared by the collectors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Runner = Callable[[list[str]], str]

EXCERPT_LEN = 280

SELF_SENDER = "Ramiro (vos)"   # label for one's own messages (FromMe) in DMs


@dataclass
class Candidate:
    channel_kind: str       # 'whatsapp' | 'email'
    channel_ext_id: str     # jid or domain/email
    channel_name: str
    source_ref: str         # MsgID or Gmail id
    sender: str
    ts: str                 # RFC3339 (WhatsApp) or 'YYYY-MM-DD' (Gmail)
    text: str
    excerpt: str
    media_type: str | None = None   # 'document'|'image' if it's an attachment to enrich with vision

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
        """Returns a copy with text (and excerpt) replaced — used after enriching media."""
        from dataclasses import replace
        return replace(self, text=text, excerpt=text[:EXCERPT_LEN])
