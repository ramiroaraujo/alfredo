# Calendar routing + event identity — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rutear eventos (cumples, exámenes, reuniones, feriados) a un Google Calendar dedicado, manteniendo las acciones en Reminders, con identidad de eventos que sobrevive reschedules.

**Architecture:** Flag `is_event` ortogonal a `kind`. El classifier lo marca; el deduper se extiende para deduplicar eventos (no solo acciones) y producir Updates ante reschedules; un módulo nuevo `calendar_sync` (espejo de `reminders_sync`) crea/mueve/borra eventos en el calendario "Alfredo" vía `gws-personal`, con identidad por marcador `[alfredo:<id>]` + columna `calendar_event_id`.

**Tech Stack:** Python 3.14, sqlite3, pytest, `gws-personal calendar` (Google Calendar API CLI), `wacli`, `claude -p`.

## Global Constraints

- Toda CLI externa pasa por `alfredo.shell` (`run_cmd`/`run_wacli`); en tests se inyecta `run`. Nunca llamar gws/wacli/claude real en tests.
- `gws-personal` es el binario de la cuenta personal (`config.GWS_BIN`). Comandos calendar: `events insert|list|patch|delete --json <body> --params <urlparams>`, `calendarList list`, `calendars insert`.
- Eventos all-day: body `{"start":{"date":"YYYY-MM-DD"},"end":{"date":"<dia+1>"}}` (end exclusivo). Con hora: `{"start":{"dateTime":"YYYY-MM-DDTHH:MM:SS","timeZone":"America/Argentina/Buenos_Aires"},"end":{...}}`.
- TZ del proyecto: `America/Argentina/Buenos_Aires` (ya usado en `reminders_sync._BA_TZ`).
- Marcador de identidad: `[alfredo:<item_id>]` en la `description` del evento.
- Solo se sincronizan eventos con `due_date >= hoy`.
- El pipeline nunca aborta por fallo de Calendar (guard try/except como reminders).
- Commits frecuentes, conventional commits en español, con los trailers Co-Authored-By + Claude-Session.

---

### Task 1: Columnas nuevas en `items`

**Files:**
- Modify: `alfredo/db.py` (`_ITEM_COLUMNS`)
- Test: `tests/test_db.py`

**Interfaces:**
- Produces: columnas `is_event` (INTEGER 0/1), `calendar_event_id` (TEXT), `calendar_synced_at` (TEXT) en `items`, creadas idempotentemente por `db.init_db`.

- [ ] **Step 1: Write the failing test**

```python
def test_init_db_adds_calendar_columns(tmp_db):
    conn = db.connect(); db.init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"is_event", "calendar_event_id", "calendar_synced_at"} <= cols
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_db.py::test_init_db_adds_calendar_columns -v`
Expected: FAIL (columns missing).

- [ ] **Step 3: Implement — extend `_ITEM_COLUMNS` in `alfredo/db.py`**

```python
_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
    ("source_ts", "TEXT"),
    ("is_event", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_event_id", "TEXT"),
    ("calendar_synced_at", "TEXT"),
)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_db.py::test_init_db_adds_calendar_columns -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/db.py tests/test_db.py
git commit -m "feat(db): columnas is_event/calendar_event_id/calendar_synced_at"
```

---

### Task 2: Classifier marca `is_event`

**Files:**
- Modify: `alfredo/classifier.py` (`Verdict`, `_rows_to_verdicts`)
- Modify: `alfredo/classifier_prompt.md`
- Test: `tests/test_classifier.py`

**Interfaces:**
- Consumes: filas dict del classifier con clave opcional `is_event` (bool).
- Produces: `Verdict.is_event: bool` (default False).

- [ ] **Step 1: Write the failing test**

