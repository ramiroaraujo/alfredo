# Ruteo a Calendar + Reminders con identidad de eventos

Fecha: 2026-06-25
Estado: aprobado (brainstorming), pendiente plan de implementación

## Contexto / problema

Disparador: la "Prueba de Naturales de Mia — jueves 25/6" (item 78) nunca llegó a
Mac Reminders. No se perdió —sigue `open` en la DB— pero salió `kind=aviso`, y
`reminders_sync` solo empuja `accion` (`reminders_sync.py:108`). Un examen con fecha es
exactamente lo que el usuario quiere ver, pero no es una "acción".

Más en general: hay dos clases de cosas que hoy se tratan igual (o se pierden):
- **Eventos** (acontecimientos con fecha: cumples, exámenes, reuniones, talleres,
  feriados) → deberían ir al **calendario**.
- **Acciones / tareas** (pagar, confirmar, llevar, transferir) → **Reminders** (como hoy).

Y un evento puede reprogramarse (caso Sam: 19/6 → 27/6 tentativo → 26/6). Hoy el
deduper **solo deduplica acciones** (`deduper.py:120`: `new_items = [v for v in verdicts
if v.kind != "accion"]`), así que los eventos/avisos se duplican en vez de actualizarse.
Por eso la saga de Sam generó varios items con fechas distintas.

## Objetivos

1. Rutear **eventos → Google Calendar** (cuenta personal, calendario dedicado "Alfredo"),
   all-day si no hay hora, con hora si la hay, con location si la tenemos.
2. Mantener **acciones → Reminders** como hoy.
3. Cuando algo es evento **y** tiene acción separable (cumple Sam) → **ambos**: evento en
   Calendar + reminder con la acción.
4. **Identidad de eventos**: un reschedule actualiza/mueve el evento existente (no duplica),
   y una cancelación lo borra.

## No-objetivos

- Transcripción de audios (otro feature).
- Sync bidireccional Calendar→item más allá de detectar borrado (paralelo a reminders).
- Eventos recurrentes.
- Tocar el flujo de trabajo (work track).

## Diseño

### Modelo de datos

Se mantiene **un item por mensaje** (no se toca `UNIQUE(channel_id, source_ref)`). La
"event-ness" es **ortogonal** a `kind` (accion/aviso/dudoso), vía un flag nuevo:

Columnas nuevas en `items` (vía el `_migrate` idempotente, como las demás extra cols):
- `is_event INTEGER NOT NULL DEFAULT 0` — el classifier lo marca cuando el item es un
  acontecimiento con fecha.
- `calendar_event_id TEXT` — id del evento en Google Calendar (espejo de `reminder_id`).
- `calendar_synced_at TEXT` — espejo de `reminder_synced_at`.

`due_date` / `due_time` / `location` (ya existen) son el cuándo/dónde del evento.

Reglas de ruteo (un item puede disparar **ambos** artefactos):
| caso | kind | is_event | due_date | → Calendar | → Reminders |
|---|---|---|---|---|---|
| examen | aviso | 1 | sí | all-day | — |
| cumple Sam (confirmar/llevar) | accion | 1 | sí (+hora) | con hora | sí (la acción) |
| pagar pilates | accion | 0 | sí/no | — | sí |
| feriado | aviso | 1 | sí | all-day | — |
| FYI sin fecha | aviso | 0 | no | — | — |

- Calendar: si `is_event=1` y `due_date` presente y futura → crear/actualizar evento.
  all-day si no hay `due_time`; con hora si lo hay.
- Reminders: si `kind='accion'` y `status='open'` → crear/actualizar reminder (como hoy).

Esto resuelve el agujero del examen (ahora va a Calendar por `is_event`) sin cambiar la
política de Reminders ni el constraint de un-item-por-mensaje.

### Clasificación

- `Verdict` gana `is_event: bool` (default False).
- `classifier_prompt.md`: instruir a extraer eventos (cumple/examen/reunión/taller/feriado)
  marcándolos `is_event=true` con `due_date`/`due_time`/`location`, y a marcar las acciones
  separables como hoy (`kind=accion`). Un mensaje de cumple al que hay que asistir →
  `kind=accion`, `is_event=true` (dispara ambos).
