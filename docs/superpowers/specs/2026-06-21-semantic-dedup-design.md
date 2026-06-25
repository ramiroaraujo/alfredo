# Alfredo — Dedup semántico (Fase 3) — Diseño

> Colapsar múltiples mensajes sobre la misma acción en **un solo** item/reminder. Hoy el classifier
> hace un item por mensaje y, con el chunking, un hilo (ej. el kiosco de 7mo) genera varios items
> duplicados. Resuelve el "dedup por similaridad de título" que el handoff anticipó y el MVP difirió.
> Fecha: 2026-06-21. Decisiones de sesión de brainstorming.

## 1. Problema

El classifier emite un item por mensaje y clasifica en chunks de 50, así que mensajes del mismo hilo caen
en chunks distintos y cada uno crea su item. Resultado real (corrida del 21/06): 3 clusters duplicados en
la lista "Alfredo" de Reminders:
- Kiosco 7mo: 4 items (anotarse / anotar Leo / hay lugar…) → debería ser 1.
- Colonia Beltrán: 2 items (decidir inscripción / confirmar asistencia) → 1.
- Votar regalo Osos: 3 items (votar / un voto por familia / faltan votos) → 1.

El dedup actual es solo exacto por `(channel_id, source_ref)` (mismo mensaje). Falta dedup **semántico**
(misma acción, distinto texto).

## 2. Decisiones (locked)

| # | Decisión | Elección |
|---|----------|----------|
| Resultado del merge | qué es el item único | **Mergear: 1 item con lo mejor** (título más específico, fecha si algún mensaje la trae, urgencia más alta, detalle consolidado). |
| Entre corridas | mensajes nuevos sobre acción ya abierta | **Actualizar el existente** (refresca campos + re-sincroniza su reminder). |
| Retroactivo | dupes que ya existen | **Limpiarlos también**, vía comando `alfredo dedupe` (one-time). |
| Mecanismo | cómo se detecta | **Paso de dedup con LLM** (entiende equivalencia semántica + consolida campos). |
| Alcance | qué se compara | **Por canal**, solo items `kind='accion'`. (Avisos = FYI, extensible a futuro.) |
| Seguridad | regla de oro | **Conservador**: ante la duda, NO mergea (mejor un dup que perder una acción distinta). Nunca mergea entre `kind` distintos. |
| Cadencia | cuándo corre | Dedup nuevo-vs-existente: **automático en `run`**. Re-dedup full de existentes: **comando `alfredo dedupe`** (no en cada run, para no pagar de más). |

## 3. Arquitectura

### 3.1 Módulo `alfredo/deduper.py`

Hace el juicio semántico vía LLM (`claude -p`, mismo patrón que el classifier: detrás del `run`
inyectable, `strip_anthropic_key=True`, parseo de envelope). Dos funciones públicas:

- `resolve(conn, verdicts, *, run) -> ResolveResult` — dedup **por corrida**. Agrupa los `Verdict` de
  `kind='accion'` por canal; para cada canal con candidatos nuevos, junta los nuevos + los items `open`
  `accion` existentes de ese canal y hace 1 llamada LLM de clustering. Devuelve:
  - `new_items: list[Verdict]` — un Verdict consolidado por cluster nuevo (campos = lo mejor del cluster; `source_ref` = el del mensaje representativo del cluster).
  - `updates: list[Update]` — `{item_id, title, detail, due_date, due_time, urgency}` para items existentes que un mensaje nuevo refresca.
  - Los `Verdict` que no son `accion` (aviso/dudoso) pasan derecho, sin tocar.
- `dedupe_existing(conn, *, run) -> int` — limpieza **retroactiva**. Por canal, clusteriza los items `open`
  `accion` actuales entre sí; cada cluster de >1 → elige un sobreviviente, consolida sus campos, y marca
  los otros como `merged`. Devuelve cuántos se mergearon.

Helper interno compartido: `_cluster(items, *, run) -> list[Cluster]` — la llamada LLM que recibe items con
ids/índices + títulos/detalles y devuelve los grupos con campos consolidados. Prompt en
`alfredo/deduper_prompt.md`. Instruido conservador (no agrupa si no está claro que es la misma acción).

### 3.2 Flujo en `run_pipeline`

```
classify → deduper.resolve → store (insertar new_items / aplicar updates)
  → reminders_sync (push nuevos · re-sync de los actualizados) → notify
```

`deduper.resolve` se inserta entre `classify` y el store, envuelto en try/except (si el LLM de dedup falla,
se cae al comportamiento sin dedup: insertar los verdicts tal cual — degradación, no crash).

