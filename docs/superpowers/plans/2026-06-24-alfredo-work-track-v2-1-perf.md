# Work track v2-1 — Perf Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the work classifier practical on a strong model — add an Opus model knob, run chunks in parallel, and bound the collection windows — so a full `alfredo work run` renders real action items in minutes instead of hours.

**Architecture:** Three backward-compatible changes to the shared engine plus the work seam. (1) `classifier.classify`/`_classify_chunk` gain an optional `model` param threaded to `claude -p --model`; default `None` reproduces today's behavior. (2) `classify` runs its per-chunk calls through a `ThreadPoolExecutor` (cap 8) instead of a sequential loop, preserving input order and the existing retry/skip-bad-chunk/`is_error` semantics. (3) `config` gains `WORK_CLASSIFIER_MODEL` (Opus, env-overridable), `WORK_SEED_DAYS=7`, `WORK_FOLLOWUP_DAYS=14`; the work pipeline passes the Opus model and the 7-day seed window. The personal flow is untouched (it omits `model` → Sonnet, and keeps `SEED_DAYS=30`).

**Tech Stack:** Python 3.14, stdlib only (`concurrent.futures`, `tomllib`), SQLite, `claude -p` headless, pytest. No new dependencies.

## Global Constraints

- **No new dependencies.** stdlib only (`concurrent.futures.ThreadPoolExecutor`).
- **Backward compatible.** Personal callers (`alfredo/pipeline.py`, `tests/test_classifier.py`) must keep passing unchanged: omitting `model` ⇒ `config.CLASSIFIER_MODEL` (`"claude-sonnet-4-6"`); `SEED_DAYS` stays 30 for the personal flow.
- **Preserve classifier robustness.** The per-chunk retry (`_CLASSIFY_ATTEMPTS=3`), skip-bad-chunk (log + `return []`), and real-`is_error` propagation (raise `ClassifierError`, never mask) all stay intact under parallelism.
- **Order-stable output.** `classify` must return verdicts in input-candidate order regardless of chunk completion order.
- **Tests 100% synthetic.** Mocked `claude -p` runner; no real Slack ids/emails/tokens. Run the suite with `.venv/bin/python -m pytest -q` (there is no bare `python` on PATH).
- **Tokens from env only.** Never write `SLACK_BOT_TOKEN` to repo/toml/DB/logs.
- **Default work model id:** `"claude-opus-4-8"`, env-overridable via `ALFREDO_WORK_MODEL`.

---

## File Structure

- `alfredo/config.py` — add `WORK_CLASSIFIER_MODEL`, `WORK_SEED_DAYS`, `WORK_FOLLOWUP_DAYS`. (Modify.)
- `alfredo/classifier.py` — add `model` param (Task 2) + parallelize chunks (Task 3). (Modify.)
- `alfredo/work/pipeline.py` — pass `model=config.WORK_CLASSIFIER_MODEL` and `seed_days=config.WORK_SEED_DAYS`. (Modify.)
- `tests/test_config.py` — config-constant tests. (Create or append.)
- `tests/test_classifier.py` — model-passthrough + order-under-parallelism tests. (Append.)
- `tests/test_work_pipeline.py` — pipeline-wiring test (Opus model + 7-day window). (Append; create if absent.)

---

### Task 1: Config knobs (work model + bounded windows)

**Files:**
- Modify: `alfredo/config.py:68-71` (the `--- Work track ---` block)
- Test: `tests/test_config.py` (create or append)

**Interfaces:**
- Consumes: nothing.
- Produces: module-level `config.WORK_CLASSIFIER_MODEL: str` (default `"claude-opus-4-8"`, overridable via env `ALFREDO_WORK_MODEL`), `config.WORK_SEED_DAYS: int = 7`, `config.WORK_FOLLOWUP_DAYS: int = 14`. Consumed by Tasks 4 (pipeline) and later v2 plans.

- [ ] **Step 1: Write the failing tests**

Create (or append to) `tests/test_config.py`:

```python
def test_work_classifier_model_default():
    from alfredo import config
    assert config.WORK_CLASSIFIER_MODEL == "claude-opus-4-8"


def test_work_window_constants():
    from alfredo import config
    assert config.WORK_SEED_DAYS == 7
    assert config.WORK_FOLLOWUP_DAYS == 14


def test_work_model_env_override(monkeypatch):
    # ALFREDO_WORK_MODEL overrides the default at import time.
    import importlib
    from alfredo import config
    monkeypatch.setenv("ALFREDO_WORK_MODEL", "claude-sonnet-4-6")
    importlib.reload(config)
    try:
        assert config.WORK_CLASSIFIER_MODEL == "claude-sonnet-4-6"
    finally:
        monkeypatch.delenv("ALFREDO_WORK_MODEL", raising=False)
        importlib.reload(config)  # restore defaults for the rest of the suite
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_config.py -q`
Expected: FAIL — `AttributeError: module 'alfredo.config' has no attribute 'WORK_CLASSIFIER_MODEL'`.

