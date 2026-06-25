from alfredo import db, notifier, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    return conn


def _cand(ref):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J", ts="2026-06-20T10:00:00Z", text="t")


def test_build_digest_none_when_empty(tmp_db):
    conn = _setup(tmp_db)
    assert notifier.build_digest(conn, today="2026-06-21") is None


def test_build_digest_counts_review_and_due_soon_notices(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1"), _cand("M2")], [
        Verdict(source_ref="M1", kind="uncertain", status="pending_review",
                title="¿Reunión?", confidence=0.4, agent_question="¿quién?"),
        Verdict(source_ref="M2", kind="notice", status="open",
                title="Acto fin de año", due_date="2026-06-22", confidence=0.9),
    ])
    digest = notifier.build_digest(conn, today="2026-06-21")
    assert "1 para revisar" in digest
    assert "vence" in digest
    assert "Acto fin de año" in digest


def test_build_digest_ignores_open_actions(tmp_db):
    conn = _setup(tmp_db)
    # An open action with a near due date must NOT trigger the digest (it goes to Reminders).
    store.apply_verdicts(conn, [_cand("M1")], [
        Verdict(source_ref="M1", kind="action", status="open",
                title="Pagar algo", due_date="2026-06-22", confidence=0.9)])
    assert notifier.build_digest(conn, today="2026-06-21") is None


def test_notify_sends_to_own_jid(tmp_db, local_config):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1")], [
        Verdict(source_ref="M1", kind="uncertain", status="pending_review",
                title="X", confidence=0.4, agent_question="?")])
    sent = {}

    def run(args):
        sent["args"] = args
        return ""

    assert notifier.notify(conn, today="2026-06-21", run=run) is True
    assert "--to" in sent["args"]
    from alfredo import config
    own = config.own_jid()
    assert own and own in sent["args"]


def test_digest_includes_new_breakdown(tmp_db):
    conn = _setup(tmp_db)
    digest = notifier.build_digest(conn, today="2026-06-21",
                                   new_by_kind={"action": 1, "notice": 1})
    assert "🆕 2 nuevos: 1 acción, 1 notice" in digest


def test_digest_fires_on_new_only(tmp_db):
    conn = _setup(tmp_db)   # no pending_review, no due-soon notices
    assert notifier.build_digest(conn, today="2026-06-21", new_by_kind={"action": 1}) is not None
    assert notifier.build_digest(conn, today="2026-06-21", new_by_kind=None) is None


def test_notify_false_when_nothing(tmp_db):
    conn = _setup(tmp_db)
    called = []
    assert notifier.notify(conn, today="2026-06-21",
                           run=lambda a: called.append(a)) is False
    assert called == []
