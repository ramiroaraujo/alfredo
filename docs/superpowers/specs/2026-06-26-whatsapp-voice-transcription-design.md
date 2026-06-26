# WhatsApp voice-note transcription

Date: 2026-06-26
Status: approved (brainstorming), implementation plan pending

## Context / problem

WhatsApp voice notes are a blind spot. Today audio is dropped at collection:
`whatsapp.py` declares `_ENRICHABLE_MEDIA = {"document", "image"}` and
`_candidate_from_msg` returns `None` for any other media type ("audio/video/sticker:
no vision value"). So a voice note never becomes a `Candidate`, never reaches the
classifier, and any logistics it carries (addresses, pickup times, "traé tal cosa
mañana") are lost.

Voice notes are very common in school-group chats, so this gap loses real signal.

The enrichment slot to fix it already exists. The pipeline is:

```
collect_new → media.enrich → classifier.classify → deduper → store → reminders/calendar sync
```

`media.enrich` (`media.py`) downloads each attachment via `wacli media download` and
reads it with a `claude -p --allowedTools Read` vision call, replacing the candidate's
text with a description. Audio just needs a *different* enrichment branch: download the
`.ogg` → transcribe → return text. Everything downstream already operates on text.

`claude -p` Read does not handle audio, so vision cannot help here — a real
speech-to-text step is required. `ffmpeg` is installed; no STT engine is.

## Goals

1. Transcribe WhatsApp voice notes **locally** and feed the transcript through the
   existing classifier → Reminders/Calendar path, so a voice note behaves like any
   text message (gets an action/event, the usual WhatsApp-time reference, dedup).
2. **Backfill** voice notes already skipped in recent history (`backfill-audio --days N`)
   so past logistics aren't permanently lost.
3. Stay within Alfredo's design ethos: **local, no API key, private** — audio never
   leaves the machine.

## Non-goals

- **Slack voice clips.** Different download path (Slack files API, not wacli) and the
  work pipeline has no media enrichment at all today. Separate, larger follow-up.
- Multilingual auto-detection. Personal track is Spanish; language is forced.
- Non-WhatsApp audio sources.
- Bidirectional anything; recurring transcription jobs.

## Decisions (chosen during brainstorming)

- **Engine:** `mlx-whisper` (Apple-Silicon-optimized Whisper), in-process Python lib,
  added to `pyproject` deps. Fully local, no API key — matches the `claude -p` no-key
  pattern. The whole app is Mac-only already (Reminders/Calendar/wacli).
- **Model:** `mlx-community/whisper-large-v3-turbo` (~1.5GB, pulled from the HF cache on
  first use, then local). Overridable via env.
- **Language:** forced to `es` (configurable). Auto-detect misfires on short/noisy clips.
- **Execution:** in-process, **sequential**, with the model **cached once per run**.
  Transcription is GPU/ANE-bound — parallelism just contends, and per-note model reload
  would dominate cost.
- **Quality gate:** discard on empty / too-short transcript (Whisper's
  silence-hallucination guard), mirroring the existing `NADA` discard for vision.

## Design

### 1. New module: `alfredo/sources/transcribe.py`

Single purpose. Public surface:

```python
def transcribe(path: str) -> str | None
```

- Lazy-imports `mlx_whisper` inside the function (keeps the heavy, Apple-Silicon-only
  import off the hot path until an audio actually appears).
- Caches the loaded model at module level so it loads once per run, not per note.
- Calls Whisper with `language=config.TRANSCRIBE_LANG`. `ffmpeg` (already installed)
  decodes the `.ogg`/opus under mlx-whisper's hood — no manual conversion.
- Returns the stripped transcript, or `None` if empty or below a short-length threshold.

### 2. `alfredo/config.py` — new settings

- `WHISPER_MODEL = os.environ.get("ALFREDO_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")`
- `TRANSCRIBE_LANG = os.environ.get("ALFREDO_TRANSCRIBE_LANG", "es")`
- Add `mlx-whisper` to `pyproject.toml` dependencies (uv).

### 3. `alfredo/sources/whatsapp.py` — let voice notes through

- Add the voice-note media type to the set of attachments that produce a candidate so a
  voice note becomes a `Candidate` with `media_type="audio"` and (usually) empty text;
  the transcript fills it in `media.enrich`.
- Keep `_ENRICHABLE_MEDIA = {"document", "image"}` as the *vision* set; introduce a
  separate audio set so the two enrichment routes stay distinct.

> **Plan verification step:** confirm the exact wacli `MediaType` string for voice notes
> (`"audio"` vs `"ptt"`) against a real message before wiring the constant.

### 4. `alfredo/sources/media.py` — branch enrichment by type

`enrich()` today routes everything to vision. Branch on `media_type`:

- `image` / `document` → existing `describe_media` (vision, parallel ThreadPool — unchanged).
- `audio` → download `.ogg` via `wacli media download` (reusing the existing download
  logic) → `transcribe.transcribe(path)`, run **in-process and sequential**. Empty
  transcript → discard, identical to the vision-`NADA` path.

The transcript becomes the candidate's text; the classifier turns it into
action/event/notice and it receives the usual WhatsApp-time reference.

### 5. Backfill: `alfredo backfill-audio --days N`

New CLI subcommand (alongside `backfill-refs`). For each WhatsApp channel:

1. Re-collect messages over the last N days **without advancing watermarks**.
2. Keep only audio candidates.
3. Run the same `media.enrich` → `classifier.classify` → `deduper.resolve` → `store`
   path the main pipeline uses.

`deduper.resolve` prevents collisions with items already created from surrounding text,
so re-processing a window is safe.

## Data flow

```
voice note (wacli message, MediaType=audio)
  → Candidate(media_type="audio", text="")
  → media.enrich: wacli media download → .ogg → transcribe (mlx-whisper, es) → text
  → classifier → action | event | notice | …
  → deduper → store → Reminders / Calendar (+ WhatsApp-time reference)
```

## Error handling (matches the existing degrade-don't-crash pattern)

- Download fail / HTTP-410 expired media → skip (return `None`), don't abort.
- `transcribe` raises (model load, decode) → skip, don't abort.
- Empty / too-short transcript → discard.
- Watermarks advance over the original `cands` list, so a failed audio is not retried
  forever — identical to vision behavior today.

## Testing

Follow the existing style: `Runner` injection / monkeypatch, **no real model in tests**.

- `transcribe` stubbed → `media.enrich` routes `audio` to transcription and `image` to
  vision (assert correct branch called).
- `whatsapp._candidate_from_msg` now emits a candidate for a voice-note message.
- Empty transcript → candidate discarded.
- `backfill-audio` collects audio candidates over the window and dedups against existing
  items (does not advance watermarks).
