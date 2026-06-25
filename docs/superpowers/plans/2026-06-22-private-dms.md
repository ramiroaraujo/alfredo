# Action items de mensajes privados 1:1 (Fase 5) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Capturar action items de DMs privados de WhatsApp de contactos whitelisted, usando el acknowledgement de Ramiro como señal, sin convertir cualquier pedido en task.

**Architecture:** `discovery` ahora registra DMs (`kind=='dm'`) cuyo contacto matchea una whitelist del toml local → tier `watch`. El collector incluye los mensajes `FromMe` de Ramiro como contexto en DMs. El classifier recibe un `people_map` (relaciones) y reglas conservadoras para DMs. Todo lo demás del pipeline (dedup, reminders, notas con hora) se reusa tal cual.

**Tech Stack:** Python 3.14 stdlib-only en runtime (json, sqlite3), pytest dev-only. wacli detrás del `Runner` inyectable.

## Global Constraints

- Stdlib-only en runtime; pytest solo en dev. Correr con `.venv/bin/python -m pytest`.
- NO PII familiar en archivos versionados. La whitelist (`private_contacts`) y el `people_map` (nombres de contactos/hijos/relaciones) viven SOLO en `~/.alfredo/alfredo.local.toml`. Tests 100% sintéticos (`111@s.whatsapp.net`, `333@g.us`, "Contacto Uno Pilates", "Grupo Y").
- Conservador en DMs: solo se recolectan los whitelisted; el classifier marca ruido ante pedidos vagos/sin contexto. Mejor perder un pedido difuso que crear un task espurio.
- DM vs grupo se distingue por el sufijo del jid: DM `@s.whatsapp.net`, grupo `@g.us`.
- wacli SIEMPRE detrás del `run` inyectable (testeable con fakes).
- Subagentes: stagear archivos explícitos en cada commit (NUNCA `git add -A`).

---

## File Structure

- **Modify** `alfredo/config.py` — `private_contacts()`, `people_map()`.
- **Modify** `alfredo/discovery.py` — registrar DMs whitelisted (tier `watch`).
- **Modify** `alfredo/sources/whatsapp.py` — incluir `FromMe` como contexto en DMs.
- **Modify** `alfredo/classifier.py` — inyectar `{{PEOPLE_MAP}}`.
- **Modify** `alfredo/classifier_prompt.md` — placeholder `{{PEOPLE_MAP}}` + sección de DMs.
- **Modify tests**: `tests/test_config.py`, `tests/test_discovery.py`, `tests/test_whatsapp_source.py`, `tests/test_classifier.py`.

---

## Task 1: config — `private_contacts` + `people_map`

