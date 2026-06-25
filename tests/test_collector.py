from datetime import datetime, timezone

from alfredo import db, collector
from alfredo.seeds import seed_channels


def test_collect_new_uses_seed_window_when_no_watermark(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    # A single core WhatsApp channel to isolate.
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")

    seen_after = {}

    def fake_wa(ext_id, name, *, after, run, limit=200):
        seen_after[ext_id] = after
        from alfredo.sources.base import Candidate
        return [Candidate.from_text(channel_kind="whatsapp", channel_ext_id=ext_id,
                channel_name=name, source_ref="M1", sender="J",
                ts="2026-06-20T00:00:00Z", text="hola")]

    monkeypatch.setattr(collector, "collect_whatsapp", fake_wa)
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])

    now = datetime(2026, 6, 21, tzinfo=timezone.utc)
    cands = collector.collect_new(conn, seed_days=30, now=now)
    assert [c.source_ref for c in cands] == ["M1"]
    # after ≈ now - 30d in RFC3339.
    assert seen_after["x@g.us"].startswith("2026-05-22")


def test_collect_new_uses_watermark_when_present(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    db.set_watermark(conn, "x@g.us", "2026-06-10T12:00:00Z", "OLD")

    seen = {}

    def fake_wa(ext_id, name, *, after, run, limit=200):
        seen["after"] = after
        return []

    monkeypatch.setattr(collector, "collect_whatsapp", fake_wa)
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])
    collector.collect_new(conn, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert seen["after"] == "2026-06-10T12:00:00Z"


def test_collect_new_skips_ignored_and_candidate(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="ig@g.us", name="IG", tier="ignored")
    db.upsert_channel(conn, kind="whatsapp", ext_id="ca@g.us", name="CA", tier="candidate")
    called = []
    monkeypatch.setattr(collector, "collect_whatsapp",
                        lambda e, n, **k: called.append(e) or [])
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])
    collector.collect_new(conn, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert called == []  # neither ignored nor candidate are collected


def test_collect_new_email_uses_watermark_date(tmp_db, monkeypatch):
    # Regression: the email watermark is 'YYYY-MM-DD' and must be converted to
    # 'YYYY/MM/DD' for the Gmail `after:` query.
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="email", ext_id="colegio.example", name="C", tier="core")
    db.set_watermark(conn, "colegio.example", "2026-06-15", "g_old")

    seen = {}

    def fake_gmail(*, after_date, run):
        seen["after_date"] = after_date
        return []

    monkeypatch.setattr(collector, "collect_whatsapp", lambda *a, **k: [])
    monkeypatch.setattr(collector, "collect_gmail", fake_gmail)
    collector.collect_new(conn, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert seen["after_date"] == "2026/06/15"