```python
def test_rows_to_verdicts_maps_is_event():
    from alfredo.classifier import _rows_to_verdicts
    rows = [
        {"ref": "A", "kind": "aviso", "title": "Examen", "due_date": "2026-06-25", "is_event": True},
        {"ref": "B", "kind": "accion", "title": "Pagar", "is_event": False},
    ]
    vs = {v.source_ref: v for v in _rows_to_verdicts(rows)}
    assert vs["A"].is_event is True
    assert vs["B"].is_event is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_classifier.py::test_rows_to_verdicts_maps_is_event -v`
Expected: FAIL (`Verdict` has no `is_event`).

- [ ] **Step 3: Implement**

En `alfredo/classifier.py`, agregar campo al dataclass `Verdict`:

```python
    urgency: str = "none"
    is_event: bool = False
```

En `_rows_to_verdicts`, dentro del `verdicts.append(Verdict(...))`, agregar:

```python
            urgency=urgency,
            is_event=bool(r.get("is_event")),
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_classifier.py::test_rows_to_verdicts_maps_is_event -v`
Expected: PASS.

- [ ] **Step 5: Update the prompt**

En `alfredo/classifier_prompt.md`, agregar a la especificación del JSON de salida (junto a los demás campos) una instrucción equivalente a:

```
- "is_event": true si el item es un acontecimiento con fecha (cumpleaños, examen/prueba,
  reunión, taller, acto, feriado, salida). Poné la fecha en "due_date" y la hora en
  "due_time" si la hay, y "location" si se menciona. Un cumple al que hay que asistir es
  is_event=true Y kind="accion" (dispara evento en calendario + recordatorio de la acción).
  Un examen es is_event=true, kind="aviso". Un pago/transferencia es is_event=false.
```

- [ ] **Step 6: Run full classifier tests**

Run: `python -m pytest tests/test_classifier.py -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add alfredo/classifier.py alfredo/classifier_prompt.md tests/test_classifier.py
git commit -m "feat(classifier): marcar is_event (eventos van al calendario)"
```

---

### Task 3: Persistir `is_event` + helpers de calendar id en store

**Files:**
- Modify: `alfredo/store.py` (`apply_verdicts`, nuevos helpers)
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `Verdict.is_event`.
- Produces: items con `is_event` persistido; `store.set_calendar_event_id(conn, item_id, ext_id)`, `store.mark_calendar_synced(conn, item_id)`, `store.clear_calendar_synced(conn, item_id)`.

- [ ] **Step 1: Write the failing test**

```python
def test_apply_verdicts_persists_is_event(tmp_db):
    conn = db.connect(); db.init_db(conn)
    cid = db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    from alfredo.sources.base import Candidate
    from alfredo.classifier import Verdict
    cand = Candidate.from_text(channel_kind="whatsapp", channel_ext_id="g@g.us",
        channel_name="X", source_ref="A", sender="x", ts="2026-06-25T00:00:00Z", text="Examen")
    v = Verdict(source_ref="A", kind="aviso", status="open", title="Examen",
                due_date="2026-06-25", is_event=True)
    store.apply_verdicts(conn, [cand], [v])
    row = conn.execute("SELECT is_event FROM items WHERE source_ref='A'").fetchone()
    assert row["is_event"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_store.py::test_apply_verdicts_persists_is_event -v`
Expected: FAIL (is_event no se inserta; queda en default 0).

- [ ] **Step 3: Implement — `apply_verdicts` inserta `is_event`**

En `alfredo/store.py`, en el INSERT de `apply_verdicts`, agregar la columna `is_event` a la lista de columnas y `int(v.is_event)` al final de los valores (junto a `cand.ts`). Ejemplo del cambio en la tupla de valores y columnas:

```python
        cur = conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time,
                location, amount, who, confidence, agent_question,
                source_ref, source_excerpt, urgency, source_ts, is_event)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO NOTHING""",
            (channel["id"], v.kind, v.status, v.title, v.detail, v.due_date,
             v.due_time, v.location, v.amount, v.who, v.confidence,
             v.agent_question, cand.source_ref, cand.excerpt, v.urgency, cand.ts,
             int(v.is_event)),
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_store.py::test_apply_verdicts_persists_is_event -v`
Expected: PASS.

