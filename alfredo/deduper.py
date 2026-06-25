"""Dedup semántico: colapsa múltiples mensajes sobre la misma acción en un solo item.

El juicio de equivalencia lo hace un LLM (claude -p headless, mismo patrón que el
classifier: detrás del `run` inyectable, strip_anthropic_key, parseo de envelope)."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from alfredo import config, db, store
from alfredo.classifier import Verdict, parse_result
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner

_PROMPT = Path(__file__).parent / "deduper_prompt.md"
_DEDUPE_TIMEOUT = 600  # segundos por llamada


class DeduperError(Exception):
    pass


@dataclass
class Update:
    item_id: int
    title: str
    detail: str | None
    due_date: str | None
    due_time: str | None
    urgency: str


@dataclass
class ResolveResult:
    new_items: list[Verdict]
    updates: list[Update]


def _format_entry(e: dict) -> str:
    parts = [f"[{e['id']}] {e['title']}"]
    if e.get("detail"):
        parts.append(f"detalle: {e['detail']}")
    if e.get("due_date"):
        due = e["due_date"] + (f" {e['due_time']}" if e.get("due_time") else "")
        parts.append(f"vence: {due}")
    parts.append(f"urgencia: {e.get('urgency') or 'none'}")
    return " | ".join(parts)


def _cluster(entries: list[dict], *, run: Runner = run_cmd) -> list[dict]:
    """Una llamada LLM de clustering semántico. Devuelve solo grupos de 2+ ids."""
    if len(entries) < 2:
        return []
    prompt = _PROMPT.read_text().replace(
        "{{ENTRIES}}", "\n".join(_format_entry(e) for e in entries))
    args = [config.CLAUDE_BIN, "-p", prompt,
            "--output-format", "json", "--model", config.CLASSIFIER_MODEL]
    raw = run(args, strip_anthropic_key=True, timeout=_DEDUPE_TIMEOUT)
    envelope = json.loads(raw)
    if envelope.get("is_error"):
        raise DeduperError(f"claude -p falló: {envelope.get('result')!r}")
    groups = parse_result(envelope["result"])
    return [g for g in groups
            if isinstance(g, dict) and len(g.get("members", [])) >= 2]


_URGENCY_ORDER = {"none": 0, "low": 1, "medium": 2, "high": 3}


def _max_urgency(values) -> str:
    best = "none"
    for v in values:
        v = (v or "none").lower()
        if _URGENCY_ORDER.get(v, 0) > _URGENCY_ORDER[best]:
            best = v
    return best


def _group_fields(group: dict) -> dict:
    return {
        "title": group.get("title"),
        "detail": group.get("detail"),
        "due_date": group.get("due_date"),
        "due_time": group.get("due_time"),
        "urgency": (group.get("urgency") or "none").lower(),
    }


def _merged_verdict(rep: Verdict, f: dict) -> Verdict:
    """Verdict consolidado para un cluster nuevo: rep con los mejores campos del grupo."""
    return replace(
        rep,
        title=f["title"] or rep.title,
        detail=f["detail"] if f["detail"] is not None else rep.detail,
        due_date=f["due_date"] if f["due_date"] is not None else rep.due_date,
        due_time=f["due_time"] if f["due_time"] is not None else rep.due_time,
        urgency=f["urgency"] if f["urgency"] in ("none", "low", "medium", "high") else rep.urgency,
    )


def _update_from(survivor, f: dict) -> Update:
    """Update para un item existente que un mensaje nuevo refresca."""
    return Update(
        item_id=survivor["id"],
        title=f["title"] or survivor["title"],
        detail=f["detail"] if f["detail"] is not None else survivor["detail"],
        due_date=f["due_date"] if f["due_date"] is not None else survivor["due_date"],
        due_time=f["due_time"] if f["due_time"] is not None else survivor["due_time"],
        urgency=f["urgency"] if f["urgency"] in ("none", "low", "medium", "high")
        else (survivor["urgency"] or "none"),
    )


def resolve(conn, cands: list[Candidate], verdicts: list[Verdict], *,
            run: Runner = run_cmd) -> ResolveResult:
    """Dedup por corrida. Agrupa acciones y eventos nuevos por canal y los clusteriza
    contra los items open existentes del canal. El resto pasa derecho."""
    ref_to_channel = {c.source_ref: c.channel_ext_id for c in cands}
    new_items: list[Verdict] = [v for v in verdicts if not (v.kind == "accion" or v.is_event)]
    updates: list[Update] = []

    by_channel: dict[str, list[Verdict]] = {}
    for v in verdicts:
        if not (v.kind == "accion" or v.is_event):
            continue
        ext = ref_to_channel.get(v.source_ref)
        if ext is None:
            new_items.append(v)   # canal desconocido → pasa derecho
            continue
        by_channel.setdefault(ext, []).append(v)

    for ext, vs in by_channel.items():
        channel = db.get_channel_by_ext(conn, ext)
        existing = []
        if channel is not None:
            existing = conn.execute(
                "SELECT id, title, detail, due_date, due_time, urgency, is_event FROM items "
                "WHERE channel_id=? AND status='open' AND (kind='accion' OR is_event=1)",
                (channel["id"],),
            ).fetchall()

        new_by_id: dict[str, Verdict] = {}
        exist_by_id: dict = {}
        entries: list[dict] = []
        for i, v in enumerate(vs):
            eid = f"N{i}"
            new_by_id[eid] = v
            entries.append({"id": eid, "title": v.title, "detail": v.detail,
                            "due_date": v.due_date, "due_time": v.due_time,
                            "urgency": v.urgency})
        for row in existing:
            eid = f"I{row['id']}"
            exist_by_id[eid] = row
            entries.append({"id": eid, "title": row["title"], "detail": row["detail"],
                            "due_date": row["due_date"], "due_time": row["due_time"],
                            "urgency": row["urgency"] or "none"})

        handled: set[str] = set()
        for g in _cluster(entries, run=run):
            members = [m for m in g.get("members", []) if m in new_by_id or m in exist_by_id]
            m_new = [m for m in members if m in new_by_id]
            m_exist = [m for m in members if m in exist_by_id]
            if not m_new:
                continue   # grupo solo-existentes → lo maneja dedupe_existing
            f = _group_fields(g)
            if m_exist:
                survivor = exist_by_id[m_exist[0]]
                f["urgency"] = _max_urgency(
                    [f["urgency"]]
                    + [new_by_id[m].urgency for m in m_new]
                    + [exist_by_id[m]["urgency"] for m in m_exist])
                updates.append(_update_from(survivor, f))
            else:
                f["urgency"] = _max_urgency(
                    [f["urgency"]] + [new_by_id[m].urgency for m in m_new])
                new_items.append(_merged_verdict(new_by_id[m_new[0]], f))
            handled.update(m_new)

        for eid, v in new_by_id.items():
            if eid not in handled:
                new_items.append(v)

    return ResolveResult(new_items=new_items, updates=updates)


def dedupe_existing(conn, *, run: Runner = run_cmd) -> int:
    """Limpieza retroactiva: clusteriza los items open/accion existentes por canal.
    Cada cluster de >1 colapsa en el de menor id (sobreviviente); el resto → 'merged'."""
    merged = 0
    channel_ids = [r["channel_id"] for r in conn.execute(
        "SELECT DISTINCT channel_id FROM items WHERE status='open' AND (kind='accion' OR is_event=1)"
    ).fetchall()]
    for cid in channel_ids:
        rows = conn.execute(
            "SELECT id, title, detail, due_date, due_time, urgency, is_event FROM items "
            "WHERE channel_id=? AND status='open' AND (kind='accion' OR is_event=1) ORDER BY id",
            (cid,),
        ).fetchall()
        if len(rows) < 2:
            continue
        by_id = {f"I{r['id']}": r for r in rows}
        entries = [{"id": f"I{r['id']}", "title": r["title"], "detail": r["detail"],
                    "due_date": r["due_date"], "due_time": r["due_time"],
                    "urgency": r["urgency"] or "none"} for r in rows]
        for g in _cluster(entries, run=run):
            members = [m for m in g.get("members", []) if m in by_id]
            if len(members) < 2:
                continue
            members.sort(key=lambda m: by_id[m]["id"])   # sobreviviente = más viejo
            survivor = by_id[members[0]]
            f = _group_fields(g)
            f["urgency"] = _max_urgency(
                [f["urgency"]] + [by_id[m]["urgency"] for m in members])
            store.update_item_fields(
                conn, survivor["id"],
                title=f["title"] or survivor["title"],
                detail=f["detail"] if f["detail"] is not None else survivor["detail"],
                due_date=f["due_date"] if f["due_date"] is not None else survivor["due_date"],
                due_time=f["due_time"] if f["due_time"] is not None else survivor["due_time"],
                urgency=f["urgency"] if f["urgency"] in ("none", "low", "medium", "high")
                else (survivor["urgency"] or "none"))
            for m in members[1:]:
                store.mark_merged(conn, by_id[m]["id"], survivor["id"])
                merged += 1
    return merged
