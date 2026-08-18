from tests.conftest import load_fixture
from alfredo import classifier
from alfredo.sources.base import Candidate


def _cand(ref, text):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J",
        ts="2026-06-20T00:00:00Z", text=text)


def test_build_prompt_injects_context():
    prompt = classifier.build_prompt(
        [_cand("M1", "hola")], today="2026-06-21", dismissed_hints=["spam rifa"])
    assert "2026-06-21" in prompt
    assert "M1" in prompt and "hola" in prompt
    assert "spam rifa" in prompt
    assert "{{MESSAGES}}" not in prompt  # placeholders resolved


def test_build_prompt_includes_message_date():
    prompt = classifier.build_prompt([_cand("M1", "hola")], today="2026-06-21", dismissed_hints=[])
    assert "fecha: 2026-06-20" in prompt   # the message date (not today's date)


def test_build_prompt_injects_people_map(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "people_map", lambda: "Contacto Uno = mamá de Chica Uno")
    prompt = classifier.build_prompt([_cand("M1", "hola")], today="2026-06-21", dismissed_hints=[])
    assert "Contacto Uno = mamá de Chica Uno" in prompt
    assert "{{PEOPLE_MAP}}" not in prompt   # placeholder resolved


def test_parse_result_strips_markdown_fences():
    fenced = "```json\n[{\"ref\":\"M1\",\"kind\":\"noise\",\"confidence\":0.9}]\n```"
    rows = classifier.parse_result(fenced)
    assert rows[0]["ref"] == "M1"


def test_classify_maps_verdicts_and_status():
    def run(args, **kw):
        assert "--model" in args
        return load_fixture("classifier_result.json")

    verdicts = classifier.classify(
        [_cand("MSG_A", "cuota"), _cand("MSG_B", "ja"), _cand("MSG_C", "?")],
        today="2026-06-21", run=run)
    by_ref = {v.source_ref: v for v in verdicts}
    # noise is discarded → does not appear.
    assert set(by_ref) == {"MSG_A", "MSG_C"}
    assert by_ref["MSG_A"].kind == "action"
    assert by_ref["MSG_A"].status == "open"
    assert by_ref["MSG_A"].due_date == "2026-06-25"
    assert by_ref["MSG_C"].status == "pending_review"
    assert by_ref["MSG_C"].agent_question


def test_classify_skips_row_without_ref_keeps_others():
    # A well-formed envelope whose array has a row missing "ref" must not nuke the whole chunk.
    import json
    def run(args, **kw):
        rows = [{"kind": "action", "title": "no ref here"},          # malformed → skipped
                {"ref": "M2", "kind": "action", "title": "keep me"}]
        return json.dumps({"is_error": False, "result": json.dumps(rows)})
    v = classifier.classify([_cand("M1", "x"), _cand("M2", "y")], today="2026-06-21", run=run)
    assert [x.source_ref for x in v] == ["M2"]    # malformed row dropped, valid one survives


def test_classify_raises_on_error_envelope():
    def run(args, **kw):
        return '{"is_error": true, "result": "Credit balance is too low"}'
    import pytest
    with pytest.raises(classifier.ClassifierError):
        classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)


def test_classify_chunks_large_input():
    # 120 candidates with CHUNK_SIZE=50 → 3 calls to claude -p.
    cands = [_cand(f"M{i}", "x") for i in range(120)]
    calls = []

    def run(args, **kw):
        calls.append(1)
        return '{"is_error": false, "result": "[]"}'

    classifier.classify(cands, today="2026-06-21", run=run)
    assert len(calls) == 3


def _envelope(rows):
    import json
    return json.dumps({"is_error": False, "result": json.dumps(rows)})


def test_classify_extracts_urgency():
    def run(args, **kw):
        return _envelope([{"ref": "M1", "kind": "action", "title": "T",
                           "urgency": "high", "confidence": 0.9}])
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v[0].urgency == "high"


def test_classify_urgency_defaults_none():
    def run(args, **kw):
        return _envelope([{"ref": "M1", "kind": "action", "title": "T",
                           "confidence": 0.9}])
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v[0].urgency == "none"