- [ ] **Step 5: Write failing test for calendar id helpers**

```python
def test_calendar_id_helpers(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,source_ref,is_event) "
                 "VALUES (1,'aviso','open','E','A',1)")
    iid = conn.execute("SELECT id FROM items WHERE source_ref='A'").fetchone()["id"]
    store.set_calendar_event_id(conn, iid, "evt123")
    store.mark_calendar_synced(conn, iid)
    r = conn.execute("SELECT calendar_event_id, calendar_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert r["calendar_event_id"] == "evt123" and r["calendar_synced_at"] is not None
    store.clear_calendar_synced(conn, iid)
    r2 = conn.execute("SELECT calendar_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert r2["calendar_synced_at"] is None
```

- [ ] **Step 6: Run to verify it fails**

Run: `python -m pytest tests/test_store.py::test_calendar_id_helpers -v`
Expected: FAIL (helpers no existen).

- [ ] **Step 7: Implement helpers in `alfredo/store.py`**

```python
def set_calendar_event_id(conn, item_id, ext_id) -> None:
    conn.execute("UPDATE items SET calendar_event_id=?, updated_at=datetime('now') WHERE id=?",
                 (ext_id, item_id))
    conn.commit()


def mark_calendar_synced(conn, item_id) -> None:
    conn.execute("UPDATE items SET calendar_synced_at=datetime('now'), updated_at=datetime('now') "
                 "WHERE id=?", (item_id,))
    conn.commit()


def clear_calendar_synced(conn, item_id) -> None:
    conn.execute("UPDATE items SET calendar_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
                 (item_id,))
    conn.commit()
```

- [ ] **Step 8: Run to verify pass + full store tests**

Run: `python -m pytest tests/test_store.py -q`
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat(store): persistir is_event + helpers de calendar_event_id"
```

---

### Task 4: Deduper deduplica eventos (reschedules)

**Files:**
- Modify: `alfredo/deduper.py` (`resolve`)
- Test: `tests/test_deduper.py`

**Interfaces:**
- Consumes: `Verdict.is_event`.
- Produces: verdicts con `is_event` entran al matching semántico (no solo `kind=='accion'`); un reschedule del mismo evento produce un `Update`.

- [ ] **Step 1: Read current resolve**

Run: `sed -n '115,135p' alfredo/deduper.py`
Identificar la línea `new_items = [v for v in verdicts if v.kind != "accion"]` y el bucle que arma los candidatos a dedup (`to_match`/equivalente).

- [ ] **Step 2: Write the failing test**

```python
def test_resolve_dedups_event_reschedule(tmp_db, monkeypatch):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    # item-evento existente: cumple Sam 27/6
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event) "
                 "VALUES (1,'aviso','open','Cumple de Sam','2026-06-27','OLD',1)")
    from alfredo.classifier import Verdict
    # llega reschedule: mismo evento, nueva fecha
    v = Verdict(source_ref="NEW", kind="aviso", status="open",
                title="Cumple de Sam", due_date="2026-06-26", is_event=True)
    # stub del matcher LLM para que diga "es el mismo evento" (id del item viejo)
    monkeypatch.setattr(deduper, "_match_llm", lambda *a, **k: [{"new": "NEW", "match_id": 1}])
    res = deduper.resolve(conn, [_cand("NEW")], [v], run=lambda *a, **k: "")
    assert any(u.item_id == 1 and u.due_date == "2026-06-26" for u in res.updates)
    assert all(getattr(n, "source_ref", None) != "NEW" for n in res.new_items)
