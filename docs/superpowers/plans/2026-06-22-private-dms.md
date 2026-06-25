# Action items from 1:1 private messages (Phase 5) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Capture action items from whitelisted contacts' private WhatsApp DMs, using Ramiro's acknowledgement as a signal, without turning every request into a task.

**Architecture:** `discovery` now registers DMs (`kind=='dm'`) whose contact matches a whitelist from the local toml → tier `watch`. The collector includes Ramiro's `FromMe` messages as context in DMs. The classifier receives a `people_map` (relationships) and conservative rules for DMs. Everything else in the pipeline (dedup, reminders, notes with time) is reused as-is.

**Tech Stack:** Python 3.14 stdlib-only at runtime (json, sqlite3), pytest dev-only. wacli behind the injectable `Runner`.

## Global Constraints

- Stdlib-only at runtime; pytest only in dev. Run with `.venv/bin/python -m pytest`.
- NO family PII in versioned files. The whitelist (`private_contacts`) and the `people_map` (names of contacts/kids/relationships) live ONLY in `~/.alfredo/alfredo.local.toml`. Tests 100% synthetic (`111@s.whatsapp.net`, `333@g.us`, "Contacto Uno Pilates", "Grupo Y").
- Conservative in DMs: only whitelisted ones are collected; the classifier marks noise for vague/contextless requests. Better to miss a fuzzy request than to create a spurious task.
- DM vs group is distinguished by the jid suffix: DM `@s.whatsapp.net`, group `@g.us`.
- wacli ALWAYS behind the injectable `run` (testable with fakes).
- Subagents: stage explicit files in each commit (NEVER `git add -A`).

---

## File Structure

- **Modify** `alfredo/config.py` — `private_contacts()`, `people_map()`.
- **Modify** `alfredo/discovery.py` — register whitelisted DMs (tier `watch`).
- **Modify** `alfredo/sources/whatsapp.py` — include `FromMe` as context in DMs.
- **Modify** `alfredo/classifier.py` — inject `{{PEOPLE_MAP}}`.
- **Modify** `alfredo/classifier_prompt.md` — `{{PEOPLE_MAP}}` placeholder + DMs section.
- **Modify tests**: `tests/test_config.py`, `tests/test_discovery.py`, `tests/test_whatsapp_source.py`, `tests/test_classifier.py`.

---

## Task 1: config — `private_contacts` + `people_map`

