import json

import pytest

from alfredo import db, deduper, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    return conn


def _cand(ref, text="t"):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J",
        ts="2026-06-20T10:00:00Z", text=text)


def _v(ref, title, kind="action", urgency="none"):
    status = "pending_review" if kind == "uncertain" else "open"
    return Verdict(source_ref=ref, kind=kind, status=status, title=title,
                   confidence=0.9, urgency=urgency)


def _run_groups(groups):
    """Fake claude -p: returns the given groups wrapped like the classifier does."""
    def run(args, **kw):
        return json.dumps({"is_error": False, "result": json.dumps(groups)})
    return run


def test_cluster_returns_merge_groups():
    groups = deduper._cluster(
        [{"id": "N0", "title": "Anotar kiosco"},
         {"id": "N1", "title": "Anotarse al kiosco"}],
        run=_run_groups([{"members": ["N0", "N1"],
                          "title": "Anotarse al kiosco", "urgency": "high"}]))
    assert groups[0]["members"] == ["N0", "N1"]


def test_cluster_filters_singletons():
    groups = deduper._cluster(
        [{"id": "N0", "title": "A"}, {"id": "N1", "title": "B"}],
        run=_run_groups([{"members": ["N0"], "title": "A"}]))
    assert groups == []


def test_cluster_skips_llm_when_single_entry():
    calls = []
    def run(args, **kw):
        calls.append(1)
        return "{}"
    assert deduper._cluster([{"id": "N0", "title": "A"}], run=run) == []
    assert calls == []


def test_cluster_raises_on_error_envelope():
    def run(args, **kw):
        return '{"is_error": true, "result": "boom"}'
    with pytest.raises(deduper.DeduperError):
        deduper._cluster([{"id": "N0", "title": "A"}, {"id": "N1", "title": "B"}], run=run)


def test_resolve_merges_new_thread_into_one(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M0"), _cand("M1"), _cand("M2"), _cand("M3")]
    verdicts = [_v("M0", "Anotar kiosco"), _v("M1", "Anotarse Leo"),
                _v("M2", "Hay lugar kiosco"), _v("M3", "Kiosco 7mo")]
    run = _run_groups([{"members": ["N0", "N1", "N2", "N3"],
                        "title": "Anotarse al kiosco 7mo", "urgency": "high"}])
    res = deduper.resolve(conn, cands, verdicts, run=run)
    assert len(res.new_items) == 1
    assert res.new_items[0].title == "Anotarse al kiosco 7mo"
    assert res.new_items[0].urgency == "high"
    assert res.new_items[0].source_ref == "M0"   # ref of the representative
    assert res.updates == []


def test_resolve_updates_existing_open_item(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("OLD")], [_v("OLD", "Votar regalo")])
    eid = conn.execute("SELECT id FROM items WHERE source_ref='OLD'").fetchone()[0]
    cands = [_cand("M1")]
    verdicts = [_v("M1", "Falta tu voto regalo", urgency="high")]
    run = _run_groups([{"members": ["N0", f"I{eid}"],
                        "title": "Votar regalo Osos", "urgency": "high"}])
    res = deduper.resolve(conn, cands, verdicts, run=run)
    assert res.new_items == []
    assert len(res.updates) == 1
    assert res.updates[0].item_id == eid
    assert res.updates[0].title == "Votar regalo Osos"
    assert res.updates[0].urgency == "high"


def test_resolve_keeps_highest_urgency_when_llm_omits(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M0"), _cand("M1")]
    verdicts = [_v("M0", "Pagar cuota", urgency="high"),
                _v("M1", "Pagá la cuota", urgency="none")]
    # the LLM merges but does NOT return urgency
    run = _run_groups([{"members": ["N0", "N1"], "title": "Pagar la cuota"}])
    res = deduper.resolve(conn, cands, verdicts, run=run)
    assert len(res.new_items) == 1
    assert res.new_items[0].urgency == "high"


def test_dedupe_existing_keeps_highest_urgency_when_llm_omits(tmp_db):
    conn = _setup(tmp_db)
    for ref, title, urg in [("M1", "Votar", "none"), ("M2", "Un voto", "high"),
                            ("M3", "Faltan votos", "low")]:
        store.apply_verdicts(conn, [_cand(ref)], [_v(ref, title, urgency=urg)])
    ids = [r["id"] for r in conn.execute("SELECT id FROM items ORDER BY id").fetchall()]
    # the LLM merges all 3 but does NOT return urgency
    run = _run_groups([{"members": [f"I{ids[0]}", f"I{ids[1]}", f"I{ids[2]}"],
                        "title": "Votar regalo"}])
    deduper.dedupe_existing(conn, run=run)
    survivor = conn.execute("SELECT urgency FROM items WHERE id=?",
                            (ids[0],)).fetchone()
    assert survivor["urgency"] == "high"


def test_resolve_multi_existing_updates_first_only(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("E1")], [_v("E1", "Votar regalo")])
    store.apply_verdicts(conn, [_cand("E2")], [_v("E2", "Un voto por familia")])
    rows = conn.execute("SELECT id FROM items ORDER BY id").fetchall()
    e1, e2 = rows[0]["id"], rows[1]["id"]
    assert e1 < e2
    cands = [_cand("M1")]
    verdicts = [_v("M1", "Faltan votos")]
    run = _run_groups([{"members": ["N0", f"I{e1}", f"I{e2}"],
                        "title": "Votar regalo Osos", "urgency": "high"}])
    res = deduper.resolve(conn, cands, verdicts, run=run)
    # conservative: only the first existing item is updated; the new one is folded in
    assert len(res.updates) == 1
    assert res.updates[0].item_id == e1
    assert res.new_items == []
    # the second existing item stays untouched (residual dup, cleaned up by `alfredo dedupe`)
    e2_row = conn.execute("SELECT status, title FROM items WHERE id=?", (e2,)).fetchone()
    assert e2_row["status"] == "open"
    assert e2_row["title"] == "Un voto por familia"


