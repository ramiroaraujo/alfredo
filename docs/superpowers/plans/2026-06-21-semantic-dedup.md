# Dedup semántico (Fase 3) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Colapsar múltiples mensajes sobre la misma acción en un solo item/reminder, vía un paso de dedup semántico con LLM (por corrida + limpieza retroactiva).

**Architecture:** Nuevo módulo `alfredo/deduper.py` que hace clustering semántico vía `claude -p` (mismo patrón que el classifier: detrás del `run` inyectable, `strip_anthropic_key=True`, parseo de envelope). Se inserta en `run_pipeline` entre `classify` y el store, con try/except (si falla, degrada a insertar los verdicts tal cual). Estado nuevo de item `merged`; `update_item_fields` dispara re-sync del reminder (delete + recreate, porque reminders-cli no edita prioridad/fecha). Comando `alfredo dedupe` para limpieza retroactiva.

**Tech Stack:** Python 3.14 stdlib-only en runtime (sqlite3, subprocess, json, re, dataclasses, pathlib), pytest dev-only, `.venv` en la raíz. CLIs externos (`claude`, `reminders`, `wacli`) detrás del `Runner` inyectable.

## Global Constraints

- Stdlib-only en runtime; pytest solo en dev. Correr con `.venv/bin/python -m pytest`.
- NO PII familiar en archivos versionados (teléfonos reales, nombres de hijos, JIDs/dominios reales). Tests 100% sintéticos (`x@g.us`, `5490000000000@s.whatsapp.net`, "Hijo Uno"). La PII vive solo en `~/.alfredo/alfredo.local.toml` (no versionado).
- El classifier/deduper SIEMPRE llaman `claude -p` con `strip_anthropic_key=True` (sino "Credit balance too low").
- Modelo de dedup: `config.CLASSIFIER_MODEL` (Sonnet 4.6), misma vía headless que el classifier.
- Conservador: ante la duda NO mergea (mejor un dup que perder una acción distinta). Nunca mergea entre `kind` distintos ni entre canales distintos. Solo `kind='accion'`.
- Subagentes: stagear archivos explícitos en cada commit (NUNCA `git add -A`).
- `status` es TEXT libre sin CHECK → el nuevo valor `merged` NO requiere migración de schema.

---

## File Structure

- **Create** `alfredo/deduper.py` — juicio semántico vía LLM. `_cluster` (llamada LLM compartida), `resolve` (dedup por corrida: nuevos vs existentes), `dedupe_existing` (retroactivo). Dataclasses `Update` y `ResolveResult`, excepción `DeduperError`.
- **Create** `alfredo/deduper_prompt.md` — prompt de clustering conservador.
- **Create** `tests/test_deduper.py` — tests de `_cluster`, `resolve`, `dedupe_existing` con fakes de `run`.
- **Modify** `alfredo/store.py` — agregar `update_item_fields` (dispara re-sync) y `mark_merged` (status `merged` + decisión `kind='merge'`).
- **Modify** `alfredo/schema.sql` — comentario del campo `status` incluye `'merged'`.
- **Modify** `alfredo/reminders_sync.py` — push loop borra el reminder viejo antes de recrear (re-sync); forward loop borra el reminder de items `merged`.
- **Modify** `alfredo/cli.py` — `run_pipeline` pasa por `deduper.resolve` (con fallback); nuevo subcomando `dedupe`.
- **Modify** `tests/test_store.py`, `tests/test_reminders_sync.py`, `tests/test_cli.py` — tests de los cambios.

---

## Task 1: store — `update_item_fields`, `mark_merged` + schema `merged`

**Files:**
- Modify: `alfredo/store.py`
- Modify: `alfredo/schema.sql:17`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `alfredo.db` (conn), tablas `items`/`decisions` del schema existente.
- Produces:
  - `store.update_item_fields(conn, item_id: int, *, title, detail, due_date, due_time, urgency) -> None` — actualiza campos + pone `reminder_synced_at=NULL` conservando `reminder_id` (dispara re-sync). Commitea.
  - `store.mark_merged(conn, item_id: int, into_id: int) -> None` — status `merged` + fila en `decisions` (`kind='merge'`, `note='merged_into:<into_id>'`). Commitea.

