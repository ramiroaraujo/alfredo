from alfredo import classifier
from alfredo.sources.base import Candidate
from alfredo.work.context import WORK_PROMPT, WORK_CONTEXT


def _cand():
    return Candidate.from_text(channel_kind="slack", channel_ext_id="D1", channel_name="DM Bob",
                               source_ref="D1:1", sender="Bob", ts="2026-06-20T10:00:00Z",
                               text="can you deploy the release?")


def test_work_prompt_used_and_context_injected():
    captured = {}

    def run(args, **kw):
        captured["prompt"] = args[args.index("-p") + 1]
        return '{"is_error": false, "result": "[]"}'

    classifier.classify([_cand()], today="2026-06-23", run=run,
                        prompt_path=WORK_PROMPT, context={"WORK_CONTEXT": WORK_CONTEXT})
    assert "Willow" in captured["prompt"]              # work context injected
    assert "{{WORK_CONTEXT}}" not in captured["prompt"]  # placeholder resolved
    assert "deploy the release" in captured["prompt"]   # message rendered


def test_personal_classify_unchanged(local_config):
    captured = {}

    def run(args, **kw):
        captured["prompt"] = args[args.index("-p") + 1]
        return '{"is_error": false, "result": "[]"}'

    classifier.classify([_cand()], today="2026-06-23", run=run)  # defaults = personal prompt
    assert "{{FAMILY_MAP}}" not in captured["prompt"]   # personal placeholders still resolved