```

(El helper `_cand` y el nombre real del matcher/funciones —`_match_llm`, forma de `Update`— se ajustan a lo que exista en `deduper.py` tras el Step 1; mantené el espíritu: evento reschedule → `Update`, no `new_item`.)

- [ ] **Step 3: Run to verify it fails**

Run: `python -m pytest tests/test_deduper.py::test_resolve_dedups_event_reschedule -v`
Expected: FAIL (hoy los aviso/eventos pasan derecho a new_items; no hay Update).

- [ ] **Step 4: Implement**

En `resolve`, cambiar el filtro para que los eventos también entren al matching. Reemplazar:

```python
    new_items: list[Verdict] = [v for v in verdicts if v.kind != "accion"]
    ...
    # candidatos a dedup: antes solo kind=='accion'
```

por una condición que incluya eventos:

```python
    def _dedups(v):
        return v.kind == "accion" or v.is_event

    new_items: list[Verdict] = [v for v in verdicts if not _dedups(v)]
    to_match = [v for v in verdicts if _dedups(v)]
```

y usar `to_match` donde antes se filtraban las acciones. El matching contra items existentes debe traer también los items `is_event=1` abiertos del canal (ampliar el SELECT de "items abiertos" para incluir `kind='accion' OR is_event=1`). El prompt/criterio de match debe comparar por **identidad del evento (quién + qué), ignorando la fecha**, y NO mergear dos eventos distintos.

- [ ] **Step 5: Run to verify pass + full deduper tests**

Run: `python -m pytest tests/test_deduper.py -q`
Expected: PASS (incluidos los tests viejos de dedup de acciones).

- [ ] **Step 6: Commit**

```bash
git add alfredo/deduper.py tests/test_deduper.py
git commit -m "feat(deduper): deduplicar eventos para reschedules (no solo acciones)"
```

---

### Task 5: Helpers de formato de fecha de evento

**Files:**
- Create: `alfredo/calendar_sync.py`
- Test: `tests/test_calendar_sync.py`

**Interfaces:**
- Produces: `calendar_sync.event_body(title, due_date, due_time, location, detail, item_id) -> dict` que arma el body del evento (all-day vs timed) con el marcador `[alfredo:<id>]` en la description.

- [ ] **Step 1: Write the failing test**

```python
from alfredo import calendar_sync

def test_event_body_all_day_when_no_time():
    b = calendar_sync.event_body("Examen", "2026-06-25", None, None, "Naturales", 78)
    assert b["start"] == {"date": "2026-06-25"}
    assert b["end"] == {"date": "2026-06-26"}      # end exclusivo (día siguiente)
    assert "[alfredo:78]" in b["description"]
    assert b["summary"] == "Examen"

def test_event_body_timed_when_time_present():
    b = calendar_sync.event_body("Cumple", "2026-06-26", "13:30", "Altitude", "Sam", 85)
    assert b["start"]["dateTime"] == "2026-06-26T13:30:00"
    assert b["start"]["timeZone"] == "America/Argentina/Buenos_Aires"
    assert b["end"]["dateTime"] == "2026-06-26T14:30:00"   # +1h por defecto
    assert b["location"] == "Altitude"
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_calendar_sync.py -k event_body -v`
Expected: FAIL (módulo/función no existe).

- [ ] **Step 3: Implement `alfredo/calendar_sync.py`**

```python
"""Sincronización con Google Calendar (eventos), espejo de reminders_sync."""
from __future__ import annotations

from datetime import datetime, timedelta

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_TZ = "America/Argentina/Buenos_Aires"
_CAL_SUMMARY = "Alfredo"


