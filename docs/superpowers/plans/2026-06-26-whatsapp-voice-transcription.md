# WhatsApp Voice-Note Transcription Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Transcribe WhatsApp voice notes locally so they flow through the existing classifier → Reminders/Calendar pipeline like any text message, plus a one-shot backfill of recent history.

**Architecture:** A new `transcribe` module wraps `mlx-whisper` (in-process, local, no API key). The WhatsApp collector stops dropping audio so voice notes become candidates with `media_type="audio"`. `media.enrich` branches: images/documents keep the vision path; audio downloads the `.ogg` via wacli and transcribes it. A `backfill-audio` command re-processes recent audio without advancing watermarks.

**Tech Stack:** Python 3.12, `mlx-whisper` (Apple-Silicon Whisper), wacli (WhatsApp CLI), pytest. Mac-only.

## Global Constraints

- **Local, no API key.** Audio never leaves the machine. `mlx-whisper` runs in-process; no cloud STT. (Mirrors the `claude -p` no-key pattern.)
- **wacli `MediaType` for voice notes is the exact string `"audio"`** (verified against live data: 15 real voice notes; values seen are `""`, `audio`, `document`, `image`, `sticker`, `video`).
- **Language forced to `es`** (config-overridable). Personal track is Spanish.
- **Degrade, don't crash.** Any download/transcription failure skips that audio and returns `None`; the pipeline never aborts. Mirror the existing vision-`NADA` discard.
- **Test injection, no real model in tests.** Follow the existing `run: Runner` injection style; the transcription backend is injected the same way.
- Python ≥ 3.12. Existing test command: `pytest` (configured via `[tool.pytest.ini_options]`, `addopts = "-q"`).

---

### Task 1: Config settings + mlx-whisper dependency

**Files:**
- Modify: `alfredo/config.py` (after the `VISION_MODEL` block, ~line 21)
- Modify: `pyproject.toml` (add a `dependencies` array)
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `config.WHISPER_MODEL: str`, `config.TRANSCRIBE_LANG: str` (module-level constants, env-overridable).

- [ ] **Step 1: Write the failing test**

Add to `tests/test_config.py`:

```python
def test_whisper_defaults():
    from alfredo import config
    assert config.WHISPER_MODEL == "mlx-community/whisper-large-v3-turbo"
    assert config.TRANSCRIBE_LANG == "es"


def test_whisper_env_override(monkeypatch):
    import importlib
    from alfredo import config
    monkeypatch.setenv("ALFREDO_WHISPER_MODEL", "mlx-community/whisper-tiny")
    monkeypatch.setenv("ALFREDO_TRANSCRIBE_LANG", "en")
    importlib.reload(config)
    try:
        assert config.WHISPER_MODEL == "mlx-community/whisper-tiny"
        assert config.TRANSCRIBE_LANG == "en"
    finally:
        monkeypatch.delenv("ALFREDO_WHISPER_MODEL", raising=False)
        monkeypatch.delenv("ALFREDO_TRANSCRIBE_LANG", raising=False)
        importlib.reload(config)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_config.py::test_whisper_defaults -v`
Expected: FAIL with `AttributeError: module 'alfredo.config' has no attribute 'WHISPER_MODEL'`

- [ ] **Step 3: Add the config constants**

In `alfredo/config.py`, immediately after the `VISION_MODEL = "claude-sonnet-4-6"` line:

```python
# Speech-to-text (WhatsApp voice notes) — local mlx-whisper, no API key.
WHISPER_MODEL = os.environ.get("ALFREDO_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
TRANSCRIBE_LANG = os.environ.get("ALFREDO_TRANSCRIBE_LANG", "es")
```

- [ ] **Step 4: Add the dependency**

In `pyproject.toml`, inside the `[project]` table, after the `requires-python` line, add:

```toml
dependencies = ["mlx-whisper"]
```

- [ ] **Step 5: Sync the environment**