**Files:**
- Modify: `alfredo/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `config.private_contacts() -> list[str]` — name fragments from the whitelist (default `[]`).
  - `config.people_map() -> str` — relationship context for the classifier (default `""`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_config.py`, add:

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
Expected: FAIL (`private_contacts`/`people_map` don't exist → AttributeError).

- [ ] **Step 3: Implement in `alfredo/config.py`**

Add at the end (alongside `family_map`/`seed_channel_defs`):

```python
def private_contacts() -> list[str]:
    """Whitelist of contact names whose private DMs are collected."""
    return load_local().get("private_contacts", [])


def people_map() -> str:
    """Relationship map (school people, etc.) injected into the classifier."""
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

## Task 2: discovery — register whitelisted DMs

**Files:**
- Modify: `alfredo/discovery.py`
- Test: `tests/test_discovery.py`

**Interfaces:**
- Consumes: `config.private_contacts()` (Task 1); `db.get_channel_by_ext`/`upsert_channel`.
- Produces: `discover_whatsapp_channels` now registers whitelisted DMs as tier `watch`; groups as `candidate` (unchanged); non-whitelisted DMs and broadcasts are ignored.

- [ ] **Step 1: Write the failing test**

In `tests/test_discovery.py`, add (the file already imports `json`, `config`, `db`, `discovery` — if any is missing, add it):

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
    assert rows.get("111@s.whatsapp.net") == "watch"   # whitelisted DM → collected
    assert "222@s.whatsapp.net" not in rows            # non-whitelisted DM → not registered
    assert rows.get("333@g.us") == "candidate"         # group (unchanged)
    assert "444@broadcast" not in rows                 # broadcast ignored
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_discovery.py::test_discover_whitelisted_dm_as_watch -v`
Expected: FAIL (today DMs are skipped → none is registered; `111@s.whatsapp.net` absent).

- [ ] **Step 3: Implement in `alfredo/discovery.py`**

Replace the body of `discover_whatsapp_channels` with:

```python
def _name_whitelisted(name, whitelist: list[str]) -> bool:
    return bool(name) and any(w in name.lower() for w in whitelist)


def discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 200) -> list[str]:
    payload = json.loads(run([config.WACLI_BIN, "chats", "list", "--json", "--limit", str(limit)]))
    whitelist = [w.lower() for w in config.private_contacts()]
    nuevos: list[str] = []
    for chat in (payload.get("data") or []):  # data may come back null
        kind = chat.get("kind")
        ext_id = chat.get("jid")
        if not ext_id or db.get_channel_by_ext(conn, ext_id) is not None:
            continue
        if kind == "group":
            tier = "candidate"
        elif kind == "dm" and _name_whitelisted(chat.get("name"), whitelist):
            tier = "watch"   # DM from a known contact → collect right away
        else:
            continue          # non-whitelisted DM / broadcast → ignore
        db.upsert_channel(conn, kind="whatsapp", ext_id=ext_id,
                          name=chat.get("name") or ext_id, tier=tier)
        nuevos.append(ext_id)
    return nuevos
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_discovery.py -v`
Expected: PASS (new + existing; the existing groups test stays green because groups keep tier `candidate`).

- [ ] **Step 5: Commit**

```bash
git add alfredo/discovery.py tests/test_discovery.py
git commit -m "feat(discovery): register whitelisted DMs as tier watch"
```

---

## Task 3: collector — include Ramiro's context (FromMe) in DMs

**Files:**
- Modify: `alfredo/sources/whatsapp.py:30-44` (loop of `collect_whatsapp`)
- Test: `tests/test_whatsapp_source.py`

**Interfaces:**
- Produces: `collect_whatsapp` includes the `FromMe` messages as candidates (sender `"Ramiro (vos)"`) when the chat is a DM (`ext_id` ends in `@s.whatsapp.net`); in groups it still ignores them. `Revoked` always ignored.

- [ ] **Step 1: Write the failing tests**

In `tests/test_whatsapp_source.py`, add (the file already imports `json`):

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
    assert set(by) == {"A", "B"}            # Revoked C excluded; FromMe B included (it's a DM)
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
    assert {c.source_ref for c in cands} == {"A"}   # FromMe B excluded in a group
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_whatsapp_source.py -k "from_me" -v`
Expected: FAIL in `test_collect_dm_includes_from_me_context` (today `FromMe` is always ignored → B absent, sender not set).

- [ ] **Step 3: Implement in `alfredo/sources/whatsapp.py`**

Replace the loop of `collect_whatsapp` (lines 29-44, from `out: list[Candidate] = []` to the loop's `return out`) with:

```python
    is_dm = ext_id.endswith("@s.whatsapp.net")
    out: list[Candidate] = []
    for m in messages:
        if m.get("Revoked"):
            continue
        from_me = m.get("FromMe")
        if from_me and not is_dm:
            continue   # in groups we ignore our own; in DMs we use it as ack context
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
Expected: PASS (new + existing; the existing ones use `@g.us` jids → group behavior unchanged).

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/whatsapp.py tests/test_whatsapp_source.py
git commit -m "feat(collector): include own messages (FromMe) as context in DMs"
```

---

## Task 4: classifier — `{{PEOPLE_MAP}}` + DM rules in the prompt

**Files:**
- Modify: `alfredo/classifier.py:51-55` (`build_prompt`)
- Modify: `alfredo/classifier_prompt.md`
- Test: `tests/test_classifier.py`

**Interfaces:**
- Consumes: `config.people_map()` (Task 1).
- Produces: `build_prompt` replaces `{{PEOPLE_MAP}}` with `config.people_map()`; the prompt includes the private messages section.

- [ ] **Step 1: Write the failing test**

In `tests/test_classifier.py`, add (it already has the `_cand` helper):

```python
def test_build_prompt_injects_people_map(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "people_map", lambda: "Contacto Uno = mamá de Chica Uno")
    prompt = classifier.build_prompt([_cand("M1", "hola")], today="2026-06-21", dismissed_hints=[])
    assert "Contacto Uno = mamá de Chica Uno" in prompt
    assert "{{PEOPLE_MAP}}" not in prompt   # placeholder resolved
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_classifier.py::test_build_prompt_injects_people_map -v`
Expected: FAIL (people_map isn't injected; the placeholder-absence assert fails because the prompt doesn't yet have `{{PEOPLE_MAP}}` or it isn't replaced).

- [ ] **Step 3: Inject `{{PEOPLE_MAP}}` in `alfredo/classifier.py`**

In `build_prompt`, add the `{{PEOPLE_MAP}}` `.replace` (alongside the others). The return becomes:

```python
    return (_PROMPT.read_text()
            .replace("{{TODAY}}", today)
            .replace("{{FAMILY_MAP}}", config.family_map())
            .replace("{{PEOPLE_MAP}}", config.people_map())
            .replace("{{DISMISSED}}", dismissed)
            .replace("{{MESSAGES}}", "\n".join(lines)))
```

- [ ] **Step 4: Add the placeholder + DM section to `alfredo/classifier_prompt.md`**

After the `{{FAMILY_MAP}}` block (the lines "Mapa familiar (para saber a quién aplica):\n{{FAMILY_MAP}}"), add (this is literal Spanish prompt content for the personal track — kept in Spanish by design):

```markdown

Mapa de gente conocida (contactos del colegio, etc. — para entender DMs privados):
{{PEOPLE_MAP}}

Mensajes privados (1:1, canal con un solo contacto): aplicá un criterio MÁS estricto.
- Extraé "action" SOLO si es un pedido concreto y familiar: pagar (arancel/cuota/seña), llevar o buscar
  a un chico, confirmar asistencia, mandar algo puntual, completar un trámite.
- Pedido vago, social ("juntémonos", "cómo andás") o que no implica una acción concreta de Ramiro → "noise".
- Los mensajes de "Ramiro (vos)" son CONTEXTO, no fuente de acción: si Ramiro ya se comprometió
  ("hoy te paso", "dale, paso a buscar", "te confirmo"), es señal fuerte de que el pedido es un action real.
  NUNCA devuelvas un objeto cuyo `ref` sea un mensaje de "Ramiro (vos)"; atribuí la action al mensaje del contacto.
- "mamá/papá de X" y los nombres del mapa de gente conocida indican contexto del colegio (relevante).
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -v`
Expected: PASS (new + existing; `test_build_prompt_injects_context` stays green).

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (all: Phase 5 + the existing ones).

- [ ] **Step 7: Commit**

```bash
git add alfredo/classifier.py alfredo/classifier_prompt.md tests/test_classifier.py
git commit -m "feat(classifier): people_map + conservative rules for private DMs"
```

---

## Self-Review

**1. Spec coverage** (`docs/superpowers/specs/2026-06-22-private-dms-design.md`):

| Spec | Task |
|------|------|
| §3.1 `config.private_contacts` / `people_map` | Task 1 |
| §3.2 discovery registers whitelisted DMs (watch) | Task 2 |
| §3.3 collector includes FromMe as context in DMs | Task 3 |
| §3.4 classifier `{{PEOPLE_MAP}}` + DM rules | Task 4 |
| §3.5 flow/backfill (reuses run_pipeline; unchanged) | n/a (manual post-merge backfill) |
| §5 testing | Tasks 1-4 |

No code gaps. The backfill is operational (populate toml + `alfredo run`), requires no new code.

**2. Placeholder scan:** no TODO/TBD; code complete and inline.

**3. Type consistency:** `private_contacts() -> list[str]` and `people_map() -> str` (Task 1) used by discovery (Task 2) and the classifier (Task 4). `_name_whitelisted(name, whitelist)` internal to discovery. `is_dm` internal to the collector. `{{PEOPLE_MAP}}` placeholder added to the prompt (Task 4) and replaced in build_prompt (Task 4) — consistent. Stable signatures.

**Closeout (post-merge, manual):** populate `private_contacts` (school contact names) and `people_map` (relationships) in `~/.alfredo/alfredo.local.toml`, then `alfredo run` to discover+collect+classify the whitelisted DMs from the last 30 days. The controller can propose a candidate whitelist by looking at the names of the real DMs and Ramiro's examples (Contacto Uno, Contacto Dos, etc.), so Ramiro can confirm/edit.