def test_classify_retries_transient_claude_failure():
    # claude -p can fail transiently (exit 1, blip); _classify_chunk retries.
    from alfredo.shell import ShellError
    calls = {"n": 0}
    def run(args, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ShellError(["claude"], 1, "")        # first attempt: transient failure
        return _envelope([{"ref": "M1", "kind": "action", "title": "Pagar"}])
    v = classifier.classify([_cand("M1", "pagar la cuota")], today="2026-06-23", run=run)
    assert calls["n"] == 2                              # retried and succeeded
    assert [x.source_ref for x in v] == ["M1"]


def test_classify_skips_chunk_after_exhausting_retries():
    # After exhausting retries, the chunk is skipped (does not abort the run).
    from alfredo.shell import ShellError
    calls = {"n": 0}
    def run(args, **kw):
        calls["n"] += 1
        raise ShellError(["claude"], 1, "")
    v = classifier.classify([_cand("M1", "hola")], today="2026-06-23", run=run)
    assert v == []                                     # chunk skipped, no crash
    assert calls["n"] == 3                              # exhausted all 3 attempts


def test_classify_skips_chunk_on_empty_result():
    # claude -p can return an ok envelope with empty/non-JSON result → skip, do not crash.
    calls = {"n": 0}
    def run(args, **kw):
        calls["n"] += 1
        return '{"is_error": false, "result": ""}'
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v == []                                     # skipped after retries, no crash
    assert calls["n"] == 3                              # retried the empty parse


def _model_capturing_run(seen):
    def run(args, **kw):
        seen["model"] = args[args.index("--model") + 1]
        return '{"is_error": false, "result": "[]"}'
    return run


def test_classify_default_model_is_sonnet():
    from alfredo import config
    seen = {}
    classifier.classify([_cand("M1", "x")], today="2026-06-21",
                        run=_model_capturing_run(seen))
    assert seen["model"] == config.CLASSIFIER_MODEL  # "claude-sonnet-4-6"


def test_classify_passes_explicit_model():
    seen = {}
    classifier.classify([_cand("M1", "x")], today="2026-06-21",
                        run=_model_capturing_run(seen), model="claude-opus-4-8")
    assert seen["model"] == "claude-opus-4-8"


def test_classify_preserves_order_across_parallel_chunks():
    # 120 cands / CHUNK_SIZE=50 → 3 chunks run concurrently; output must stay
    # in input order. The runner echoes back exactly the refs in its own prompt.
    import json
    import re

    def run(args, **kw):
        refs = re.findall(r"\[(M\d+)\]", kw["input_text"])   # prompt arrives via stdin
        rows = [{"ref": r, "kind": "action", "title": "T"} for r in refs]
        return json.dumps({"is_error": False, "result": json.dumps(rows)})

    cands = [_cand(f"M{i}", "x") for i in range(120)]
    v = classifier.classify(cands, today="2026-06-21", run=run)
    assert [x.source_ref for x in v] == [f"M{i}" for i in range(120)]


def test_run_chunks_applies_custom_mapper_in_order():
    # run_chunks reuses the chunk/parallel/retry core but maps rows with a caller-supplied fn.
    import json, re
    def run(args, **kw):
        refs = re.findall(r"\[(M\d+)\]", kw["input_text"])
        rows = [{"ref": r, "awaiting": True} for r in refs]
        return json.dumps({"is_error": False, "result": json.dumps(rows)})
    def map_rows(rows):
        return [(r["ref"], r["awaiting"]) for r in rows]
    cands = [_cand(f"M{i}", "x") for i in range(120)]   # 3 chunks
    out = classifier.run_chunks(cands, today="2026-06-21", run=run,
                                prompt_path=classifier._PROMPT, map_rows=map_rows)
    assert out == [(f"M{i}", True) for i in range(120)]   # order preserved across chunks


def test_run_chunks_still_raises_on_error_envelope():
    def run(args, **kw):
        return '{"is_error": true, "result": "Credit balance is too low"}'
    import pytest
    with pytest.raises(classifier.ClassifierError):
        classifier.run_chunks([_cand("M1", "x")], today="2026-06-21", run=run,
                              prompt_path=classifier._PROMPT, map_rows=lambda rows: rows)


def test_rows_to_verdicts_maps_is_event():
    from alfredo.classifier import _rows_to_verdicts
    rows = [
        {"ref": "A", "kind": "notice", "title": "Examen", "due_date": "2026-06-25", "is_event": True},
        {"ref": "B", "kind": "action", "title": "Pagar", "is_event": False},
    ]
    vs = {v.source_ref: v for v in _rows_to_verdicts(rows)}
    assert vs["A"].is_event is True
    assert vs["B"].is_event is False