- `_rows_to_verdicts` mapea el campo nuevo.

### Calendar sync (módulo nuevo `alfredo/calendar_sync.py`, espejo de `reminders_sync`)

- `ensure_calendar()`: busca/crea el calendario "Alfredo" en la cuenta personal vía
  `gws-personal calendar` (`calendarList`/`calendars`). Cachea su id.
- Identidad: marcador `[alfredo:<item_id>]` en la descripción del evento + `calendar_event_id`
  guardado en el item (misma estrategia doble que reminders, robusta a `calendar_event_id`
  NULL en la ventana entre push y reconcile).
- **Push**: items `is_event=1`, `status='open'`, `due_date` futura, `calendar_synced_at IS NULL`
  → `events insert` (all-day vs timed según `due_time`, con `location` y descripción con
  el detalle + `vía <canal>` + marcador) → guardar `calendar_event_id`, marcar synced.
- **Update (reschedule)**: cuando el deduper actualiza un item-evento (nueva fecha), el
  pipeline limpia `calendar_synced_at` (señal de re-sync) → el calendar sync **patchea** el
  evento existente (mismo `calendar_event_id`) a la nueva fecha. No duplica, no deja colgado.
- **Delete (cancelación/dismiss)**: items `dismissed`/`merged` con `calendar_event_id` vivo
  → `events delete`. (Cancelación: el classifier la detecta → item a `dismissed`.)
- **Reconcile**: evento borrado a mano en Calendar → item a `dismissed` (paralelo a reminders),
  fase opcional.

### Identidad y reschedules (la parte clave)

Extender `deduper.resolve` para deduplicar también **eventos** (hoy solo acciones):
- Cambiar `new_items = [v for v in verdicts if v.kind != "accion"]` para que los verdicts
  con `is_event` también entren al matching semántico.
- El match es por **identidad del evento** (quién + qué: "cumple de Sam"), explícitamente
  ignorando la fecha, para que un reschedule **matchee** y produzca un `Update` (no un item
  nuevo). Dos cumples distintos en el mismo grupo NO deben mergear.
- El `Update` actualiza `due_date`/`due_time`/`title`/etc. in-place → `calendar_sync` mueve
  el evento. (Mismo mecanismo que ya usan las acciones para Reminders.)

### Pipeline (`cli.run_pipeline`)

Tras `reminders_sync.sync(...)`, agregar `calendar_sync.sync(conn, run=run)` con el mismo
guard try/except (no abortar el pipeline si Calendar/permiso falla).

## Casos borde

- Evento pasado: no se crea/actualiza (filtro `due_date >= hoy` en el push de eventos).
- Reschedule a fecha pasada / cancelación: borrar el evento.
- `gws-personal` falla / sin permiso: degradar (log), no abortar.
- Dedup de eventos homónimos pero distintos (dos "reunión") → el matching usa identidad +
  contexto, no solo el título; si hay duda, no mergea (crea nuevo, como hoy).

## Testing (TDD)

- classifier: emite `is_event` correcto (evento puro, evento+acción, acción pura, FYI).
- calendar_sync: push crea evento all-day vs timed con marcador; guarda `calendar_event_id`;
  update patchea el mismo evento; dismiss borra; todo con `run` inyectado (sin gws real).
- deduper: un reschedule de evento produce `Update` (no item nuevo); dos eventos distintos
  no mergean.
- run_pipeline: cablea calendar_sync; un item evento+acción produce evento Y reminder.
- Toda la suite verde; `gws-personal` y la API real fuera de los tests (inyección de `run`).

## Riesgos

- Calidad del dedup de eventos (falsos merge/split) — mitigar con prompt afinado y tests.
- Volumen de eventos en el calendario — mitigado por calendario dedicado apagable.
- `gws-personal calendar` quirks (formato de fechas all-day vs timed) — verificar en vivo
  con un evento de prueba antes de cablear (como se hizo con la visión).