Run: `uv sync`
Expected: resolves and installs `mlx-whisper` (and its transitive deps: `mlx`, `numba`, etc.). First sync downloads packages; no model is downloaded yet.

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_config.py -v`
Expected: PASS (all config tests, including the two new ones).

- [ ] **Step 7: Commit**

```bash
git add alfredo/config.py pyproject.toml uv.lock tests/test_config.py
git commit -m "feat(config): add mlx-whisper settings + dependency"
```

---

### Task 2: `transcribe` module

**Files:**
- Create: `alfredo/sources/transcribe.py`
- Test: `tests/test_transcribe.py`

**Interfaces:**
- Consumes: `config.WHISPER_MODEL`, `config.TRANSCRIBE_LANG` (Task 1).
- Produces:
  - `Backend = Callable[[str], str]` — takes an audio file path, returns the raw transcript text (possibly empty).
  - `transcribe(path: str, *, backend: Backend = _mlx_backend) -> str | None` — returns the stripped transcript, or `None` if the backend raises or the result is shorter than `_MIN_CHARS`.

Note: `mlx_whisper.transcribe` loads the model via an internal `lru_cache`, so sequential calls in one process reuse the loaded model automatically — no manual caching needed here.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_transcribe.py`:

```python
from alfredo.sources import transcribe


def test_transcribe_returns_stripped_text():
    out = transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "  hola, traé la mochila  ")
    assert out == "hola, traé la mochila"


def test_transcribe_passes_the_path_to_the_backend():
    seen = []
    transcribe.transcribe("/store/voice.ogg", backend=lambda p: seen.append(p) or "ok ya")
    assert seen == ["/store/voice.ogg"]


def test_transcribe_none_when_too_short():
    # Whisper hallucinates tiny strings on silence/music → discard.
    assert transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "ya") is None


def test_transcribe_none_when_empty():
    assert transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "   ") is None


def test_transcribe_none_when_backend_raises():
    def boom(_p):
        raise RuntimeError("model load failed")
    assert transcribe.transcribe("/tmp/x.ogg", backend=boom) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_transcribe.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.sources.transcribe'`

- [ ] **Step 3: Write the module**

Create `alfredo/sources/transcribe.py`:

```python
"""Local speech-to-text for WhatsApp voice notes via mlx-whisper.

In-process, no API key, no cloud — audio never leaves the machine. The model is
pulled from the HuggingFace cache on first use and reused (mlx_whisper caches the
loaded model with an internal lru_cache, so sequential calls don't reload it).
"""
from __future__ import annotations

from collections.abc import Callable

from alfredo import config

Backend = Callable[[str], str]   # audio path -> raw transcript text (may be empty)

_MIN_CHARS = 4   # below this, treat as a silence/music hallucination → discard


def _mlx_backend(path: str) -> str:
    import mlx_whisper   # lazy: heavy, Apple-Silicon-only; only imported when audio appears
    res = mlx_whisper.transcribe(
        path, path_or_hf_repo=config.WHISPER_MODEL, language=config.TRANSCRIBE_LANG)
    return (res.get("text") or "").strip()


def transcribe(path: str, *, backend: Backend = _mlx_backend) -> str | None:
    """Transcribes the audio at `path`. Returns the text, or None if the backend
    fails or the result is too short to be real content."""
    try:
        text = backend(path).strip()
    except Exception:
        return None   # model load / decode failure → skip, don't abort the run
    return text if len(text) >= _MIN_CHARS else None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_transcribe.py -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/transcribe.py tests/test_transcribe.py
git commit -m "feat(transcribe): local mlx-whisper transcription module"
```

---

### Task 3: Let WhatsApp voice notes become candidates

**Files:**
- Modify: `alfredo/sources/whatsapp.py` (the `_ENRICHABLE_MEDIA` constant ~line 17, and `_candidate_from_msg` ~line 52)
- Test: `tests/test_whatsapp_source.py`

**Interfaces:**
- Produces: WhatsApp messages with `MediaType == "audio"` now yield a `Candidate` with `media_type="audio"` and (typically) empty `text`. `video`/`sticker` are still dropped.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_whatsapp_source.py`:

```python
def test_candidate_from_audio_message():
    msg = {
        "MsgID": "AUD1", "MediaType": "audio", "Timestamp": "2026-06-25T10:00:00Z",
        "SenderName": "Vecina", "MediaCaption": "[audio]", "Filename": "",
    }
    c = whatsapp._candidate_from_msg(msg, "g@g.us", "Grupo", is_dm=False)
    assert c is not None
    assert c.media_type == "audio"
    assert c.source_ref == "AUD1"
    assert c.text == ""          # no caption/filename → transcript fills it later