- [ ] **Step 1: Write the failing tests**

En `tests/test_store.py`, agregar al final (reusa los helpers `_setup`/`_cand` ya presentes en el archivo):

```python
def test_update_item_fields_triggers_resync(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    store.set_reminder_id(conn, iid, "EXT-1")
    store.update_item_fields(conn, iid, title="T2", detail="d", due_date="2026-07-01",
                             due_time=None, urgency="high")
    row = conn.execute(
        "SELECT title, urgency, reminder_id, reminder_synced_at FROM items WHERE id=?",
        (iid,)).fetchone()
    assert row["title"] == "T2" and row["urgency"] == "high"
    assert row["reminder_id"] == "EXT-1"          # se conserva
    assert row["reminder_synced_at"] is None        # re-sync disparado


def test_mark_merged_sets_status_and_decision(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_merged(conn, iid, 42)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "merged"
    dec = conn.execute("SELECT kind, note FROM decisions WHERE item_id=?", (iid,)).fetchone()
    assert dec["kind"] == "merge" and dec["note"] == "merged_into:42"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_store.py::test_update_item_fields_triggers_resync tests/test_store.py::test_mark_merged_sets_status_and_decision -v`
Expected: FAIL con `AttributeError: module 'alfredo.store' has no attribute 'update_item_fields'`.

- [ ] **Step 3: Implement in `alfredo/store.py`**

Agregar estas dos funciones al final del archivo:

```python
def update_item_fields(conn, item_id: int, *, title, detail, due_date,
                       due_time, urgency) -> None:
    """Actualiza campos de un item y dispara re-sync del reminder: pone
    reminder_synced_at=NULL conservando reminder_id, para que reminders_sync
    borre el reminder viejo y lo recree (reminders-cli no edita prioridad/fecha)."""
    conn.execute(
        "UPDATE items SET title=?, detail=?, due_date=?, due_time=?, urgency=?, "
        "reminder_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
        (title, detail, due_date, due_time, urgency, item_id),
    )
    conn.commit()


def mark_merged(conn, item_id: int, into_id: int) -> None:
    """Marca un item como absorbido en otro (status 'merged' + decisión auditable)."""
    conn.execute(
        "UPDATE items SET status='merged', updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    row = conn.execute("SELECT channel_id FROM items WHERE id=?", (item_id,)).fetchone()
    conn.execute(
        "INSERT INTO decisions (item_id, channel_id, kind, note) VALUES (?,?,?,?)",
        (item_id, row["channel_id"] if row else None, "merge", f"merged_into:{into_id}"),
    )
    conn.commit()
```

- [ ] **Step 4: Update schema comment in `alfredo/schema.sql`**

Cambiar la línea del campo `status` (línea 17):

```sql
  status         TEXT NOT NULL,         -- 'pending_review'|'open'|'done'|'dismissed'|'merged'
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_store.py -v`
Expected: PASS (todos, incluidos los nuevos).

- [ ] **Step 6: Commit**

```bash
git add alfredo/store.py alfredo/schema.sql tests/test_store.py
git commit -m "feat(store): update_item_fields (re-sync) y mark_merged + status merged"
```

---

## Task 2: deduper — módulo, dataclasses, `_cluster` + prompt

**Files:**
- Create: `alfredo/deduper.py`
- Create: `alfredo/deduper_prompt.md`
- Test: `tests/test_deduper.py`

**Interfaces:**
- Consumes: `config.CLAUDE_BIN`, `config.CLASSIFIER_MODEL`; `classifier.Verdict`, `classifier.parse_result`; `shell.run_cmd`; `sources.base.Runner`.
- Produces:
  - `deduper.DeduperError` (Exception).
  - `deduper.Update` dataclass: `item_id:int, title, detail, due_date, due_time, urgency`.
  - `deduper.ResolveResult` dataclass: `new_items: list[Verdict]`, `updates: list[Update]`.
  - `deduper._cluster(entries: list[dict], *, run) -> list[dict]` — 1 llamada LLM. `entries` = `[{"id","title","detail","due_date","due_time","urgency"}]`. Devuelve grupos de merge `[{"members":[id,...],"title","detail","due_date","due_time","urgency"}]`, solo los de ≥2 miembros. Si `len(entries) < 2`, devuelve `[]` sin llamar al LLM. Lanza `DeduperError` si el envelope trae `is_error`.