### 3.3 Store / schema

- Estado nuevo de item: **`merged`** (lifecycle: `open` → `merged` cuando se absorbe en otro). Distinto de
  `dismissed` para no contaminar el aprendizaje de "ruido". El item `merged` guarda en `decisions`
  `kind='merge'` (con nota `merged_into:<id>`).
- `store.apply_resolve(conn, cands, result)` (o extensión de la ruta de store):
  - `new_items` → insert normal (con `urgency`), un item por cluster.
  - `updates` → `update_item_fields(conn, item_id, **campos)`: actualiza título/detalle/fecha/urgencia y
    **dispara re-sync** poniendo `reminder_synced_at = NULL` (manteniendo `reminder_id` para que
    reminders_sync borre el reminder viejo antes de recrear).
- `store.mark_merged(conn, item_id, into_id)` — status `merged` + decisión `kind='merge'`.

### 3.4 reminders_sync — re-sync de actualizados

reminders-cli no edita prioridad/fecha (solo texto). Para "actualizar" un reminder se **borra y recrea**.
Se unifica con el push existente vía el flag `reminder_synced_at IS NULL`:

```
para cada item open/accion con reminder_synced_at IS NULL:
    si item.reminder_id:            # reminder viejo (de un update) → borrarlo primero
        delete_reminder(reminder_id); set_reminder_id(id, NULL)
    add_reminder(...)               # crear con los campos (consolidados) actuales
    mark_reminder_pushed(id)        # synced_at = now
```

Para items `merged`: forward-CLI ya borra su reminder (status no-open + reminder vivo → delete), reusando
el camino existente (extender el forward para incluir `merged` además de `dismissed`).

### 3.5 CLI

- `alfredo dedupe` — corre `deduper.dedupe_existing` sobre todos los canales (limpieza retroactiva), después
  corre `reminders_sync` para borrar los reminders de los `merged`. Imprime cuántos mergeó.
- `alfredo run` — sin cambios de interfaz; internamente ahora pasa por `deduper.resolve`.

## 4. Modelo LLM y costo

- Modelo: `config.CLASSIFIER_MODEL` (Sonnet 4.6), misma vía headless.
- Costo: +1 llamada por canal con actividad por corrida (~$0.05 c/u). Típico 1–3 canales/corrida → +$0.1–0.3.
- `dedupe_existing` (one-time): 1 llamada por canal con items open → ~$0.3 total una vez.

## 5. Conservadurismo y seguridad

- El prompt instruye: agrupar SOLO acciones claramente equivalentes (misma tarea concreta); ante la duda,
  dejarlas separadas. Mergear de menos es preferible a perder una acción distinta.
- Nunca mergea entre `kind` distintos ni entre canales distintos.
- El merge es la única operación destructiva: los `merged` quedan en el DB (auditables), no se borran; solo
  se borra su reminder. Se puede revisar con `alfredo items --status merged`.

## 6. Testing

Borde LLM detrás de `run` (fakes que devuelven JSON de clusters). Casos:
- `resolve`: 4 verdicts del mismo hilo (kiosco) → 1 new_item consolidado (título específico, urgencia máx).
- `resolve`: mensaje nuevo que matchea un item open existente → 1 `update` (no new_item).
- `resolve` conservador: 2 acciones distintas → 2 items (no mergea).
- `resolve`: aviso/dudoso pasan derecho sin tocar.
- `dedupe_existing`: 3 items open del mismo cluster → 1 sobreviviente + 2 `merged`.
- store: `update_item_fields` pone synced_at=NULL manteniendo reminder_id; `mark_merged` status+decisión.
- reminders_sync: item con synced_at NULL + reminder_id → delete viejo + add nuevo; `merged` → delete.
- run_pipeline: aislamiento (deduper falla → cae a insertar verdicts sin dedup, no crash).

## 7. Fuera de alcance (Fase 3)

- Dedup de `aviso` (FYI; extensible reusando el mismo deduper con `kind='aviso'`).
- Dedup cross-canal (misma acción anunciada en dos grupos).
- Deshacer un merge (un-merge). Los `merged` quedan auditables pero sin comando de reversión.
- Embeddings / similaridad sin LLM.

## 8. Relación con fases previas

Se construye sobre Fase 1 (classifier/store) + Fase 2 (reminders_sync). La limpieza retroactiva
(`alfredo dedupe`) resuelve los ~9 dupes actuales en la lista "Alfredo". El cron (2x/día) ya corre `run`,
que ahora incluye el dedup automático.