def test_resolve_conservative_keeps_distinct(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1"), _cand("M2")]
    verdicts = [_v("M1", "Pagar cuota"), _v("M2", "Mandar vianda")]
    res = deduper.resolve(conn, cands, verdicts, run=_run_groups([]))
    assert len(res.new_items) == 2
    assert res.updates == []


def test_resolve_passthrough_non_action(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1"), _cand("M2")]
    verdicts = [_v("M1", "Acto escolar", kind="notice"),
                _v("M2", "¿Es para Ramiro?", kind="uncertain")]
    calls = []
    def run(args, **kw):
        calls.append(1)
        return "{}"
    res = deduper.resolve(conn, cands, verdicts, run=run)
    assert len(res.new_items) == 2
    assert calls == []   # no actions → the LLM is not called


def test_dedupe_existing_merges_cluster(tmp_db):
    conn = _setup(tmp_db)
    for ref, title in [("M1", "Votar"), ("M2", "Un voto por familia"),
                       ("M3", "Faltan votos")]:
        store.apply_verdicts(conn, [_cand(ref)], [_v(ref, title)])
    ids = [r["id"] for r in conn.execute("SELECT id FROM items ORDER BY id").fetchall()]
    run = _run_groups([{"members": [f"I{ids[0]}", f"I{ids[1]}", f"I{ids[2]}"],
                        "title": "Votar regalo Osos", "urgency": "high"}])
    n = deduper.dedupe_existing(conn, run=run)
    assert n == 2
    survivor = conn.execute("SELECT status, title, urgency FROM items WHERE id=?",
                            (ids[0],)).fetchone()
    assert survivor["status"] == "open"
    assert survivor["title"] == "Votar regalo Osos"
    assert survivor["urgency"] == "high"
    for mid in ids[1:]:
        assert conn.execute("SELECT status FROM items WHERE id=?",
                            (mid,)).fetchone()[0] == "merged"


def test_dedupe_existing_no_op_when_distinct(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1")], [_v("M1", "Pagar cuota")])
    store.apply_verdicts(conn, [_cand("M2")], [_v("M2", "Mandar vianda")])
    assert deduper.dedupe_existing(conn, run=_run_groups([])) == 0


def test_dedupe_existing_collapses_duplicate_events(tmp_db, monkeypatch):
    conn = _setup(tmp_db)
    ch = db.get_channel_by_ext(conn, "x@g.us")
    cid = ch["id"]
    # Two open event items in the same channel: same birthday, different dates
    conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, due_date, source_ref, is_event) "
        "VALUES (?, 'notice', 'open', 'Cumple de Sam', '2026-07-01', 'E1', 1)",
        (cid,),
    )
    conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, due_date, source_ref, is_event) "
        "VALUES (?, 'notice', 'open', 'Cumple de Sam', '2026-07-05', 'E2', 1)",
        (cid,),
    )
    conn.commit()
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM items ORDER BY id").fetchall()]
    id1, id2 = ids[0], ids[1]
    monkeypatch.setattr(deduper, "_cluster",
                        lambda entries, **kw: [{"members": [f"I{id1}", f"I{id2}"],
                                                "title": "Cumple de Sam",
                                                "due_date": "2026-07-05"}])
    n = deduper.dedupe_existing(conn, run=lambda *a, **k: "")
    assert n == 1
    survivor = conn.execute("SELECT status FROM items WHERE id=?", (id1,)).fetchone()
    assert survivor["status"] == "open"
    loser = conn.execute("SELECT status FROM items WHERE id=?", (id2,)).fetchone()
    assert loser["status"] == "merged"


def test_resolve_dedups_event_reschedule(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    cid = db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute(
        "INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event) "
        "VALUES (?, 'notice','open','Cumple de Sam','2026-06-27','OLD',1)",
        (cid,),
    )
    conn.commit()
    eid = conn.execute("SELECT id FROM items WHERE source_ref='OLD'").fetchone()["id"]
    v = Verdict(source_ref="NEW", kind="notice", status="open",
                title="Cumple de Sam", due_date="2026-06-26", is_event=True)
    cand = Candidate.from_text(channel_kind="whatsapp", channel_ext_id="g@g.us",
                               channel_name="X", source_ref="NEW", sender="x",
                               ts="2026-06-25T00:00:00Z", text="Cumple Sam")
    monkeypatch.setattr(deduper, "_cluster",
                        lambda entries, **kw: [{"members": ["N0", f"I{eid}"],
                                                "title": "Cumple de Sam",
                                                "due_date": "2026-06-26"}])
    res = deduper.resolve(conn, [cand], [v], run=lambda *a, **k: "")
    assert any(u.item_id == eid and u.due_date == "2026-06-26" for u in res.updates)
    assert all(getattr(n, "source_ref", None) != "NEW" for n in res.new_items)