- [ ] **Step 1: Write the failing tests**

Crear `tests/test_deduper.py`:

```python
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


def _v(ref, title, kind="accion", urgency="none"):
    status = "pending_review" if kind == "dudoso" else "open"
    return Verdict(source_ref=ref, kind=kind, status=status, title=title,
                   confidence=0.9, urgency=urgency)


def _run_groups(groups):
    """Fake de claude -p: devuelve los grupos dados envueltos como el classifier."""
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_deduper.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.deduper'`.

- [ ] **Step 3: Create `alfredo/deduper_prompt.md`**

```markdown
Sos Alfredo. Recibís una lista de acciones (to-dos) del MISMO grupo familiar. Algunas son la
MISMA acción concreta descrita en mensajes distintos (duplicados). Tu tarea: agrupar SOLO las
que son inequívocamente la misma acción y consolidar sus campos.

REGLA DE ORO (conservadora): si NO estás seguro de que dos acciones son la misma tarea concreta,
NO las agrupes. Es preferible dejar un duplicado que fusionar dos acciones distintas y perder una.
Nunca agrupes acciones que requieren pasos distintos (ej. "anotarse al kiosco" vs "pagar la cuota").

Cada acción viene como:
[<id>] <título> | detalle: <...> | vence: <fecha> | urgencia: <none|low|medium|high>

Para cada GRUPO de 2 o más ids que son la misma acción, devolvé un objeto:
{"members": ["<id>", "<id>", ...],
 "title": "<el título más específico y claro del grupo>",
 "detail": "<detalle consolidado, o null>",
 "due_date": "YYYY-MM-DD|null",
 "due_time": "HH:MM|null",
 "urgency": "none|low|medium|high"}

Consolidación: elegí el título más concreto; la fecha si algún miembro la trae (la más temprana si
hay varias); la urgencia MÁS ALTA del grupo; un detalle que sume contexto sin repetir.

SALIDA: SOLO un array JSON con los grupos de 2+ ids. Si no hay duplicados claros, devolvé [].
Sin markdown, sin texto antes ni después.

Acciones:
{{ENTRIES}}
```

- [ ] **Step 4: Create `alfredo/deduper.py`**

```python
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
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_deduper.py -v`
Expected: PASS (los 4 tests de `_cluster`).

- [ ] **Step 6: Commit**

```bash
git add alfredo/deduper.py alfredo/deduper_prompt.md tests/test_deduper.py
git commit -m "feat(deduper): módulo + _cluster (LLM) + prompt de clustering conservador"
```

---

## Task 3: deduper — `resolve` (dedup por corrida)

**Files:**
- Modify: `alfredo/deduper.py`
- Test: `tests/test_deduper.py`

**Interfaces:**
- Consumes: `_cluster`, `Update`, `ResolveResult`, `Verdict` (Task 2); `db.get_channel_by_ext`.
- Produces:
  - `deduper.resolve(conn, cands: list[Candidate], verdicts: list[Verdict], *, run) -> ResolveResult`
    - Verdicts con `kind != 'accion'` pasan derecho a `new_items`, sin tocar.
    - Verdicts `accion` se agrupan por canal (vía `cands` para mapear `source_ref → channel_ext_id`); por canal se clusterizan los nuevos + los items `open`/`accion` existentes del canal.
    - Cluster solo-nuevos → 1 `Verdict` consolidado en `new_items` (campos = lo mejor; `source_ref` = el del representativo).
    - Cluster con existente(s) → un `Update` al existente representativo; los nuevos se pliegan (no se insertan).
    - Helpers internos `_group_fields`, `_merged_verdict`, `_update_from` (compartidos con Task 4).

- [ ] **Step 1: Write the failing tests**

