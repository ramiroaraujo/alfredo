from datetime import datetime, timezone

from alfredo.work import context as work_context
from alfredo.work import pipeline
from alfredo.work.context import work_conn
from alfredo.work.pipeline import run_work_pipeline
from tests.test_slack_source import fake_http


def test_pipeline_end_to_end(work_db, monkeypatch):
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [{"id": "D1", "is_im": True, "user": "U_BOB"}]},
        "users.info": {"ok": True, "user": {"real_name": "Bob"}},
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "can you review PR 42?"}]},
        "search.messages": {"ok": True, "messages": {"matches": []}},
    })

    # isolate dedup: identity (its own LLM behavior is tested elsewhere)
    import alfredo.work.pipeline as P
    monkeypatch.setattr(P.deduper, "resolve",
                        lambda conn, cands, verdicts, **k: P.deduper.ResolveResult(new_items=verdicts, updates=[]))

    def run(args, **kw):   # claude -p classifier
        return ('{"is_error": false, "result": "[{\\"ref\\": \\"D1:1718900100.000200\\", '
                '\\"kind\\": \\"action\\", \\"title\\": \\"Review PR 42\\", \\"urgency\\": \\"high\\"}]"}')

    res = run_work_pipeline(conn, token="t", http=http, run=run,
                            now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    assert res["items"] == 1
    row = conn.execute("SELECT kind, title, urgency FROM items").fetchone()
    assert (row["kind"], row["title"], row["urgency"]) == ("action", "Review PR 42", "high")
    # watermark advanced for the DM channel
    assert conn.execute("SELECT count(*) FROM watermarks WHERE channel_ext_id='D1'").fetchone()[0] == 1


def test_run_work_pipeline_isolates_deduper_failure(work_db, monkeypatch):
    """If deduper.resolve raises, the run must not crash: it falls back to inserting
    verdicts without dedup (ResolveResult(new_items=verdicts, updates=[]))."""
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [{"id": "D1", "is_im": True, "user": "U_BOB"}]},
        "users.info": {"ok": True, "user": {"real_name": "Bob"}},
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "can you review PR 42?"}]},
        "search.messages": {"ok": True, "messages": {"matches": []}},
    })

    import alfredo.work.pipeline as P

    def boom(*a, **k):
        raise RuntimeError("dedup LLM down")

    monkeypatch.setattr(P.deduper, "resolve", boom)

    def run(args, **kw):   # claude -p classifier
        return ('{"is_error": false, "result": "[{\\"ref\\": \\"D1:1718900100.000200\\", '
                '\\"kind\\": \\"action\\", \\"title\\": \\"Review PR 42\\", \\"urgency\\": \\"high\\"}]"}')

    # deduper blows up → falls back to inserting the verdicts without dedup, does not crash.
    res = run_work_pipeline(conn, token="t", http=http, run=run,
                            now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    assert res["items"] == 1


def test_pipeline_uses_opus_model_and_seed_window(work_db, monkeypatch):
    # The work pipeline must collect over WORK_SEED_DAYS (7) and classify on
    # WORK_CLASSIFIER_MODEL (opus) — verified by intercepting the collaborators.
    from alfredo import config

    captured = {}

    def fake_collect(conn, *, token=None, http=None, now=None,
                     seed_days=config.SEED_DAYS, broad=False):
        captured["seed_days"] = seed_days
        return []

    def fake_classify(cands, *, today, dismissed_hints=(), run=None,
                      prompt_path=None, context=None, model=None):
        captured["model"] = model
        return []

    monkeypatch.setattr(pipeline.work_collector, "collect_work", fake_collect)
    monkeypatch.setattr(pipeline.classifier, "classify", fake_classify)

    conn = work_context.work_conn()
    pipeline.run_work_pipeline(conn, token="x-fake-token", run=lambda *a, **k: "")

    assert captured["seed_days"] == config.WORK_SEED_DAYS == 7
    assert captured["model"] == config.WORK_CLASSIFIER_MODEL


def test_pipeline_runs_followup_pass(work_db, monkeypatch):
    # The pipeline must run the follow-up pass after the incoming pass and persist a
    # followup item + report counts. Both passes' collaborators are intercepted.
    from alfredo.work import pipeline, followup
    from alfredo.work.followup import FollowupUnit, FollowupVerdict

    monkeypatch.setattr(pipeline.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.classifier, "classify", lambda *a, **k: [])

    unit = FollowupUnit(channel_id="C9", channel_name="eng", conv_key="C9",
                        ask_ts="1718900100.000200", ask_text="approval?",
                        transcript="t", permalink="https://x/p1")
    monkeypatch.setattr(pipeline.followup, "collect_followups", lambda *a, **k: [unit])
    monkeypatch.setattr(pipeline.followup, "classify_followups",
                        lambda *a, **k: [FollowupVerdict("C9", True, "Toni", "approval",
                                                         "high", "no reply")])

    conn = pipeline_work_conn()
    res = pipeline.run_work_pipeline(conn, token="t", run=lambda *a, **k: "")
    assert res["followups"] == 1
    row = conn.execute("SELECT kind, status, ext_url FROM items "
                       "WHERE kind='followup'").fetchone()
    assert row["status"] == "open" and row["ext_url"] == "https://x/p1"


def pipeline_work_conn():
    from alfredo.work.context import work_conn
    return work_conn()


def test_pipeline_threads_broad_to_collector(work_db, monkeypatch):
    from alfredo.work import pipeline
    captured = {}
    def fake_collect(conn, *, token=None, http=None, now=None, seed_days=7, broad=False):
        captured["broad"] = broad
        return []
    monkeypatch.setattr(pipeline.work_collector, "collect_work", fake_collect)
    monkeypatch.setattr(pipeline.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.followup, "classify_followups", lambda *a, **k: [])
    conn = work_context.work_conn()
    pipeline.run_work_pipeline(conn, token="t", run=lambda *a, **k: "", broad=True)
    assert captured["broad"] is True


def test_pipeline_runs_notifier_pass(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    calls = {}
    def fake_notify(conn, *, token=None, http=None, stale_ids=frozenset()):
        calls["ran"] = True
        return {"posted": 2, "reposted": 0, "done": 1, "dismissed": 0, "annotated": 0}
    monkeypatch.setattr(wp.work_notifier, "notify_work", fake_notify)
    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert calls.get("ran") and res["notify"]["posted"] == 2


def test_pipeline_notify_false_skips(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    def boom(*a, **k):
        raise AssertionError("notifier must not run when notify=False")
    monkeypatch.setattr(wp.work_notifier, "notify_work", boom)
    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]",
                               now=None, notify=False)
    assert res["notify"] == {"posted": 0, "reposted": 0, "done": 0, "dismissed": 0, "annotated": 0}


def test_pipeline_swallows_notifier_error(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    def boom(conn, *, token=None, http=None):
        raise RuntimeError("slack down")
    monkeypatch.setattr(wp.work_notifier, "notify_work", boom)
    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert res["notify"] == {"posted": 0, "reposted": 0, "done": 0,
                             "dismissed": 0, "annotated": 0}  # error → defaults


def test_pipeline_runs_answered_pass(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.work_notifier, "notify_work",
                        lambda *a, **k: {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0})
    monkeypatch.setattr(wp.answered, "collect_answered_candidates", lambda *a, **k: ["U"])
    monkeypatch.setattr(wp.answered, "classify_answered",
                        lambda *a, **k: [wp.answered.AnsweredVerdict(item_id=5, resolved=True, reason="x")])
    monkeypatch.setattr(wp.store, "reconcile_answered", lambda conn, ids: len(ids))

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert res["answered_closed"] == 1   # one resolved id reconciled


def test_pipeline_threads_stale_ids_to_answered_and_notifier(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.work_notifier, "stale_item_ids", lambda conn, now=None: {5})

    captured = {}
    def fake_collect_answered(conn, *, token=None, http=None, no_reply_ok_ids=frozenset()):
        captured["answered"] = no_reply_ok_ids
        return []
    monkeypatch.setattr(wp.answered, "collect_answered_candidates", fake_collect_answered)
    monkeypatch.setattr(wp.answered, "classify_answered", lambda *a, **k: [])
    def fake_notify(conn, *, token=None, http=None, stale_ids=frozenset()):
        captured["notify"] = stale_ids
        return {"posted": 0, "reposted": 1, "done": 0, "dismissed": 0, "annotated": 0}
    monkeypatch.setattr(wp.work_notifier, "notify_work", fake_notify)

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert captured["answered"] == {5} and captured["notify"] == {5}
    assert res["notify"]["reposted"] == 1


def test_pipeline_swallows_answered_error(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.work_notifier, "notify_work",
                        lambda *a, **k: {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0})
    def boom(*a, **k):
        raise RuntimeError("slack down")
    monkeypatch.setattr(wp.answered, "collect_answered_candidates", boom)

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert res["answered_closed"] == 0   # error swallowed, defaults to 0