**Files:**
- Modify: `alfredo/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `config.private_contacts() -> list[str]` — fragmentos de nombre de la whitelist (default `[]`).
  - `config.people_map() -> str` — contexto de relaciones para el classifier (default `""`).

- [ ] **Step 1: Write the failing tests**

En `tests/test_config.py`, agregar:

```python
def test_private_contacts_default(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.private_contacts() == []


def test_private_contacts_override(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {"private_contacts": ["Contacto Uno", "Contacto Dos"]})
    assert config.private_contacts() == ["Contacto Uno", "Contacto Dos"]


def test_people_map_default_and_override(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.people_map() == ""
    monkeypatch.setattr(config, "load_local", lambda: {"people_map": "Contacto Uno = mamá de Chica Uno"})
    assert config.people_map() == "Contacto Uno = mamá de Chica Uno"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_config.py -k "private_contacts or people_map" -v`
Expected: FAIL (`private_contacts`/`people_map` no existen → AttributeError).

- [ ] **Step 3: Implement in `alfredo/config.py`**

Agregar al final (junto a `family_map`/`seed_channel_defs`):

```python
def private_contacts() -> list[str]:
    """Whitelist de nombres de contactos cuyos DMs privados se recolectan."""
    return load_local().get("private_contacts", [])


def people_map() -> str:
    """Mapa de relaciones (gente del colegio, etc.) inyectado al classifier."""
    return load_local().get("people_map", "")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/config.py tests/test_config.py
git commit -m "feat(config): private_contacts (whitelist DMs) + people_map"
```

---

## Task 2: discovery — registrar DMs whitelisted

**Files:**
- Modify: `alfredo/discovery.py`
- Test: `tests/test_discovery.py`

**Interfaces:**
- Consumes: `config.private_contacts()` (Task 1); `db.get_channel_by_ext`/`upsert_channel`.
- Produces: `discover_whatsapp_channels` ahora registra DMs whitelisted como tier `watch`; grupos como `candidate` (sin cambios); DMs no-whitelisted y broadcasts se ignoran.

- [ ] **Step 1: Write the failing test**

En `tests/test_discovery.py`, agregar (el archivo ya importa `json`, `config`, `db`, `discovery` — si falta alguno, agregalo):

```python
def test_discover_whitelisted_dm_as_watch(tmp_db, monkeypatch):
    from alfredo import config, db, discovery
    monkeypatch.setattr(config, "private_contacts", lambda: ["contacto uno"])
    conn = db.connect()
    db.init_db(conn)
    chats = {"data": [
        {"jid": "111@s.whatsapp.net", "kind": "dm", "name": "Contacto Uno Pilates"},
        {"jid": "222@s.whatsapp.net", "kind": "dm", "name": "Plomero"},
        {"jid": "333@g.us", "kind": "group", "name": "Grupo Y"},
        {"jid": "444@broadcast", "kind": "broadcast", "name": "Bcast"},
    ]}

    def run(args, **kw):
        return json.dumps(chats)

    discovery.discover_whatsapp_channels(conn, run=run)
    rows = {r["ext_id"]: r["tier"]
            for r in conn.execute("SELECT ext_id, tier FROM channels").fetchall()}
    assert rows.get("111@s.whatsapp.net") == "watch"   # DM whitelisted → recolectado
    assert "222@s.whatsapp.net" not in rows            # DM no-whitelisted → no registrado
    assert rows.get("333@g.us") == "candidate"         # grupo (sin cambios)
    assert "444@broadcast" not in rows                 # broadcast ignorado
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_discovery.py::test_discover_whitelisted_dm_as_watch -v`
Expected: FAIL (hoy los DMs se saltan → ninguno se registra; `111@s.whatsapp.net` ausente).

- [ ] **Step 3: Implement in `alfredo/discovery.py`**

Reemplazar el cuerpo de `discover_whatsapp_channels` por:

```python
def _name_whitelisted(name, whitelist: list[str]) -> bool:
    return bool(name) and any(w in name.lower() for w in whitelist)


def discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 200) -> list[str]:
    payload = json.loads(run([config.WACLI_BIN, "chats", "list", "--json", "--limit", str(limit)]))
    whitelist = [w.lower() for w in config.private_contacts()]
    nuevos: list[str] = []
    for chat in (payload.get("data") or []):  # data puede venir null
        kind = chat.get("kind")
        ext_id = chat.get("jid")
        if not ext_id or db.get_channel_by_ext(conn, ext_id) is not None:
            continue
        if kind == "group":
            tier = "candidate"
        elif kind == "dm" and _name_whitelisted(chat.get("name"), whitelist):
            tier = "watch"   # DM de contacto conocido → recolectar ya
        else:
            continue          # DM no-whitelisted / broadcast → ignorar
        db.upsert_channel(conn, kind="whatsapp", ext_id=ext_id,
                          name=chat.get("name") or ext_id, tier=tier)
        nuevos.append(ext_id)
    return nuevos
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_discovery.py -v`
Expected: PASS (nuevo + existentes; el test existente de grupos sigue verde porque los grupos mantienen tier `candidate`).

- [ ] **Step 5: Commit**

```bash
git add alfredo/discovery.py tests/test_discovery.py
git commit -m "feat(discovery): registrar DMs whitelisted como tier watch"
```

---

## Task 3: collector — incluir el contexto de Ramiro (FromMe) en DMs

**Files:**
- Modify: `alfredo/sources/whatsapp.py:30-44` (loop de `collect_whatsapp`)
- Test: `tests/test_whatsapp_source.py`

**Interfaces:**
- Produces: `collect_whatsapp` incluye los mensajes `FromMe` como candidatos (sender `"Ramiro (vos)"`) cuando el chat es un DM (`ext_id` termina en `@s.whatsapp.net`); en grupos los sigue ignorando. `Revoked` ignorado siempre.

- [ ] **Step 1: Write the failing tests**

En `tests/test_whatsapp_source.py`, agregar (el archivo ya importa `json`):

```python
def test_collect_dm_includes_from_me_context():
    from alfredo.sources import whatsapp
    msgs = {"data": {"messages": [
        {"MsgID": "A", "FromMe": False, "SenderName": "Contacto Uno",
         "Timestamp": "2026-06-20T10:00:00Z", "Text": "el arancel de pilates de Chico Uno?"},
        {"MsgID": "B", "FromMe": True,
         "Timestamp": "2026-06-20T10:05:00Z", "Text": "hoy te paso, 63?"},
        {"MsgID": "C", "FromMe": False, "Revoked": True,
         "Timestamp": "2026-06-20T10:06:00Z", "Text": "borrado"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("111@s.whatsapp.net", "Contacto Uno", after=None, run=run)
    by = {c.source_ref: c for c in cands}
    assert set(by) == {"A", "B"}            # Revoked C excluido; FromMe B incluido (es DM)
    assert by["B"].sender == "Ramiro (vos)"
    assert by["A"].sender == "Contacto Uno"


def test_collect_group_skips_from_me():
    from alfredo.sources import whatsapp
    msgs = {"data": {"messages": [
        {"MsgID": "A", "FromMe": False, "SenderName": "X",
         "Timestamp": "2026-06-20T10:00:00Z", "Text": "hola"},
        {"MsgID": "B", "FromMe": True,
         "Timestamp": "2026-06-20T10:05:00Z", "Text": "mi mensaje"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("333@g.us", "Grupo", after=None, run=run)
    assert {c.source_ref for c in cands} == {"A"}   # FromMe B excluido en grupo
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_whatsapp_source.py -k "from_me" -v`
Expected: FAIL en `test_collect_dm_includes_from_me_context` (hoy `FromMe` se ignora siempre → B ausente, sender no seteado).

- [ ] **Step 3: Implement in `alfredo/sources/whatsapp.py`**

Reemplazar el loop de `collect_whatsapp` (líneas 29-44, desde `out: list[Candidate] = []` hasta el `return out` del loop) por:

```python
    is_dm = ext_id.endswith("@s.whatsapp.net")
    out: list[Candidate] = []
    for m in messages:
        if m.get("Revoked"):
            continue
        from_me = m.get("FromMe")
        if from_me and not is_dm:
            continue   # en grupos ignoramos lo propio; en DMs lo usamos como contexto de ack
        text = (m.get("DisplayText") or m.get("Text") or "").strip()
        if not text:
            continue
        sender = "Ramiro (vos)" if from_me else (m.get("SenderName") or m.get("SenderJID") or "?")
        out.append(Candidate.from_text(
            channel_kind="whatsapp",
            channel_ext_id=ext_id,
            channel_name=name,
            source_ref=m["MsgID"],
            sender=sender,
            ts=m["Timestamp"],
            text=text,
        ))
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_whatsapp_source.py -v`
Expected: PASS (nuevos + existentes; los existentes usan jids `@g.us` → comportamiento de grupo sin cambios).

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/whatsapp.py tests/test_whatsapp_source.py
git commit -m "feat(collector): incluir mensajes propios (FromMe) como contexto en DMs"
```

---

## Task 4: classifier — `{{PEOPLE_MAP}}` + reglas de DMs en el prompt

**Files:**
- Modify: `alfredo/classifier.py:51-55` (`build_prompt`)
- Modify: `alfredo/classifier_prompt.md`
- Test: `tests/test_classifier.py`

**Interfaces:**
- Consumes: `config.people_map()` (Task 1).
- Produces: `build_prompt` reemplaza `{{PEOPLE_MAP}}` con `config.people_map()`; el prompt incluye la sección de mensajes privados.

- [ ] **Step 1: Write the failing test**

En `tests/test_classifier.py`, agregar (ya tiene el helper `_cand`):

```python
def test_build_prompt_injects_people_map(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "people_map", lambda: "Contacto Uno = mamá de Chica Uno")
    prompt = classifier.build_prompt([_cand("M1", "hola")], today="2026-06-21", dismissed_hints=[])
    assert "Contacto Uno = mamá de Chica Uno" in prompt
    assert "{{PEOPLE_MAP}}" not in prompt   # placeholder resuelto
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_classifier.py::test_build_prompt_injects_people_map -v`
Expected: FAIL (no se inyecta people_map; el assert de ausencia del placeholder falla porque el prompt aún no tiene `{{PEOPLE_MAP}}` o no se reemplaza).

- [ ] **Step 3: Inject `{{PEOPLE_MAP}}` in `alfredo/classifier.py`**

En `build_prompt`, agregar el `.replace` de `{{PEOPLE_MAP}}` (junto a los otros). El return queda:

```python
    return (_PROMPT.read_text()
            .replace("{{TODAY}}", today)
            .replace("{{FAMILY_MAP}}", config.family_map())
            .replace("{{PEOPLE_MAP}}", config.people_map())
            .replace("{{DISMISSED}}", dismissed)
            .replace("{{MESSAGES}}", "\n".join(lines)))
```

- [ ] **Step 4: Add the placeholder + DM section to `alfredo/classifier_prompt.md`**

Después del bloque de `{{FAMILY_MAP}}` (las líneas "Mapa familiar (para saber a quién aplica):\n{{FAMILY_MAP}}"), agregar:

```markdown

Mapa de gente conocida (contactos del colegio, etc. — para entender DMs privados):
{{PEOPLE_MAP}}

Mensajes privados (1:1, canal con un solo contacto): aplicá un criterio MÁS estricto.
- Extraé "accion" SOLO si es un pedido concreto y familiar: pagar (arancel/cuota/seña), llevar o buscar
  a un chico, confirmar asistencia, mandar algo puntual, completar un trámite.
- Pedido vago, social ("juntémonos", "cómo andás") o que no implica una acción concreta de Ramiro → "ruido".
- Los mensajes de "Ramiro (vos)" son CONTEXTO, no fuente de acción: si Ramiro ya se comprometió
  ("hoy te paso", "dale, paso a buscar", "te confirmo"), es señal fuerte de que el pedido es un accion real.
  NUNCA devuelvas un objeto cuyo `ref` sea un mensaje de "Ramiro (vos)"; atribuí la accion al mensaje del contacto.
- "mamá/papá de X" y los nombres del mapa de gente conocida indican contexto del colegio (relevante).
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -v`
Expected: PASS (nuevo + existentes; `test_build_prompt_injects_context` sigue verde).

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (todos: Fase 5 + los existentes).

- [ ] **Step 7: Commit**

```bash
git add alfredo/classifier.py alfredo/classifier_prompt.md tests/test_classifier.py
git commit -m "feat(classifier): people_map + reglas conservadoras para DMs privados"
```

---

## Self-Review

**1. Spec coverage** (`docs/superpowers/specs/2026-06-22-private-dms-design.md`):

| Spec | Task |
|------|------|
| §3.1 `config.private_contacts` / `people_map` | Task 1 |
| §3.2 discovery registra DMs whitelisted (watch) | Task 2 |
| §3.3 collector incluye FromMe como contexto en DMs | Task 3 |
| §3.4 classifier `{{PEOPLE_MAP}}` + reglas DMs | Task 4 |
| §3.5 flujo/backfill (reusa run_pipeline; sin cambios) | n/a (backfill manual post-merge) |
| §5 testing | Tasks 1-4 |

Sin gaps de código. El backfill es operativo (poblar toml + `alfredo run`), no requiere código nuevo.

**2. Placeholder scan:** sin TODO/TBD; código completo e inline.

**3. Type consistency:** `private_contacts() -> list[str]` y `people_map() -> str` (Task 1) usados por discovery (Task 2) y classifier (Task 4). `_name_whitelisted(name, whitelist)` interno a discovery. `is_dm` interno al collector. `{{PEOPLE_MAP}}` placeholder agregado al prompt (Task 4) y reemplazado en build_prompt (Task 4) — consistente. Firmas estables.

**Closeout (post-merge, manual):** poblar `private_contacts` (nombres de contactos del colegio) y `people_map` (relaciones) en `~/.alfredo/alfredo.local.toml`, después `alfredo run` para descubrir+recolectar+clasificar los DMs whitelisted de los últimos 30 días. El controller puede proponer una whitelist candidata mirando los nombres de los DMs reales y los ejemplos de Ramiro (Contacto Uno, Contacto Dos, etc.), para que Ramiro confirme/edite.