Agregar a `tests/test_deduper.py`:

```python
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
    assert res.new_items[0].source_ref == "M0"   # ref del representativo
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


def test_resolve_conservative_keeps_distinct(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1"), _cand("M2")]
    verdicts = [_v("M1", "Pagar cuota"), _v("M2", "Mandar vianda")]
    res = deduper.resolve(conn, cands, verdicts, run=_run_groups([]))
    assert len(res.new_items) == 2
    assert res.updates == []


def test_resolve_passthrough_non_accion(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1"), _cand("M2")]
    verdicts = [_v("M1", "Acto escolar", kind="aviso"),
                _v("M2", "¿Es para Ramiro?", kind="dudoso")]
    calls = []
    def run(args, **kw):
        calls.append(1)
        return "{}"
    res = deduper.resolve(conn, cands, verdicts, run=run)
    assert len(res.new_items) == 2
    assert calls == []   # sin acciones → no se llama al LLM
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_deduper.py -k resolve -v`
Expected: FAIL con `AttributeError: module 'alfredo.deduper' has no attribute 'resolve'`.

- [ ] **Step 3: Implement in `alfredo/deduper.py`**

Agregar (después de `_cluster`):

```python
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
    """Dedup por corrida. Agrupa acciones nuevas por canal y las clusteriza contra
    los items open/accion existentes del canal. Non-accion pasan derecho."""
    ref_to_channel = {c.source_ref: c.channel_ext_id for c in cands}
    new_items: list[Verdict] = [v for v in verdicts if v.kind != "accion"]
    updates: list[Update] = []

    by_channel: dict[str, list[Verdict]] = {}
    for v in verdicts:
        if v.kind != "accion":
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
                "SELECT id, title, detail, due_date, due_time, urgency FROM items "
                "WHERE channel_id=? AND status='open' AND kind='accion'",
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
                updates.append(_update_from(exist_by_id[m_exist[0]], f))
            else:
                new_items.append(_merged_verdict(new_by_id[m_new[0]], f))
            handled.update(m_new)

        for eid, v in new_by_id.items():
            if eid not in handled:
                new_items.append(v)

    return ResolveResult(new_items=new_items, updates=updates)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_deduper.py -v`
Expected: PASS (todos: `_cluster` + `resolve`).

- [ ] **Step 5: Commit**

```bash
git add alfredo/deduper.py tests/test_deduper.py
git commit -m "feat(deduper): resolve — dedup por corrida (nuevos vs existentes por canal)"
```

---

## Task 4: deduper — `dedupe_existing` (limpieza retroactiva)

**Files:**
- Modify: `alfredo/deduper.py`
- Test: `tests/test_deduper.py`

**Interfaces:**
- Consumes: `_cluster`, `_group_fields` (Tasks 2–3); `store.update_item_fields`, `store.mark_merged` (Task 1).
- Produces:
  - `deduper.dedupe_existing(conn, *, run) -> int` — por canal, clusteriza los items `open`/`accion` actuales entre sí. Cada cluster de ≥2: sobreviviente = el de menor `id` (más viejo), consolida sus campos vía `update_item_fields`, marca los otros `merged`. Devuelve cuántos mergeó.

- [ ] **Step 1: Write the failing test**

Agregar a `tests/test_deduper.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_deduper.py -k dedupe_existing -v`
Expected: FAIL con `AttributeError: module 'alfredo.deduper' has no attribute 'dedupe_existing'`.

- [ ] **Step 3: Implement in `alfredo/deduper.py`**

Agregar al final:

```python
def dedupe_existing(conn, *, run: Runner = run_cmd) -> int:
    """Limpieza retroactiva: clusteriza los items open/accion existentes por canal.
    Cada cluster de >1 colapsa en el de menor id (sobreviviente); el resto → 'merged'."""
    merged = 0
    channel_ids = [r["channel_id"] for r in conn.execute(
        "SELECT DISTINCT channel_id FROM items WHERE status='open' AND kind='accion'"
    ).fetchall()]
    for cid in channel_ids:
        rows = conn.execute(
            "SELECT id, title, detail, due_date, due_time, urgency FROM items "
            "WHERE channel_id=? AND status='open' AND kind='accion' ORDER BY id",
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_deduper.py -v`
Expected: PASS (todos).

