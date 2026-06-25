# Alfredo — Reminders Sync (Fase 2) — Diseño

> Integrar la salida de action items de Alfredo con **Mac Reminders**: una lista dedicada
> "Alfredo" con sync **two-way**, urgencia como prioridad. Reemplaza el push de acciones por
> WhatsApp (que queda solo para "a revisar"). Doc de diseño; el plan de implementación va aparte.
> Fecha: 2026-06-21. Decisiones tomadas en sesión de brainstorming con el usuario.

## 1. Objetivo

Que los **action items** (`kind=accion`, `status=open`) de Alfredo aparezcan automáticamente en una
lista dedicada de Mac Reminders, con fecha y nivel de urgencia, y que **completar/borrar** un reminder
ahí se refleje de vuelta en Alfredo (SQLite sigue siendo source of truth). Es la evolución del paso
`notifier` y del seam del handoff "avisos con fecha → eventos".

## 2. Decisiones tomadas (locked)

| # | Decisión | Elección |
|---|----------|----------|
| Qué se sincroniza | scope a Reminders | **Solo `accion` (open).** Avisos → futuro calendario; dudosos → cola de revisión (WhatsApp/DB). |
| Lista | dedicada vs base | **Lista dedicada "Alfredo"** (no la default "Recordatorios"), creada por código. |
| Dirección | one-way vs two-way | **Two-way**: completar reminder → item `done`; borrar reminder → item `dismissed`. Reminders es interfaz de trabajo real. |
| Tooling | osascript / EventKit / CLI | **reminders-cli** (`keith/reminders-cli`). Verificado que soporta todo: `new-list`, `add --priority --due-date --notes`, `show --format json --include-completed` (emite `externalId`, `isCompleted`, etc.), `complete`/`delete` por **externalId**. |
| Urgencia | mecánica vs LLM | **La juzga el classifier** (campo nuevo `urgency`: none/low/medium/high) → `--priority`. |
| Nota WhatsApp | rol tras Reminders | **Solo "a revisar"**: cuenta `pending_review` (dudosos) + avisos con fecha próxima. Las acciones ya no van por WhatsApp. |

Puntos abiertos resueltos con default (revisables): marcador `[alfredo:<id>]` al pie de las notas del
reminder (visible, aceptable); push sin orden especial (por id); los items ya clasificados sin `urgency`
(13 del seed) van con prioridad `none`, sin re-clasificar (YAGNI).

## 3. Arquitectura

Paso nuevo `reminders_sync` en el pipeline, después de `store` y antes (o en vez) del push de acciones del
`notifier`:

```
discover → collect → classify (+urgency) → store (+urgency)
  → reminders_sync (ensure_list · reconcile · forward-CLI · push)
  → notify (WhatsApp: solo dudosos + avisos con fecha próxima)
```

### 3.1 Módulo `alfredo/reminders.py`

Única responsabilidad: hablar con `reminders` (CLI) detrás del `run` inyectable (igual que wacli/gws →
testeable con fakes, sin tocar la app real). Interfaz:

- `LIST_NAME = "Alfredo"`
- `ensure_list(*, run) -> None` — si "Alfredo" no está en `reminders show-lists`, corre `reminders new-list "Alfredo"`. Idempotente.
- `add_reminder(*, title, notes, due_date, due_time, priority, run) -> None` — `reminders add "Alfredo" "<title>" --notes "<notes>"` + `--due-date "<fecha>"` si hay + `--priority <none|low|medium|high>`. (Nota: `add` no devuelve el externalId; el mapeo se resuelve por marcador en notas, ver §3.3.)
- `list_reminders(*, run) -> list[dict]` — `reminders show "Alfredo" --format json --include-completed` → parsea a `[{external_id, is_completed, notes, title}]` (campos `externalId`/`isCompleted`/`notes` del JSON).
- `complete_reminder(external_id, *, run) -> None` — `reminders complete "Alfredo" <external_id>`.
- `delete_reminder(external_id, *, run) -> None` — `reminders delete "Alfredo" <external_id>`.

`run` por defecto = `alfredo.shell.run_cmd` (sin `strip_anthropic_key`). Binario configurable
`config.REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")`.

### 3.2 Cambios de datos (migración idempotente)

`db.init_db` corre, además del `schema.sql`, una migración que agrega columnas a `items` si faltan
(chequeando `PRAGMA table_info(items)`):

- `reminder_id TEXT` — el `externalId` del reminder (NULL hasta conocerlo).
- `reminder_synced_at TEXT` — timestamp del primer push (NULL = no pusheado).
- `urgency TEXT` — `none|low|medium|high` (del classifier; NULL en items viejos → tratado como `none`).

El classifier suma `urgency` a la rúbrica (`classifier_prompt.md`), al `Verdict` (campo `urgency: str = "none"`)
y al mapeo en `_classify_chunk`. `store.apply_verdicts` persiste `urgency`.

### 3.3 Mapeo item ↔ reminder (clave del two-way)

`reminders add` no devuelve el externalId del reminder creado. Para mapear de forma robusta (sobrevive a
reordenar/editar en Reminders), **se embebe un marcador en las notas**:

```
notes = "<detalle>\n\nvía <canal>\n[alfredo:<item_id>]"
```

En `list_reminders`, de cada reminder se parsea `[alfredo:<id>]` de `notes` → mapa
`item_id → {external_id, is_completed}`. Esto da todo lo necesario sin depender del valor de retorno de `add`.
La primera vez que se ve un reminder de un item, se backfillea `items.reminder_id` con su `external_id`
(para forward ops sin re-show).