def test_candidate_from_video_still_dropped():
    msg = {"MsgID": "VID1", "MediaType": "video", "Timestamp": "2026-06-25T10:00:00Z",
           "SenderName": "X"}
    assert whatsapp._candidate_from_msg(msg, "g@g.us", "Grupo", is_dm=False) is None


def test_candidate_from_sticker_still_dropped():
    msg = {"MsgID": "ST1", "MediaType": "sticker", "Timestamp": "2026-06-25T10:00:00Z",
           "SenderName": "X"}
    assert whatsapp._candidate_from_msg(msg, "g@g.us", "Grupo", is_dm=False) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_whatsapp_source.py::test_candidate_from_audio_message -v`
Expected: FAIL — `_candidate_from_msg` returns `None` for audio (asserts `c is not None`).

- [ ] **Step 3: Add the audio media set**

In `alfredo/sources/whatsapp.py`, replace the existing `_ENRICHABLE_MEDIA` definition and its comment:

```python
# Attachments worth reading with vision. audio (transcription), video and sticker
# are left out (no vision value / other problem).
_ENRICHABLE_MEDIA = {"document", "image"}
```

with:

```python
# Attachments enriched with vision (read as text).
_ENRICHABLE_MEDIA = {"document", "image"}
# Voice notes — enriched via transcription instead of vision (wacli MediaType "audio").
_AUDIO_MEDIA = {"audio"}
# video and sticker are still dropped (no enrichment path).
```

- [ ] **Step 4: Accept audio in `_candidate_from_msg`**

In `_candidate_from_msg`, change the media-type guard:

```python
    media_type = m.get("MediaType")
    if media_type:
        if media_type not in _ENRICHABLE_MEDIA:
            return None   # audio/video/sticker: no vision value
        # Attachment to enrich: initial text '[adjunto: name] caption' (may end up
        # empty); the enrichment step completes it with vision.
        text = _media_text(m)
```

to:

```python
    media_type = m.get("MediaType")
    if media_type:
        if media_type not in _ENRICHABLE_MEDIA and media_type not in _AUDIO_MEDIA:
            return None   # video/sticker: no enrichment path
        # Attachment to enrich: vision (image/document) or transcription (audio).
        # Initial text is '[adjunto: name] caption' (often empty for voice notes);
        # the enrichment step completes it.
        text = _media_text(m)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_whatsapp_source.py -v`
Expected: PASS (all existing tests plus the 3 new ones).

- [ ] **Step 6: Commit**

```bash
git add alfredo/sources/whatsapp.py tests/test_whatsapp_source.py
git commit -m "feat(whatsapp): emit candidates for voice notes (MediaType audio)"
```

---

### Task 4: Branch `media.enrich` — transcribe audio, vision for the rest

**Files:**
- Modify: `alfredo/sources/media.py` (imports, add `transcribe_audio`, rewrite `enrich`)
- Test: `tests/test_media_source.py`

**Interfaces:**
- Consumes: `transcribe.transcribe` (Task 2), `whatsapp` audio candidates (Task 3).
- Produces:
  - `transcribe_audio(chat: str, msg_id: str, *, run: Runner = run_cmd, transcribe_fn=transcribe.transcribe) -> str | None` — downloads the `.ogg` via wacli and transcribes it.
  - `enrich(cands, *, run: Runner = run_cmd, model: str | None = None, transcribe_fn=transcribe.transcribe) -> list[Candidate]` — now routes `media_type=="audio"` to transcription (sequential, in-process) and `image`/`document` to vision (parallel, unchanged). Order preserved; candidates with no useful content discarded.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_media_source.py`:

```python
# ---------- transcribe_audio ----------

def test_transcribe_audio_downloads_then_transcribes():
    calls = []

    def run(args, **kw):
        calls.append(args)
        if "media" in args and "download" in args:
            return json.dumps({"success": True, "data": {"path": "/store/voice.ogg"}})
        raise AssertionError("transcribe_audio must not call claude")

    seen = []
    out = media.transcribe_audio("g@g.us", "AUD1", run=run,
                                 transcribe_fn=lambda p: seen.append(p) or "traé la mochila")
    assert out == "traé la mochila"
    assert seen == ["/store/voice.ogg"]          # the downloaded path was transcribed
    dl_args = calls[0]
    assert "--chat" in dl_args and "g@g.us" in dl_args
    assert "--id" in dl_args and "AUD1" in dl_args


def test_transcribe_audio_none_when_download_fails():
    def run(args, **kw):
        return json.dumps({"success": False, "data": None})
    assert media.transcribe_audio("g@g.us", "AUD1", run=run,
                                  transcribe_fn=lambda p: "x") is None


def test_transcribe_audio_none_when_download_raises():
    from alfredo.shell import ShellError

    def run(args, **kw):
        raise ShellError(args, 1, '{"error":"download failed with status code 410"}')
    assert media.transcribe_audio("g@g.us", "AUD1", run=run,
                                  transcribe_fn=lambda p: "x") is None


# ---------- enrich routing ----------

def test_enrich_transcribes_audio_candidate():
    aud = _media_cand(ref="AUD1", media_type="audio", text="")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/v.ogg"}})
        raise AssertionError("audio must not go through vision/claude")

    out = media.enrich([aud], run=run, transcribe_fn=lambda p: "buscar a las 15hs")
    assert len(out) == 1
    assert out[0].text == "buscar a las 15hs"
    assert out[0].excerpt == out[0].text[:280]


def test_enrich_drops_audio_with_no_transcript():
    aud = _media_cand(ref="AUD1", media_type="audio", text="")

    def run(args, **kw):
        return json.dumps({"success": True, "data": {"path": "/v.ogg"}})

    assert media.enrich([aud], run=run, transcribe_fn=lambda p: None) == []


def test_enrich_routes_audio_and_image_independently():
    aud = _media_cand(ref="AUD1", media_type="audio", text="")
    img = _media_cand(ref="IMG1", media_type="image", text="")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/f"}})
        # claude vision call (image only)
        return json.dumps({"is_error": False, "result": "flyer del evento 30/6"})

    out = media.enrich([aud, img], run=run, transcribe_fn=lambda p: "nota de voz")
    assert [c.source_ref for c in out] == ["AUD1", "IMG1"]   # order preserved
    assert out[0].text == "nota de voz"
    assert "30/6" in out[1].text
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_media_source.py::test_transcribe_audio_downloads_then_transcribes -v`
Expected: FAIL with `AttributeError: module 'alfredo.sources.media' has no attribute 'transcribe_audio'`

- [ ] **Step 3: Add the import and `transcribe_audio`**

In `alfredo/sources/media.py`, add to the imports (after `from alfredo.sources.base import Candidate, Runner`):

```python
from alfredo.sources import transcribe
```

Then add this function (place it after `describe_media`, before `enrich`):

```python
def transcribe_audio(chat: str, msg_id: str, *, run: Runner = run_cmd,
                     transcribe_fn=transcribe.transcribe) -> str | None:
    """Downloads a voice note and transcribes it locally. Returns the transcript,
    or None if the download fails or there's nothing useful to transcribe."""
    try:
        dl = json.loads(run_wacli([config.WACLI_BIN, "media", "download",
                                   "--chat", chat, "--id", msg_id, "--json"], run=run))
    except (ShellError, ValueError):
        return None   # expired media (HTTP 410) / not downloadable → skip
    if not dl.get("success"):
        return None
    path = (dl.get("data") or {}).get("path")
    if not path:
        return None
    return transcribe_fn(path)
```

- [ ] **Step 4: Rewrite `enrich` to branch by media type**

Replace the entire existing `enrich` function with:

```python
def enrich(cands: list[Candidate], *, run: Runner = run_cmd,
           model: str | None = None, transcribe_fn=transcribe.transcribe) -> list[Candidate]:
    """Replaces the text of media candidates with their enriched content: vision for
    images/documents (parallel), transcription for audio (sequential, in-process model).
    Text candidates pass through intact; media without useful content is discarded.
    Preserves order."""
    vision_idx = [i for i, c in enumerate(cands)
                  if c.media_type and c.media_type != "audio"]
    audio_idx = [i for i, c in enumerate(cands) if c.media_type == "audio"]
    if not vision_idx and not audio_idx:
        return list(cands)

    descs: dict[int, str | None] = {}

    if vision_idx:
        def describe(i: int):
            c = cands[i]
            return describe_media(c.channel_ext_id, c.source_ref, run=run, model=model)
        with ThreadPoolExecutor(max_workers=min(_VISION_CONCURRENCY, len(vision_idx))) as ex:
            descs.update(dict(zip(vision_idx, ex.map(describe, vision_idx))))

    # Audio is GPU/ANE-bound and shares one cached model → run sequentially.
    for i in audio_idx:
        c = cands[i]
        descs[i] = transcribe_audio(c.channel_ext_id, c.source_ref, run=run,
                                    transcribe_fn=transcribe_fn)

    out: list[Candidate] = []
    for i, c in enumerate(cands):
        if c.media_type is None:
            out.append(c)
            continue
        desc = descs.get(i)
        if not desc:
            continue   # attachment without useful content → discarded
        new_text = (c.text + "\n" + desc).strip() if c.text else desc
        out.append(c.with_text(new_text))
    return out
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_media_source.py -v`
Expected: PASS (all existing vision tests still pass plus the 6 new audio tests).

- [ ] **Step 6: Commit**

```bash
git add alfredo/sources/media.py tests/test_media_source.py
git commit -m "feat(media): transcribe audio candidates, branch enrich by type"
```

---

### Task 5: `backfill-audio` command for recent history

**Files:**
- Modify: `alfredo/backfill.py` (add `backfill_audio`)
- Modify: `alfredo/cli.py` (add `_cmd_backfill_audio`, register the subparser, update the module docstring)
- Test: `tests/test_backfill.py`

**Interfaces:**
- Consumes: `whatsapp.collect_whatsapp`, `media.enrich` (Task 4), `classifier.classify`, `deduper.resolve`, `store.apply_verdicts`, `db.channels_by_tier`, `store.recent_dismissed_titles`.
- Produces: `backfill_audio(conn, *, days: int = 7, run: Runner = run_cmd, now=None, transcribe_fn=transcribe.transcribe) -> dict` returning `{"audios": int, "items": int}`. Collects recent WhatsApp audio over the window, transcribes, classifies, dedups, stores. **Does not advance watermarks and does not sync** — the CLI command runs the syncs afterward.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_backfill.py` (note the existing imports at the top of that file already include `json`, `backfill`, `db`, `store`, `Verdict`, `Candidate`):

```python
def test_backfill_audio_transcribes_and_stores(tmp_db, monkeypatch):
    conn = _setup(tmp_db)   # one 'core' whatsapp channel: x@g.us

    # collect_whatsapp returns one audio + one text message; backfill keeps only audio.
    def run(args, **kw):
        if "messages" in args and "list" in args:
            return json.dumps({"success": True, "data": {"messages": [
                {"MsgID": "AUD1", "MediaType": "audio", "Timestamp": "2026-06-25T10:00:00Z",
                 "SenderName": "Vecina", "MediaCaption": "[audio]"},
                {"MsgID": "TXT1", "Timestamp": "2026-06-25T11:00:00Z",
                 "SenderName": "Vecina", "Text": "hola"},
            ]}})
        if "media" in args and "download" in args:
            return json.dumps({"success": True, "data": {"path": "/v.ogg"}})
        raise AssertionError(f"unexpected call: {args}")

    # Stub the LLM stages so the test stays offline.
    monkeypatch.setattr(backfill.classifier, "classify",
        lambda cands, **kw: [Verdict(source_ref=c.source_ref, kind="action",
                                     status="open", title=c.text, confidence=0.9)
                             for c in cands])
    monkeypatch.setattr(backfill.deduper, "resolve",
        lambda conn, cands, verdicts, **kw: backfill.deduper.ResolveResult(
            new_items=verdicts, updates=[]))

    res = backfill.backfill_audio(conn, days=7, now=_NOW, run=run,
                                  transcribe_fn=lambda p: "buscar a las 15hs el lunes")
    assert res == {"audios": 1, "items": 1}
    row = conn.execute("SELECT title FROM items WHERE source_ref='AUD1'").fetchone()
    assert row is not None and row[0] == "buscar a las 15hs el lunes"
    # text message was NOT processed by the audio backfill
    assert conn.execute("SELECT 1 FROM items WHERE source_ref='TXT1'").fetchone() is None
    # watermarks untouched
    assert db.get_watermark(conn, "x@g.us") is None