- [ ] **Step 5: Commit**

```bash
git add alfredo/deduper.py tests/test_deduper.py
git commit -m "feat(deduper): dedupe_existing — limpieza retroactiva por canal"
```

---

## Task 5: reminders_sync — re-sync (delete+recreate) + forward de `merged`

**Files:**
- Modify: `alfredo/reminders_sync.py:48-77`
- Test: `tests/test_reminders_sync.py`

**Interfaces:**
- Consumes: `reminders.delete_reminder`, `reminders.add_reminder`; `store.set_reminder_id`, `store.mark_reminder_pushed`; `build_notes`.
- Produces: `reminders_sync.sync(conn, *, run) -> dict` (firma sin cambios), con dos comportamientos nuevos:
  - **Push (re-sync):** para un item `open`/`accion` con `reminder_synced_at IS NULL` que YA tiene `reminder_id` (vino de un update), borra el reminder viejo y pone `reminder_id=NULL` antes de recrear.
  - **Forward:** items `merged` (además de `dismissed`) con reminder vivo → `delete_reminder`.

- [ ] **Step 1: Write the failing tests**

Agregar a `tests/test_reminders_sync.py` (reusa `_setup`, `_accion`, `make_run`):

```python
def test_sync_resync_updated_item_deletes_old_and_recreates(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "Pagar cuota")
    store.mark_reminder_pushed(conn, iid)
    store.set_reminder_id(conn, iid, "OLD")
    # update dispara re-sync: synced_at NULL, reminder_id conservado ("OLD")
    store.update_item_fields(conn, iid, title="Pagar cuota marzo", detail=None,
                             due_date=None, due_time=None, urgency="high")
    calls = []
    reminders_sync.sync(conn, run=make_run("[]", calls))
    assert any("delete" in c and "OLD" in c for c in calls)   # borró el viejo
    assert any("add" in c for c in calls)                       # recreó
    row = conn.execute("SELECT reminder_synced_at, reminder_id FROM items WHERE id=?",
                       (iid,)).fetchone()
    assert row["reminder_synced_at"] is not None                 # re-pusheado
    assert row["reminder_id"] is None                            # viejo limpiado


def test_sync_deletes_merged_reminder(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    store.mark_merged(conn, iid, 999)
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("delete" in c and "E1" in c for c in calls)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py::test_sync_resync_updated_item_deletes_old_and_recreates tests/test_reminders_sync.py::test_sync_deletes_merged_reminder -v`
Expected: FAIL (el re-sync no borra `OLD` → assert delete falla; merged no se borra → assert delete falla).

- [ ] **Step 3: Implement in `alfredo/reminders_sync.py`**

Reemplazar el bloque del forward loop (líneas ~48-59) para incluir `merged`:

```python
    # Forward de acciones por CLI: items done/dismissed/merged cuyo reminder sigue vivo.
    for row in conn.execute(
        "SELECT id, status FROM items "
        "WHERE status IN ('done','dismissed','merged') AND reminder_synced_at IS NOT NULL"
    ).fetchall():
        rem = by_item.get(row["id"])
        if rem is None:
            continue
        if row["status"] == "done" and not rem["is_completed"]:
            reminders.complete_reminder(rem["external_id"], run=run)
        elif row["status"] in ("dismissed", "merged"):
            reminders.delete_reminder(rem["external_id"], run=run)
```

Reemplazar el bloque del push loop (líneas ~61-77) para borrar el reminder viejo antes de recrear:

```python
    # Push (forward): acciones open sin sincronizar. Si ya tienen reminder_id (vino de
    # un update), se borra el reminder viejo y se recrea (reminders-cli no edita prio/fecha).
    for row in conn.execute(
        "SELECT i.id, i.title, i.detail, i.due_date, i.due_time, i.urgency, "
        "       i.reminder_id, c.name AS channel "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.kind='accion' AND i.reminder_synced_at IS NULL"
    ).fetchall():
        if row["reminder_id"]:
            reminders.delete_reminder(row["reminder_id"], run=run)
            store.set_reminder_id(conn, row["id"], None)
        reminders.add_reminder(
            title=row["title"],
            notes=build_notes(row["detail"], row["channel"], row["id"]),
            due_date=row["due_date"],
            due_time=row["due_time"],
            priority=row["urgency"] or "none",
            run=run,
        )
        store.mark_reminder_pushed(conn, row["id"])
        pushed += 1
```

- [ ] **Step 4: Run the full reminders_sync suite**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -v`
Expected: PASS (los nuevos + los 8 existentes; `test_sync_pushes_open_accion` sigue verde porque el item nuevo no tiene `reminder_id`).

- [ ] **Step 5: Commit**

```bash
git add alfredo/reminders_sync.py tests/test_reminders_sync.py
git commit -m "feat(reminders_sync): re-sync (delete+recreate) en updates + forward de merged"
```

---

## Task 6: cli — `run_pipeline` con dedup + comando `dedupe`

**Files:**
- Modify: `alfredo/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `deduper.resolve`, `deduper.ResolveResult`, `deduper.dedupe_existing` (Tasks 2–4); `store.apply_verdicts`, `store.update_item_fields` (Task 1); `reminders_sync.sync`.
- Produces:
  - `run_pipeline` ahora pasa por `deduper.resolve` entre `classify` y el store, envuelto en try/except (si falla → `ResolveResult(new_items=verdicts, updates=[])`, degradación sin crash). Return dict sin cambios de forma (`candidates`, `items`, `reminders`, `notified`).
  - Subcomando `alfredo dedupe`: corre `deduper.dedupe_existing` + `reminders_sync.sync` (con try/except), imprime `mergeados=<n> reminders=<dict>`.

- [ ] **Step 1: Write the failing tests**

Agregar a `tests/test_cli.py` (ya importa `cli`, `db`, `datetime`, `load_fixture`):

```python
def test_run_pipeline_isolates_deduper_failure(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000001@g.us",
                      name="Grupo Core Uno", tier="core")

    def boom(*a, **k):
        raise RuntimeError("dedup LLM down")

    monkeypatch.setattr(cli.deduper, "resolve", boom)

    def run(args, **kw):
        if args[0].endswith("wacli") or args[0] == "wacli":
            if "messages" in args:
                return load_fixture("wacli_messages.json")
            if "chats" in args:
                return load_fixture("wacli_chats.json")
            return ""
        if "claude" in args[0] or args[0] == "claude":
            return load_fixture("classifier_result.json")
        if args[0].endswith("reminders") or args[0] == "reminders":
            if "show-lists" in args:
                return "Alfredo\n"
            if "show" in args and "--format" in args:
                return "[]"
            return ""
        return "{}"

    # deduper revienta → cae a insertar los verdicts sin dedup, no crashea.
    res = cli.run_pipeline(conn, run=run, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert res["items"] >= 1


def test_main_dedupe_runs(tmp_db, monkeypatch, capsys):
    conn = db.connect()
    db.init_db(conn)
    monkeypatch.setattr(cli.deduper, "dedupe_existing", lambda c, **k: 2)
    monkeypatch.setattr(cli.reminders_sync, "sync",
                        lambda c, **k: {"pushed": 0, "done": 0, "dismissed": 0})
    assert cli.main(["dedupe"]) == 0
    assert "mergeados=2" in capsys.readouterr().out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_cli.py::test_run_pipeline_isolates_deduper_failure tests/test_cli.py::test_main_dedupe_runs -v`
Expected: FAIL (`cli.deduper` no existe / subcomando `dedupe` no registrado).

- [ ] **Step 3: Add deduper import in `alfredo/cli.py`**

Cambiar la línea de import (línea 8):

```python
from alfredo import classifier, collector, db, deduper, discovery, notifier, reminders_sync, store
```

- [ ] **Step 4: Wire `deduper.resolve` into `run_pipeline`**

Reemplazar las líneas del store en `run_pipeline` (líneas ~23-25):