- [ ] **Step 3: Add the constants**

In `alfredo/config.py`, in the `# --- Work track ... ---` block (right after `SLACK_TOKEN_ENV = "SLACK_BOT_TOKEN"`), add:

```python
# Work classifier runs on a stronger model than the personal flow (Sonnet);
# env-overridable for a speed dial-down. See docs/.../v2-design.md.
WORK_CLASSIFIER_MODEL = os.environ.get("ALFREDO_WORK_MODEL", "claude-opus-4-8")

# Bounded windows keep the strong model practical (vs personal SEED_DAYS=30).
WORK_SEED_DAYS = 7        # first seed + daily broad re-eval lookback
WORK_FOLLOWUP_DAYS = 14   # awaiting-reply follow-up rescan window (used in v2-2)
```

(`os` is already imported at the top of `config.py`.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_config.py -q`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add alfredo/config.py tests/test_config.py
git commit -m "feat(work): config knobs — WORK_CLASSIFIER_MODEL (opus) + bounded windows"
```

---

### Task 2: Classifier model parameter

**Files:**
- Modify: `alfredo/classifier.py:76-93` (`classify`), `alfredo/classifier.py:96-110` (`_classify_chunk` signature + `args`)
- Test: `tests/test_classifier.py` (append)

**Interfaces:**
- Consumes: `config.CLASSIFIER_MODEL` (existing default).
- Produces: `classifier.classify(..., model: str | None = None)` and `classifier._classify_chunk(..., model: str | None = None)`. When `model` is falsy, `claude -p` is invoked with `--model config.CLASSIFIER_MODEL` (unchanged). When set, `--model <model>`. Consumed by Task 4.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_classifier.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_classifier.py::test_classify_passes_explicit_model -v`
Expected: FAIL — `TypeError: classify() got an unexpected keyword argument 'model'`.

- [ ] **Step 3: Add the `model` param and thread it through**

In `alfredo/classifier.py`, add `model: str | None = None` to the `classify` signature and forward it; add the same param to `_classify_chunk` and use it in `args`.

`classify` signature + body (the chunk loop forwards `model`):

```python
def classify(
    cands: list[Candidate],
    *,
    today: str,
    dismissed_hints=(),
    run: Runner = run_cmd,
    prompt_path: Path = _PROMPT,
    context: dict | None = None,
    model: str | None = None,
) -> list[Verdict]:
    """Clasifica en chunks de CHUNK_SIZE para no mandar un prompt gigante a claude -p
    (un seed de 30 días puede traer cientos de mensajes → timeout en una sola llamada)."""
    verdicts: list[Verdict] = []
    for i in range(0, len(cands), CHUNK_SIZE):
        verdicts += _classify_chunk(
            cands[i:i + CHUNK_SIZE], today=today,
            dismissed_hints=dismissed_hints, run=run,
            prompt_path=prompt_path, context=context, model=model)
    return verdicts
```

`_classify_chunk` signature gains `model`, and the `args` line uses it:

```python
def _classify_chunk(
    cands: list[Candidate],
    *,
    today: str,
    dismissed_hints,
    run: Runner,
    prompt_path: Path = _PROMPT,
    context: dict | None = None,
    model: str | None = None,
) -> list[Verdict]:
    if not cands:
        return []
    prompt = build_prompt(cands, today=today, dismissed_hints=list(dismissed_hints),
                          prompt_path=prompt_path, context=context)
    args = [config.CLAUDE_BIN, "-p", prompt,
            "--output-format", "json", "--model", model or config.CLASSIFIER_MODEL]
```

(Leave the retry/parse/verdict-building body below `args` unchanged.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -q`
Expected: PASS (existing `test_classify_maps_verdicts_and_status` still asserts `"--model" in args`; new tests green).

- [ ] **Step 5: Commit**

```bash
git add alfredo/classifier.py tests/test_classifier.py
git commit -m "feat(classifier): optional model param threaded to claude -p --model"
```

---

### Task 3: Parallelize chunks (order-stable, robustness-preserving)

**Files:**
- Modify: `alfredo/classifier.py` (imports + `classify` body; add `_CLASSIFY_CONCURRENCY`)
- Test: `tests/test_classifier.py` (append)

**Interfaces:**
- Consumes: `_classify_chunk` (Task 2).
- Produces: `classify` runs chunks concurrently via `ThreadPoolExecutor(max_workers=min(_CLASSIFY_CONCURRENCY, n_chunks))`, returns verdicts in input-candidate order. New module constant `_CLASSIFY_CONCURRENCY = 8`. Public signature unchanged from Task 2.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_classifier.py`:

```python
def test_classify_preserves_order_across_parallel_chunks():
    # 120 cands / CHUNK_SIZE=50 → 3 chunks run concurrently; output must stay
    # in input order. The runner echoes back exactly the refs in its own prompt.
    import json
    import re

    def run(args, **kw):
        refs = re.findall(r"\[(M\d+)\]", args[2])   # args[2] is the built prompt
        rows = [{"ref": r, "kind": "accion", "title": "T"} for r in refs]
        return json.dumps({"is_error": False, "result": json.dumps(rows)})

    cands = [_cand(f"M{i}", "x") for i in range(120)]
    v = classifier.classify(cands, today="2026-06-21", run=run)
    assert [x.source_ref for x in v] == [f"M{i}" for i in range(120)]
```

- [ ] **Step 2: Run test to verify it fails or passes by accident**

Run: `.venv/bin/python -m pytest tests/test_classifier.py::test_classify_preserves_order_across_parallel_chunks -v`
Expected: PASS against the current sequential loop (the test is the safety net for the refactor — it must stay green after Step 3, proving parallelism didn't reorder output). Note the result; proceed.

- [ ] **Step 3: Parallelize the chunk loop**

In `alfredo/classifier.py`, add the import near the top (after `import sys`):

```python
from concurrent.futures import ThreadPoolExecutor
```

Add the concurrency cap beside the other tuning constants (near `CHUNK_SIZE`):

```python
_CLASSIFY_CONCURRENCY = 8  # llamadas claude -p en paralelo (I/O-bound: subprocess)
```

Replace the `classify` body's sequential loop with an ordered parallel map:

```python
def classify(
    cands: list[Candidate],
    *,
    today: str,
    dismissed_hints=(),
    run: Runner = run_cmd,
    prompt_path: Path = _PROMPT,
    context: dict | None = None,
    model: str | None = None,
) -> list[Verdict]:
    """Clasifica en chunks de CHUNK_SIZE en paralelo (cada chunk = una llamada a
    claude -p, I/O-bound). Devuelve los verdicts en el orden de entrada. Cada
    _classify_chunk ya es independiente y auto-curativa (retry + skip-bad-chunk);
    un is_error real (p.ej. crédito) propaga y aborta la corrida."""
    chunks = [cands[i:i + CHUNK_SIZE] for i in range(0, len(cands), CHUNK_SIZE)]
    if not chunks:
        return []

    def work(chunk: list[Candidate]) -> list[Verdict]:
        return _classify_chunk(
            chunk, today=today, dismissed_hints=dismissed_hints, run=run,
            prompt_path=prompt_path, context=context, model=model)

    if len(chunks) == 1:
        return work(chunks[0])

    verdicts: list[Verdict] = []
    with ThreadPoolExecutor(max_workers=min(_CLASSIFY_CONCURRENCY, len(chunks))) as ex:
        for chunk_verdicts in ex.map(work, chunks):  # map preserves input order
            verdicts += chunk_verdicts                # & re-raises worker exceptions
    return verdicts
```

Rationale notes for the implementer:
- `ThreadPoolExecutor.map` yields results in submission order → output stays input-ordered.
- A `ClassifierError` raised in a worker (real `is_error`) is re-raised when `ex.map`'s iterator reaches it → the run still aborts, matching today's behavior. The single-chunk fast path keeps `test_classify_raises_on_error_envelope` (1 candidate) going through the direct `work(...)` call.
- Threads are correct here: each `_classify_chunk` blocks on a `subprocess` (the injected `run`), so the GIL is released during I/O.

- [ ] **Step 4: Run the full classifier suite**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -q`
Expected: PASS — all prior tests (chunking count, retry, skip-bad-chunk, empty-result, error-envelope, urgency, model-passthrough) plus the new order test stay green.

- [ ] **Step 5: Commit**

```bash
git add alfredo/classifier.py tests/test_classifier.py
git commit -m "perf(classifier): run chunks in parallel (cap 8), order-stable output"
```

---

### Task 4: Wire the work pipeline to Opus + the 7-day seed window

**Files:**
- Modify: `alfredo/work/pipeline.py:19-22` (the `collect_work` + `classify` calls)
- Test: `tests/test_work_pipeline.py` (append; create if absent)

**Interfaces:**
- Consumes: `config.WORK_CLASSIFIER_MODEL`, `config.WORK_SEED_DAYS` (Task 1); `classifier.classify(..., model=...)` (Tasks 2–3); `collect_work(..., seed_days=...)` (existing param, `alfredo/work/collector.py:14-15`).
- Produces: `run_work_pipeline` now collects over a 7-day seed window and classifies on the work model. Signature unchanged.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_work_pipeline.py` (create the file with this content if it doesn't exist):

```python
from alfredo.work import context as work_context
from alfredo.work import pipeline


def test_pipeline_uses_opus_model_and_seed_window(work_db, monkeypatch):
    # The work pipeline must collect over WORK_SEED_DAYS (7) and classify on
    # WORK_CLASSIFIER_MODEL (opus) — verified by intercepting the collaborators.
    from alfredo import config

    captured = {}

    def fake_collect(conn, *, token=None, http=None, now=None,
                     seed_days=config.SEED_DAYS):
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_work_pipeline.py::test_pipeline_uses_opus_model_and_seed_window -v`
Expected: FAIL — `assert captured["seed_days"] == ... == 7` fails because the pipeline currently calls `collect_work` without `seed_days` (defaults to `SEED_DAYS=30`), and `classify` without `model` (`None`).

- [ ] **Step 3: Pass the model and seed window in the pipeline**

In `alfredo/work/pipeline.py`, update the two calls inside `run_work_pipeline`:

```python
    cands = work_collector.collect_work(conn, token=token, http=http, now=now,
                                        seed_days=config.WORK_SEED_DAYS)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(cands, today=today, dismissed_hints=hints, run=run,
                                   prompt_path=WORK_PROMPT, context={"WORK_CONTEXT": WORK_CONTEXT},
                                   model=config.WORK_CLASSIFIER_MODEL)
```

Add `config` to the existing top-of-file import so `config.WORK_SEED_DAYS` / `config.WORK_CLASSIFIER_MODEL` resolve:

```python
from alfredo import classifier, config, deduper, store
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_work_pipeline.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/pipeline.py tests/test_work_pipeline.py
git commit -m "feat(work): pipeline classifies on opus over a 7-day seed window"
```

---

### Task 5: Full-suite regression + live render (deliverable)

**Files:** none changed — this task verifies the deliverable.

**Interfaces:** none.

- [ ] **Step 1: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS — all tests green (the v2-1 additions plus the pre-existing ~135), confirming the personal flow is unaffected (default Sonnet model, `SEED_DAYS=30`).

- [ ] **Step 2: Live render (user-gated — real Slack + real `claude -p`)**

This step hits the network and spends tokens; run it only with the user present and `SLACK_BOT_TOKEN` exported. The work DB at `~/.alfredo/alfredo-work.db` was wiped, so this is a fresh 7-day seed.

Run:

```bash
.venv/bin/python -m alfredo work run
```

Expected: completes in **minutes** (≈ one chunk's wall-clock per ~8-chunk wave on Opus), not hours. Console reports candidate/item counts; no crash on transient `claude -p` blips (per-chunk retry + skip-bad-chunk already landed).

- [ ] **Step 3: Show the action items**

Run:

```bash
.venv/bin/python -m alfredo work items
```

Expected: the real work action items render on the strong model — this is the deliverable that closes the verification loop opened by the first live run. Eyeball that the items look like genuine asks directed at Ramiro (the earlier Sonnet run produced e.g. "repro FB redirect bug", "investigate PS mis-routing", with conservative `dudoso` on ambiguous one-word pings).

- [ ] **Step 4: No commit** (verification only). Report the render and wall-clock time to the user.

---

## Self-Review

**Spec coverage** (against `docs/superpowers/specs/2026-06-23-alfredo-work-track-v2-design.md` §3.1):
- Model knob (`classify(model=...)` → `--model`; `WORK_CLASSIFIER_MODEL` default Opus, env `ALFREDO_WORK_MODEL`; backward-compatible default) → Tasks 1, 2, 4. ✓
- Parallel chunks (`ThreadPoolExecutor`, cap 8, input order, self-healing chunks) → Task 3. ✓
- Bounded windows (`WORK_SEED_DAYS=7` used by work collector; `WORK_FOLLOWUP_DAYS=14` defined for v2-2) → Tasks 1, 4. ✓
- Deliverable: complete real render on the strong model in minutes → Task 5. ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases"; every code step shows full code; every command has an expected result.

**Type consistency:** `model: str | None = None` is identical across `classify` (Task 2/3) and `_classify_chunk` (Task 2); the pipeline (Task 4) passes `model=config.WORK_CLASSIFIER_MODEL` and `seed_days=config.WORK_SEED_DAYS`, both defined in Task 1. `collect_work`'s `seed_days` param already exists at `alfredo/work/collector.py:15`. `_CLASSIFY_CONCURRENCY` is defined once (Task 3) and used once. The order test's runner reads `args[2]` (the prompt), matching `_classify_chunk`'s `args = [CLAUDE_BIN, "-p", prompt, ...]`.