def test_backfill_audio_no_audios_is_a_noop(tmp_db, monkeypatch):
    conn = _setup(tmp_db)

    def run(args, **kw):
        if "messages" in args and "list" in args:
            return json.dumps({"success": True, "data": {"messages": [
                {"MsgID": "TXT1", "Timestamp": "2026-06-25T11:00:00Z",
                 "SenderName": "V", "Text": "hola"}]}})
        raise AssertionError("must not download/classify when there are no audios")

    res = backfill.backfill_audio(conn, days=7, now=_NOW, run=run,
                                  transcribe_fn=lambda p: "x")
    assert res == {"audios": 0, "items": 0}
```

Add this constant near the top of `tests/test_backfill.py` (after the imports):

```python
from datetime import datetime, timezone
_NOW = datetime(2026, 6, 26, 12, 0, tzinfo=timezone.utc)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_backfill.py::test_backfill_audio_transcribes_and_stores -v`
Expected: FAIL with `AttributeError: module 'alfredo.backfill' has no attribute 'backfill_audio'`

- [ ] **Step 3: Implement `backfill_audio`**

In `alfredo/backfill.py`, update the imports at the top:

```python
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from alfredo import classifier, deduper, reminders_sync, store
from alfredo.shell import run_cmd
from alfredo.sources import media, whatsapp
from alfredo.sources import transcribe as _transcribe
from alfredo.sources.base import Runner
from alfredo import db
```

(Keep the existing `backfill_refs` function as-is.) Then append:

```python
def backfill_audio(conn, *, days: int = 7, run: Runner = run_cmd, now=None,
                   transcribe_fn=_transcribe.transcribe) -> dict:
    """Re-process WhatsApp voice notes from the last `days` days that earlier runs
    skipped: collect → transcribe → classify → dedup → store. Does NOT advance
    watermarks (so a normal run is unaffected) and does NOT sync (the caller does)."""
    now = now or datetime.now(timezone.utc)
    floor = (now - timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")

    cands = []
    for ch in db.channels_by_tier(conn, ["core", "watch"]):
        if ch["kind"] != "whatsapp":
            continue
        for c in whatsapp.collect_whatsapp(ch["ext_id"], ch["name"], after=floor, run=run):
            if c.media_type == "audio":
                cands.append(c)
    if not cands:
        return {"audios": 0, "items": 0}

    enriched = media.enrich(cands, run=run, transcribe_fn=transcribe_fn)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(enriched, today=today, dismissed_hints=hints, run=run)
    try:
        result = deduper.resolve(conn, enriched, verdicts, run=run)
    except Exception:
        result = deduper.ResolveResult(new_items=verdicts, updates=[])
    res = store.apply_verdicts(conn, enriched, result.new_items)
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
        store.clear_calendar_synced(conn, u.item_id)
    return {"audios": len(cands), "items": res["inserted"]}
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `pytest tests/test_backfill.py -v`
Expected: PASS (existing `backfill_refs` tests plus the 2 new audio tests).

- [ ] **Step 5: Wire the CLI command**

In `alfredo/cli.py`, update the module docstring on line 1:

```python
"""Alfredo CLI: run | seed | channels | items | item | dedupe | backfill-refs | backfill-audio."""
```

Add the command handler after `_cmd_backfill_refs` (the syncs mirror `_cmd_run`'s error handling so backfilled items reach Reminders/Calendar in one command):

```python
def _cmd_backfill_audio(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    try:
        res = backfill.backfill_audio(conn, days=args.days)
    except Exception as e:
        print(f"backfill-audio failed: {e}", file=sys.stderr)
        return 1
    try:
        reminders_sync.sync(conn)
    except Exception as e:
        print(f"reminders_sync failed: {e}", file=sys.stderr)
    try:
        calendar_sync.sync(conn)
    except Exception as e:
        print(f"calendar_sync failed: {e}", file=sys.stderr)
    print(f"audios={res['audios']} items={res['items']}")
    return 0
```

Register the subparser next to `backfill-refs` (after the `pbr` block, before the `pw = sub.add_parser("work", ...)` line):

```python
    pba = sub.add_parser("backfill-audio",
                         help="transcribe WhatsApp voice notes from the last N days")
    pba.add_argument("--days", type=int, default=7)
    pba.set_defaults(func=_cmd_backfill_audio)
```

- [ ] **Step 6: Add a CLI smoke test**

Add to `tests/test_cli.py`:

```python
def test_backfill_audio_command(tmp_db, monkeypatch):
    from alfredo import cli, backfill
    monkeypatch.setattr(backfill, "backfill_audio",
                        lambda conn, **kw: {"audios": 2, "items": 1})
    monkeypatch.setattr(cli.reminders_sync, "sync", lambda conn, **kw: {})
    monkeypatch.setattr(cli.calendar_sync, "sync", lambda conn, **kw: {})
    assert cli.main(["backfill-audio", "--days", "14"]) == 0
```

- [ ] **Step 7: Run the CLI test to verify it passes**

Run: `pytest tests/test_cli.py::test_backfill_audio_command -v`
Expected: PASS

- [ ] **Step 8: Run the full suite**

Run: `pytest`
Expected: PASS (entire suite green).

- [ ] **Step 9: Commit**

```bash
git add alfredo/backfill.py alfredo/cli.py tests/test_backfill.py tests/test_cli.py
git commit -m "feat(backfill): backfill-audio command for recent voice notes"
```

---

### Task 6: Live smoke test (manual)

**Files:** none (operational verification).

This is the only step that exercises the real `mlx-whisper` model (downloads ~1.5GB on first run).

- [ ] **Step 1: One real backfill over a short window**

Run: `alfredo backfill-audio --days 3`
Expected: prints `audios=N items=M` with `N > 0` (there are recent voice notes in core groups). First run downloads the model; subsequent runs are fast.

- [ ] **Step 2: Spot-check a transcribed item**

Run: `alfredo items`
Expected: at least one item whose text matches the content of a recent voice note (Spanish), now visible as an action/event.

- [ ] **Step 3: Confirm a normal run picks up new voice notes going forward**

Run: `alfredo run`
Expected: completes without error; any new voice note since the last watermark is transcribed and classified inline.

---

## Self-Review

**Spec coverage:**
- Goal 1 (transcribe going forward → pipeline): Tasks 2, 3, 4. ✓
- Goal 2 (backfill recent history): Task 5. ✓
- Goal 3 (local, no API key, private): Task 1 (mlx-whisper dep), Task 2 (in-process, lazy import). ✓
- Design §1 `transcribe.py`: Task 2. ✓
- Design §2 config + dependency: Task 1. ✓
- Design §3 whatsapp audio candidates: Task 3 (constant baked to `"audio"`, verified live). ✓
- Design §4 media branch: Task 4. ✓
- Design §5 backfill: Task 5. ✓
- Error handling (degrade-don't-crash): covered by `transcribe` try/except (Task 2), `transcribe_audio` download guards (Task 4), `deduper.resolve` try/except + no watermark advance (Task 5). ✓
- Testing (no real model in tests): all unit tests inject `transcribe_fn`/`backend`; the only real-model exercise is the manual Task 6. ✓

**Placeholder scan:** No TBD/TODO; every code step shows complete code; every test shows real assertions. ✓

**Type consistency:** `transcribe(path, *, backend)` / `Backend = Callable[[str], str]` (Task 2) is consumed via `transcribe_fn=transcribe.transcribe` in `media.transcribe_audio` and `media.enrich` (Task 4) and `backfill_audio` (Task 5) — same callable shape (`path -> str | None` for `transcribe_fn`; the raw `backend` is `path -> str`). `enrich` keeps its existing `run`/`model` params and adds `transcribe_fn`. `backfill_audio` returns `{"audios", "items"}`, matched by both backfill tests and the CLI handler. ✓