def event_body(title, due_date, due_time, location, detail, item_id: int) -> dict:
    desc_parts = [p for p in [detail, f"[alfredo:{item_id}]"] if p]
    body: dict = {"summary": title, "description": "\n".join(desc_parts)}
    if location:
        body["location"] = location
    if due_time:
        start = f"{due_date}T{due_time}:00"
        end_dt = datetime.fromisoformat(start) + timedelta(hours=1)
        body["start"] = {"dateTime": start, "timeZone": _TZ}
        body["end"] = {"dateTime": end_dt.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": _TZ}
    else:
        nxt = (datetime.fromisoformat(due_date) + timedelta(days=1)).strftime("%Y-%m-%d")
        body["start"] = {"date": due_date}
        body["end"] = {"date": nxt}
    return body
```

- [ ] **Step 4: Run to verify it passes**

Run: `python -m pytest tests/test_calendar_sync.py -k event_body -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/calendar_sync.py tests/test_calendar_sync.py
git commit -m "feat(calendar): event_body (all-day vs con hora) con marcador"
```

---

### Task 6: `ensure_calendar` — calendario dedicado "Alfredo"

**Files:**
- Modify: `alfredo/calendar_sync.py`
- Test: `tests/test_calendar_sync.py`

**Interfaces:**
- Produces: `calendar_sync.ensure_calendar(*, run) -> str` (devuelve el calendarId; lo crea si no existe).

- [ ] **Step 1: Write the failing test**

```python
import json

def test_ensure_calendar_returns_existing():
    def run(args, **kw):
        if "calendarList" in args and "list" in args:
            return json.dumps({"items": [{"id": "cal_alfredo", "summary": "Alfredo"}]})
        raise AssertionError("no debe crear si ya existe")
    assert calendar_sync.ensure_calendar(run=run) == "cal_alfredo"

def test_ensure_calendar_creates_when_missing():
    calls = []
    def run(args, **kw):
        calls.append(args)
        if "calendarList" in args and "list" in args:
            return json.dumps({"items": [{"id": "other", "summary": "Trabajo"}]})
        if "calendars" in args and "insert" in args:
            return json.dumps({"id": "cal_new", "summary": "Alfredo"})
        return "{}"
    assert calendar_sync.ensure_calendar(run=run) == "cal_new"
    assert any("insert" in c for c in calls)
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_calendar_sync.py -k ensure_calendar -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

```python
import json


def _gws(args, *, run):
    return json.loads(run([config.GWS_BIN, "calendar", *args]))


def ensure_calendar(*, run: Runner = run_cmd) -> str:
    listing = _gws(["calendarList", "list", "--format", "json"], run=run)
    for c in (listing.get("items") or []):
        if c.get("summary") == _CAL_SUMMARY:
            return c["id"]
    created = _gws(["calendars", "insert", "--json", json.dumps({"summary": _CAL_SUMMARY}),
                    "--format", "json"], run=run)
    return created["id"]
```

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_calendar_sync.py -k ensure_calendar -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/calendar_sync.py tests/test_calendar_sync.py
git commit -m "feat(calendar): ensure_calendar (calendario dedicado Alfredo)"
```

---

### Task 7: `sync` — push / update / delete de eventos

**Files:**
- Modify: `alfredo/calendar_sync.py`
- Test: `tests/test_calendar_sync.py`

**Interfaces:**
- Consumes: `ensure_calendar`, `event_body`, `store.set_calendar_event_id`, `store.mark_calendar_synced`.
- Produces: `calendar_sync.sync(conn, *, run, now=None) -> dict` con `{"created","updated","deleted"}`.

- [ ] **Step 1: Write the failing test (push crea evento all-day y guarda id)**

```python
def test_sync_pushes_future_event(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="5to A", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event) "
                 "VALUES (1,'aviso','open','Prueba Naturales','2026-06-26','A',1)")
    sent = {}
    def run(args, **kw):
        if "calendarList" in args: return json.dumps({"items":[{"id":"cal","summary":"Alfredo"}]})
        if "events" in args and "list" in args: return json.dumps({"items": []})
        if "events" in args and "insert" in args:
            sent["body"] = json.loads(args[args.index("--json")+1])
            return json.dumps({"id": "evt1"})
        return "{}"
    from datetime import datetime, timezone
    res = calendar_sync.sync(conn, run=run, now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert res["created"] == 1
    assert sent["body"]["start"] == {"date": "2026-06-26"}
    row = conn.execute("SELECT calendar_event_id, calendar_synced_at FROM items WHERE source_ref='A'").fetchone()
    assert row["calendar_event_id"] == "evt1" and row["calendar_synced_at"] is not None
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_calendar_sync.py::test_sync_pushes_future_event -v`
Expected: FAIL (`sync` no existe).

- [ ] **Step 3: Implement `sync` (push)**

```python
import re
from alfredo import store

_MARKER = re.compile(r"\[alfredo:(\d+)\]")


def sync(conn, *, run: Runner = run_cmd, now=None) -> dict:
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    cal = ensure_calendar(run=run)
    created = updated = deleted = 0

    # Borrar eventos de items cancelados/mergeados.
    for row in conn.execute(
        "SELECT id, calendar_event_id FROM items "
        "WHERE calendar_event_id IS NOT NULL AND status IN ('dismissed','merged')"
    ).fetchall():
        _gws(["events", "delete",
              "--params", json.dumps({"calendarId": cal, "eventId": row["calendar_event_id"]})],
             run=run)
        store.set_calendar_event_id(conn, row["id"], None)
        deleted += 1

    # Push/update: eventos open, futuros, sin sincronizar.
    for row in conn.execute(
        "SELECT id, title, detail, due_date, due_time, location, calendar_event_id "
        "FROM items WHERE is_event=1 AND status='open' AND due_date >= ? "
        "AND calendar_synced_at IS NULL", (today,)
    ).fetchall():
        body = event_body(row["title"], row["due_date"], row["due_time"],
                          row["location"], row["detail"], row["id"])
        params = {"calendarId": cal}
        if row["calendar_event_id"]:
            params["eventId"] = row["calendar_event_id"]
            _gws(["events", "patch", "--json", json.dumps(body),
                  "--params", json.dumps(params), "--format", "json"], run=run)
            updated += 1
        else:
            ev = _gws(["events", "insert", "--json", json.dumps(body),
                       "--params", json.dumps(params), "--format", "json"], run=run)
            store.set_calendar_event_id(conn, row["id"], ev["id"])
            created += 1
        store.mark_calendar_synced(conn, row["id"])

    return {"created": created, "updated": updated, "deleted": deleted}
```

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_calendar_sync.py::test_sync_pushes_future_event -v`
Expected: PASS.

- [ ] **Step 5: Write failing test (update patchea el mismo evento)**

```python
def test_sync_patches_existing_event_on_reschedule(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event,"
                 "calendar_event_id,calendar_synced_at) "
                 "VALUES (1,'aviso','open','Cumple Sam','2026-06-26','A',1,'evtX',NULL)")
    seen = {}
    def run(args, **kw):
        if "calendarList" in args: return json.dumps({"items":[{"id":"cal","summary":"Alfredo"}]})
        if "events" in args and "patch" in args:
            seen["params"] = json.loads(args[args.index("--params")+1]); return json.dumps({"id":"evtX"})
        return "{}"
    from datetime import datetime, timezone
    res = calendar_sync.sync(conn, run=run, now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert res["updated"] == 1 and seen["params"]["eventId"] == "evtX"
```

- [ ] **Step 6: Run to verify pass (ya cubierto por la implementación)**

Run: `python -m pytest tests/test_calendar_sync.py -q`
Expected: PASS.

- [ ] **Step 7: Write failing test (delete en cancelación)**

```python
def test_sync_deletes_event_for_dismissed_item(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event,"
                 "calendar_event_id) VALUES (1,'aviso','dismissed','Cancelado','2026-06-30','A',1,'evtZ')")
    deleted = {}
    def run(args, **kw):
        if "calendarList" in args: return json.dumps({"items":[{"id":"cal","summary":"Alfredo"}]})
        if "events" in args and "delete" in args:
            deleted["params"]=json.loads(args[args.index("--params")+1]); return "{}"
        return "{}"
    from datetime import datetime, timezone
    res = calendar_sync.sync(conn, run=run, now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert res["deleted"] == 1 and deleted["params"]["eventId"] == "evtZ"
```

- [ ] **Step 8: Run full calendar_sync tests**

Run: `python -m pytest tests/test_calendar_sync.py -q`
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add alfredo/calendar_sync.py tests/test_calendar_sync.py
git commit -m "feat(calendar): sync push/update/delete de eventos con identidad"
```

---

### Task 8: Cablear en el pipeline + re-sync ante reschedule

**Files:**
- Modify: `alfredo/cli.py` (`run_pipeline`)
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `calendar_sync.sync`, `store.clear_calendar_synced`.
- Produces: el pipeline crea/actualiza eventos; un `Update` del deduper sobre un item-evento limpia `calendar_synced_at` para que se re-sincronice.

- [ ] **Step 1: Write the failing test**

```python
def test_run_pipeline_syncs_calendar_for_event(tmp_db, monkeypatch):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="5to A", tier="watch")
    from alfredo.sources.base import Candidate
    from alfredo.classifier import Verdict
    cand = Candidate.from_text(channel_kind="whatsapp", channel_ext_id="g@g.us",
        channel_name="5to A", source_ref="A", sender="x", ts="2026-06-26T00:00:00Z", text="Examen")
    monkeypatch.setattr(cli.discovery, "discover_whatsapp_channels", lambda conn, **kw: None)
    monkeypatch.setattr(cli.collector, "collect_new", lambda conn, **kw: [cand])
    monkeypatch.setattr(cli.media, "enrich", lambda cands, **kw: cands)
    monkeypatch.setattr(cli.classifier, "classify", lambda cands, **kw: [
        Verdict(source_ref="A", kind="aviso", status="open", title="Examen",
                due_date="2026-06-26", is_event=True)])
    monkeypatch.setattr(cli.reminders_sync, "sync", lambda conn, **kw: {"pushed":0,"done":0,"dismissed":0})
    captured = {}
    def fake_cal_sync(conn, **kw):
        captured["called"] = True
        return {"created": 1, "updated": 0, "deleted": 0}
    monkeypatch.setattr(cli.calendar_sync, "sync", fake_cal_sync)
    from datetime import datetime, timezone
    cli.run_pipeline(conn, run=lambda *a, **k: "{}", notify=False,
                     now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert captured.get("called")
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_cli.py::test_run_pipeline_syncs_calendar_for_event -v`
Expected: FAIL (`cli.calendar_sync` no existe / no se llama).

- [ ] **Step 3: Implement — importar y cablear en `alfredo/cli.py`**

Agregar el import:

```python
from alfredo import backfill, calendar_sync, classifier, collector, db, deduper, discovery, notifier, reminders_sync, store
```

En `run_pipeline`, tras aplicar los updates del deduper y antes de `advance_watermarks`, limpiar `calendar_synced_at` de los items-evento actualizados:

```python
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
        store.clear_calendar_synced(conn, u.item_id)   # reschedule → re-sync del evento
```

Y tras `reminders_sync.sync(...)`, agregar el sync de calendario con guard:

```python
    cal_res = {"created": 0, "updated": 0, "deleted": 0}
    try:
        cal_res = calendar_sync.sync(conn, run=run, now=now)
    except Exception as e:   # no abortar el pipeline si Calendar/permiso falla
        print(f"calendar_sync falló: {e}", file=sys.stderr)
```

Incluir `cal_res` en el dict de retorno: `"calendar": cal_res`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_cli.py::test_run_pipeline_syncs_calendar_for_event -v`
Expected: PASS.

- [ ] **Step 5: Run full suite**

Run: `python -m pytest -q`
Expected: PASS (toda la suite).

- [ ] **Step 6: Commit**

```bash
git add alfredo/cli.py tests/test_cli.py
git commit -m "feat(cli): cablear calendar_sync + re-sync de eventos ante reschedule"
```

---

### Task 9: Verificación en vivo (gws all-day vs timed) + smoke

**Files:** ninguno (verificación manual, no se commitea código).

**Interfaces:** confirma que los bodies de `event_body` son aceptados por la API real.

- [ ] **Step 1: Crear un evento all-day de prueba (real)**

Run:
```bash
gws-personal calendar events insert \
  --json '{"summary":"Alfredo TEST all-day","start":{"date":"2026-12-01"},"end":{"date":"2026-12-02"},"description":"[alfredo:0] test"}' \
  --params '{"calendarId":"primary"}' --format json
```
Expected: JSON con un `id`. Si la API rechaza el formato, ajustar `event_body` y sus tests.

- [ ] **Step 2: Crear un evento con hora de prueba (real)**

Run:
```bash
gws-personal calendar events insert \
  --json '{"summary":"Alfredo TEST timed","start":{"dateTime":"2026-12-01T13:30:00","timeZone":"America/Argentina/Buenos_Aires"},"end":{"dateTime":"2026-12-01T14:30:00","timeZone":"America/Argentina/Buenos_Aires"},"description":"[alfredo:0] test"}' \
  --params '{"calendarId":"primary"}' --format json
```
Expected: JSON con un `id`.

- [ ] **Step 3: Borrar los dos eventos de prueba**

Run: `gws-personal calendar events delete --params '{"calendarId":"primary","eventId":"<id>"}'` para cada uno.

- [ ] **Step 4: Smoke real del pipeline**

Run: `python -m alfredo run` y verificar en el calendario "Alfredo" que aparece el examen de Mia (item 78, 25/6 — si ya pasó, usar un evento futuro existente como Alex 26/6 / Sam 26/6). Confirmar que no se duplican al re-correr.

- [ ] **Step 5: Backfill de eventos existentes (one-time)**

Los items-evento ya existentes tienen `calendar_synced_at` NULL → el primer `alfredo run` tras el deploy los empuja al calendario automáticamente. Verificar el conteo en el output (`calendar={created:...}`) y que Sam (85/86) y Alex (141) aparezcan una sola vez.

---

## Self-Review

**Spec coverage:**
- Clasificación is_event → Task 2 ✓
- Modelo de datos (is_event/calendar_event_id/calendar_synced_at) → Task 1, 3 ✓
- Ruteo evento→Calendar / acción→Reminders / ambos → Task 7 (calendar) + reminders_sync existente; el "ambos" sale solo porque is_event y kind son ortogonales (item con is_event=1 y kind=accion dispara los dos syncs) ✓
- calendar_sync espejo de reminders_sync (calendario dedicado, marcador) → Task 6, 7 ✓
- Identidad / reschedules → Task 4 (dedup eventos) + Task 8 (clear_calendar_synced) + Task 7 (patch) ✓
- Cancelación → Task 7 (delete para dismissed/merged) ✓
- all-day vs timed → Task 5 + Task 9 (verificación real) ✓
- Evento pasado no se sincroniza → Task 7 (`due_date >= today`) ✓
- Pipeline no aborta por fallo de Calendar → Task 8 (try/except) ✓

**Placeholders:** Task 4 deja explícito que los nombres internos del deduper (`_match_llm`, forma de `Update`, helper `_cand`) se ajustan a lo que exista tras leer `deduper.py` (Step 1) — es la única parte que depende de código no mostrado acá, por eso el Step 1 es "leer y ubicar". El resto tiene código completo.

**Type consistency:** `event_body(title, due_date, due_time, location, detail, item_id)`, `ensure_calendar(*, run)->str`, `sync(conn,*,run,now)->dict`, `store.set_calendar_event_id/mark_calendar_synced/clear_calendar_synced(conn,item_id[,ext_id])`, `Verdict.is_event` — usados consistentemente entre tasks.

## Notas
- Reconcile inverso (evento borrado a mano en Calendar → item dismissed) queda **fuera** de este plan (futuro), igual que estaba planteado como opcional en el spec.
- El prompt del classifier (Task 2) es el punto más sensible a calidad; ajustar con ejemplos reales si marca mal is_event.