### 3.4 Lógica de `reminders_sync(conn, *, run)`

1. **`ensure_list(run=run)`**.
2. **`mapa = list_reminders(run=run)`** indexado por `item_id` (del marcador).
3. **Reconcile (reverse)** — para cada item con `reminder_synced_at IS NOT NULL` y `status='open'`:
   - en `mapa` y `is_completed` → `store.mark_item(item_id, "done")`.
   - **no** en `mapa` (borrado en Reminders) → `store.mark_item(item_id, "dismissed")`.
   - en `mapa` sin completar → nada (y backfill `reminder_id` si faltaba).
4. **Forward de acciones por CLI** — para cada item `status='done'` o `'dismissed'` que tenga `reminder_id`
   y siga apareciendo en `mapa` sin reflejar: `done` → `complete_reminder`; `dismissed` → `delete_reminder`.
5. **Push (forward)** — para cada item `status='open'`, `kind='accion'`, `reminder_synced_at IS NULL`:
   `add_reminder(...)` con título/notas/fecha/prioridad; setear `reminder_synced_at = now`.

Orden: reconcile antes que push (no re-pushear lo recién reconciliado). El push solo toca items sin
`reminder_synced_at`, así que es idempotente entre corridas.

### 3.5 Urgencia → prioridad

`urgency` del classifier → flag `--priority` de reminders-cli (acepta `none|low|medium|high` directo):

| urgency | --priority |
|---|---|
| high | high |
| medium | medium |
| low | low |
| none / NULL | none |

### 3.6 Contenido del reminder

- **title** = `item.title`.
- **notes** = `item.detail` (si hay) + línea `vía <channel.name>` + línea `[alfredo:<item_id>]`.
- **due-date** = `item.due_date` + `item.due_time` si está (formato que acepta reminders-cli, ej. `"2026-06-25 09:00"`); sin fecha → sin `--due-date`.
- **priority** = de `urgency` (§3.5).

### 3.7 Cambio en `notifier`

`build_digest` deja de contar acciones; ahora solo: `pending_review` (dudosos) + items `aviso` `open` con
`due_date` dentro de `DUE_SOON_DAYS`. Si ambos son cero → None (no manda nota). Ej:
`📋 3 para revisar · 1 aviso vence pronto (Acto fin de año)`.

## 4. Setup y riesgos

- **Dependencia nueva**: `brew install keith/formulae/reminders-cli` (CLI externa, como wacli/gws). El
  runtime deja de ser "solo stdlib + wacli/gws" y suma `reminders`.
- **TCC (permiso de Recordatorios)**: reminders-cli usa EventKit → en la primera corrida macOS pide permiso
  para acceder a Recordatorios. Interactivo: 1 prompt. **Headless (LaunchAgent)**: el permiso debe estar
  concedido para el binario/proceso; si falla, `reminders_sync` captura el error y loguea un mensaje claro
  (no rompe el resto del pipeline). Se prueba manual antes de cablear el cron (Task 12 de Fase 1, diferido).
- **Reminders purga completados viejos**: si completás un reminder y Reminders lo purga antes de la próxima
  corrida, el reconcile lo vería como "borrado" → `dismissed` en vez de `done`. Riesgo bajo con cadencia
  2x/día (los completados persisten horas). Mitigación: `--include-completed` los trae mientras existan.

## 5. Aislamiento de errores

`reminders_sync` no debe abortar el pipeline si `reminders`/TCC falla: envolver en try/except, loguear, y
seguir con `notify`. (Mejora general: hoy `run_pipeline` no aísla errores por paso; acá se introduce el
patrón para el paso de Reminders.)

## 6. Testing

Borde `reminders` detrás de `run` (fakes con salida CLI/JSON). Unit tests:
- `ensure_list`: crea solo si falta (fake `show-lists` con/ sin "Alfredo").
- `list_reminders`: parsea el JSON + extrae `[alfredo:<id>]` del campo notes.
- reconcile: dado un estado de lista fake, los items correctos pasan a `done`/`dismissed`/quedan.
- forward-CLI: item done/dismissed con reminder vivo → `complete`/`delete` por external_id.
- push: solo items `open accion` sin `reminder_synced_at` → `add` con título/fecha/prioridad correctos; marca synced.
- urgencia→prioridad: mapeo de los 4 niveles.
- classifier: `urgency` parseado del veredicto; default `none`.
- notifier: digest excluye acciones, cuenta dudosos + avisos próximos.
- `reminders` real: solo en un check manual/integración (crear lista, push, completar, reconcile).

## 7. Fuera de alcance (Fase 2)

- Avisos → eventos de Calendar (futuro, otro spec).
- Sync en tiempo real (acá es batch 2x/día; el reconcile es por corrida).
- Re-clasificar los items viejos para backfillear `urgency`.
- Editar título/notas de un reminder y reflejarlo de vuelta (solo completar/borrar son two-way).

## 8. Relación con Fase 1

Se construye sobre el pipeline de Fase 1 (validado: seed de 596 candidatos → 45 items). El cron (Task 12 de
Fase 1) se difiere hasta terminar Fase 2, para cablear el LaunchAgent una sola vez con el pipeline final
(que incluye `reminders_sync` y el `notify` recortado). Merge a main al cerrar Fase 2.