```python
    verdicts = classifier.classify(cands, today=today, dismissed_hints=hints, run=run)
    try:
        result = deduper.resolve(conn, cands, verdicts, run=run)
    except Exception as e:   # dedup falla → degradar a insertar sin dedup, no crashear
        print(f"deduper falló, insertando sin dedup: {e}", file=sys.stderr)
        result = deduper.ResolveResult(new_items=verdicts, updates=[])
    res = store.apply_verdicts(conn, cands, result.new_items)
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
    store.advance_watermarks(conn, cands)
```

- [ ] **Step 5: Add `_cmd_dedupe` and register the subcommand**

Agregar la función (después de `_cmd_item`):

```python
def _cmd_dedupe(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    n = deduper.dedupe_existing(conn)
    sync_res = {"pushed": 0, "done": 0, "dismissed": 0}
    try:
        sync_res = reminders_sync.sync(conn)
    except Exception as e:
        print(f"reminders_sync falló: {e}", file=sys.stderr)
    print(f"mergeados={n} reminders={sync_res}")
    return 0
```

Registrar el parser en `main` (después del bloque `pit` del subcomando `item`):

```python
    pdd = sub.add_parser("dedupe", help="dedup retroactivo de items abiertos")
    pdd.set_defaults(func=_cmd_dedupe)
```

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (los 68 previos + los nuevos de Fase 3). `test_run_pipeline_end_to_end` sigue verde: el fake devuelve el envelope del classifier también para la llamada del deduper, cuyo `result` no trae `members` → `_cluster` devuelve `[]` → todos los verdicts pasan derecho.

- [ ] **Step 7: Commit**

```bash
git add alfredo/cli.py tests/test_cli.py
git commit -m "feat(cli): run_pipeline pasa por deduper.resolve (con fallback) + comando dedupe"
```

---

## Self-Review

**1. Spec coverage** (`docs/superpowers/specs/2026-06-21-semantic-dedup-design.md`):

| Spec | Task |
|------|------|
| §3.1 `deduper.py`: `resolve`, `dedupe_existing`, `_cluster` + prompt | Tasks 2, 3, 4 |
| §3.2 flujo `classify → resolve → store → sync → notify` con try/except | Task 6 |
| §3.3 estado `merged` + decisión `kind='merge'` (`merged_into:<id>`) | Task 1 |
| §3.3 `update_item_fields` (synced_at NULL, conserva reminder_id) | Task 1 |
| §3.3 `mark_merged` | Task 1 |
| §3.4 reminders_sync re-sync (delete+recreate) + forward de `merged` | Task 5 |
| §3.5 CLI `alfredo dedupe`; `run` sin cambios de interfaz | Task 6 |
| §5 conservador (solo ≥2 claros, accion-only, por canal, nunca cross-kind) | prompt (Task 2) + `resolve`/`dedupe_existing` filtran kind/canal |
| §6 testing (8 casos) | cubiertos en Tasks 1–6 |

Sin gaps. `alfredo items --status merged` ya funciona con el `_cmd_items` existente (filtro genérico por status) — sin cambio necesario.

**2. Placeholder scan:** sin TODO/TBD/"manejar edge cases"; todo el código está completo e inline.

**3. Type consistency:** `_cluster(entries, *, run) -> list[dict]` con `members`/`title`/`detail`/`due_date`/`due_time`/`urgency`; `_group_fields` produce ese dict; `_merged_verdict`/`_update_from` lo consumen; `Update(item_id, title, detail, due_date, due_time, urgency)` consistente con su uso en `run_pipeline` (`store.update_item_fields(... title=, detail=, due_date=, due_time=, urgency=)`); `ResolveResult(new_items, updates)`. `dedupe_existing(conn, *, run) -> int`. Firmas coinciden entre tasks.

**Nota de migración:** `status='merged'` no requiere migración (columna TEXT libre, sin CHECK). `db._migrate` no cambia.

**Cierre de fase (post-merge, manual):** correr `alfredo dedupe` una vez para limpiar los ~9 dupes actuales de la lista "Alfredo" antes/después de mergear a main.
