"""The brain: classifies candidates via claude -p headless."""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from alfredo import config
from alfredo.shell import discard_transcript, run_cmd
from alfredo.sources.base import Candidate, Runner

_PROMPT = Path(__file__).parent / "classifier_prompt.md"

# kind → status of the resulting item. 'noise' is discarded.
_STATUS = {"action": "open", "notice": "open", "uncertain": "pending_review"}

CHUNK_SIZE = 50          # candidates per claude -p call (avoids giant prompts / timeout)
_CLASSIFY_CONCURRENCY = 8  # parallel claude -p calls (I/O-bound: subprocess)
_CLASSIFY_TIMEOUT = 600  # seconds per chunk
_CLASSIFY_ATTEMPTS = 3   # retries per chunk on transient claude -p failures (exit 1, blips)


class ClassifierError(Exception):
    pass


@dataclass
class Verdict:
    source_ref: str
    kind: str
    status: str
    title: str
    detail: str | None = None
    due_date: str | None = None
    due_time: str | None = None
    location: str | None = None
    amount: str | None = None
    who: str | None = None
    confidence: float = 0.0
    agent_question: str | None = None
    urgency: str = "none"
    is_event: bool = False


def build_prompt(
    cands: list[Candidate], *, today: str, dismissed_hints,
    prompt_path: Path = _PROMPT, context: dict | None = None,
) -> str:
    if context is None:
        context = {"FAMILY_MAP": config.family_map(), "PEOPLE_MAP": config.people_map()}
    lines = [
        f"[{c.source_ref}] (canal: {c.channel_name}; de: {c.sender}; fecha: {(c.ts or '?')[:10]}) {c.text}"
        for c in cands
    ]
    dismissed = ""
    if dismissed_hints:
        dismissed = ("Patrones que el usuario ya descartó antes (tratá similares como noise):\n"
                     + "\n".join(f"- {h}" for h in dismissed_hints))
    text = (prompt_path.read_text()
            .replace("{{TODAY}}", today)
            .replace("{{DISMISSED}}", dismissed)
            .replace("{{MESSAGES}}", "\n".join(lines)))
    for key, val in context.items():
        text = text.replace(f"{{{{{key}}}}}", val or "")
    return text


def parse_result(result_text: str) -> list[dict]:
    text = result_text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text.strip())


def _rows_to_verdicts(rows: list[dict]) -> list["Verdict"]:
    verdicts: list[Verdict] = []
    for r in rows:
        ref = r.get("ref")
        if not ref:
            continue
        kind = r.get("kind", "uncertain")
        status = _STATUS.get(kind)
        if status is None:  # 'noise' → discard
            continue
        urgency = (r.get("urgency") or "none").lower()
        if urgency not in ("none", "low", "medium", "high"):
            urgency = "none"
        verdicts.append(Verdict(
            source_ref=ref, kind=kind, status=status,
            title=r.get("title") or "(sin título)", detail=r.get("detail"),
            due_date=r.get("due_date"), due_time=r.get("due_time"),
            location=r.get("location"), amount=r.get("amount"), who=r.get("who"),
            confidence=float(r.get("confidence") or 0.0),
            agent_question=r.get("agent_question"), urgency=urgency,
            is_event=bool(r.get("is_event"))))
    return verdicts


def run_chunks(
    cands: list[Candidate], *, today: str, dismissed_hints=(), run: Runner = run_cmd,
    prompt_path: Path = _PROMPT, context: dict | None = None, model: str | None = None,
    map_rows=_rows_to_verdicts,
) -> list:
    """Chunk + parallel (cap _CLASSIFY_CONCURRENCY, order-stable) + retry/skip-bad-chunk;
    each chunk's parsed rows go through map_rows. A real is_error raises ClassifierError."""
    chunks = [cands[i:i + CHUNK_SIZE] for i in range(0, len(cands), CHUNK_SIZE)]
    if not chunks:
        return []

    def work(chunk):
        return _classify_chunk(chunk, today=today, dismissed_hints=dismissed_hints, run=run,
                               prompt_path=prompt_path, context=context, model=model,
                               map_rows=map_rows)

    if len(chunks) == 1:
        return work(chunks[0])
    out: list = []
    with ThreadPoolExecutor(max_workers=min(_CLASSIFY_CONCURRENCY, len(chunks))) as ex:
        for chunk_out in ex.map(work, chunks):   # ex.map preserves input order & re-raises worker errors
            out += chunk_out
    return out


def classify(
    cands: list[Candidate], *, today: str, dismissed_hints=(), run: Runner = run_cmd,
    prompt_path: Path = _PROMPT, context: dict | None = None, model: str | None = None,
) -> list[Verdict]:
    return run_chunks(cands, today=today, dismissed_hints=dismissed_hints, run=run,
                      prompt_path=prompt_path, context=context, model=model,
                      map_rows=_rows_to_verdicts)


def _classify_chunk(
    cands: list[Candidate],
    *,
    today: str,
    dismissed_hints,
    run: Runner,
    prompt_path: Path = _PROMPT,
    context: dict | None = None,
    model: str | None = None,
    map_rows=_rows_to_verdicts,
) -> list:
    if not cands:
        return []
    prompt = build_prompt(cands, today=today, dismissed_hints=list(dismissed_hints),
                          prompt_path=prompt_path, context=context)
    # Prompt goes via stdin: as an argv element a 50-transcript chunk can exceed
    # the OS ARG_MAX (~1MB on macOS) and claude dies with E2BIG before starting.
    args = [config.CLAUDE_BIN, "-p",
            "--output-format", "json", "--model", model or config.CLASSIFIER_MODEL]
    last_err: Exception | None = None
    rows = None
    for _attempt in range(_CLASSIFY_ATTEMPTS):
        try:
            raw = run(args, strip_anthropic_key=True, input_text=prompt,
                      timeout=_CLASSIFY_TIMEOUT)
            envelope = json.loads(raw)
            discard_transcript(envelope.get("session_id"))
            if envelope.get("is_error"):
                raise ClassifierError(f"claude -p failed: {envelope.get('result')!r}")
            rows = parse_result(envelope["result"])
            break
        except ClassifierError:
            raise                    # real error (e.g. credit) → don't mask or retry
        except Exception as e:       # transient call (exit 1) or empty/non-JSON result → retry
            last_err = e
    else:
        # exhausted retries with invalid output → skip this chunk, don't abort the run
        print(f"clasificador: chunk salteado tras {_CLASSIFY_ATTEMPTS} intentos: {last_err}",
              file=sys.stderr)
        return []

    return map_rows(rows)
