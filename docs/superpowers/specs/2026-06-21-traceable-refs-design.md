# Alfredo — Referencias rastreables en reminders (Fase 4) — Diseño

> Hacer que cada reminder permita rastrear el mensaje/email de origen. Hoy la nota solo dice
> "vía \<canal\>". WhatsApp suma fecha+hora del mensaje; email suma un link directo a Gmail.
> Fecha: 2026-06-21. Decisiones de sesión de brainstorming.

## 1. Problema

Los reminders que genera Alfredo dicen "vía \<canal\>" pero no dan forma de volver al origen. Para
acciones dudosas o viejas, Ramiro necesita rastrear el mensaje exacto. WhatsApp no tiene deep link a
un mensaje (confirmado: `wa.me` solo abre chats por teléfono; no hay permalink de mensaje ni URL para
abrir un grupo). Gmail sí permite abrir un mensaje exacto vía búsqueda por Message-ID.

## 2. Decisiones (locked)

| # | Decisión | Elección |
|---|----------|----------|
| Email — dónde va el link | el campo URL de EKReminder no es escribible por reminders-cli | **En las notas** (clickeable en la app Reminders). NO se usa Swift/EventKit. |
| Email — qué link | abrir el mensaje exacto | **Gmail search por Message-ID**: `https://mail.google.com/mail/u/<n>/#search/rfc822msgid:<id-encodeado>`. Reusa el `source_ref` (que ya es el Message-ID RFC822). |
| WhatsApp — qué se agrega | no hay deep link posible | **Fecha+hora del mensaje** (hora local Buenos Aires), además del grupo. |
| Backfill | reminders actuales | **Backfill total**: comando one-time `alfredo backfill-refs`. WhatsApp recupera el ts viejo vía `wacli messages show`; email reconstruye el link del `source_ref`; todo se re-sincroniza. |
| Cuenta de Gmail | índice en la URL (`u/<n>`) | Configurable en el toml local (`gmail_account_index`, default `"0"`). Evita hardcodear el email en el repo (privacidad). |
| De acá en adelante | items nuevos | Automático: `apply_verdicts` guarda `source_ts` al insertar; `build_notes` arma las notas completas en cada `run`. Sin comando. |

## 3. Arquitectura

### 3.1 Schema (`items`)

Nueva columna **`source_ts TEXT`** — el timestamp del mensaje/email de origen (RFC3339 para WhatsApp,
`YYYY-MM-DD` para email; solo WhatsApp lo muestra). Migración idempotente vía `db._migrate`
(append a `_ITEM_COLUMNS`, mismo patrón que `reminder_id`/`urgency`). No requiere reescribir el schema.

### 3.2 `store`

- `apply_verdicts`: persistir `source_ts` desde `Candidate.ts` al insertar (columna 16 del INSERT). Para
  items consolidados por dedup, el ts es el del mensaje representativo (el candidate del `source_ref`
  del Verdict consolidado). `update_item_fields` NO toca `source_ts` (mantiene el del origen original).
- `set_source_ts(conn, item_id, ts)` — nuevo helper (para el backfill de WhatsApp). Setea `source_ts`.
- `mark_for_resync(conn, item_id)` — nuevo helper: `reminder_synced_at=NULL` SIN tocar `reminder_id`
  (reusa el camino delete+recreate de Fase 3). Lo usa el backfill.

### 3.3 `reminders_sync.build_notes`

Firma nueva: `build_notes(detail, channel_name, item_id, *, kind, source_ts, source_ref) -> str`.

Estructura de la nota (orden): `[detail]` · línea `vía …` · línea de link (solo email) · `[alfredo:<id>]`.

- **WhatsApp** (`kind` del canal == 'whatsapp'): línea `vía <canal> · <dd/mm HH:MM>` donde la hora sale
  de `source_ts` convertido a `America/Argentina/Buenos_Aires` (vía `zoneinfo`, stdlib). Si `source_ts`
  falta o no parsea → solo `vía <canal>` (graceful).
- **Email** (`kind` == 'email'): línea `vía <canal>` y, si `source_ref` parece Message-ID (contiene
  `@`), una línea con la URL de Gmail (ver §3.4). Si no contiene `@` (caso borde: source_ref es el id
  interno de Gmail, no un Message-ID) → se omite el link (graceful).

La query de push en `reminders_sync.sync` agrega `i.source_ref`, `i.source_ts`, `c.kind` y los pasa a
`build_notes`. El resto del flujo (delete+recreate, forward, reconcile) queda igual que Fase 3.

### 3.4 URL de Gmail

`https://mail.google.com/mail/u/<n>/#search/rfc822msgid:<message-id url-encodeado>`

- `<n>` = `config.gmail_account_index()` (default `"0"`).
- El Message-ID se URL-encodea con `urllib.parse.quote(source_ref, safe="")` (stdlib) — maneja `$`, `&`,
  `=`, `+`, `@`, etc. Abre una búsqueda de Gmail que resuelve al mensaje exacto.

Helper de construcción en `reminders_sync` (o módulo dedicado pequeño): `_gmail_url(source_ref) -> str | None`
(devuelve None si no parece Message-ID).

### 3.5 Timezone (WhatsApp)

`source_ts` es RFC3339 UTC (ej. `2026-06-01T01:03:41Z`). Parseo con `datetime.fromisoformat`
(Python 3.11+ acepta el sufijo `Z`), conversión a `ZoneInfo("America/Argentina/Buenos_Aires")`, formato
`"%d/%m %H:%M"`. Helper `_local_hhmm(source_ts) -> str | None` (None si falta/no parsea).

### 3.6 Config

`config.gmail_account_index() -> str` — lee `gmail_account_index` del toml local; default `"0"`.

### 3.7 Backfill — comando `alfredo backfill-refs`

One-time (como `alfredo dedupe`). Pasos:

1. `reminders_sync.sync(conn)` — **pass 1**: el reconcile rellena `reminder_id` (external_id) de todos
   los reminders pusheados desde su marcador. (Necesario: un item recién pusheado tiene `reminder_id`
   NULL hasta el próximo reconcile; sin esto, forzar re-sync crearía un reminder duplicado.)
2. **WhatsApp**: para cada item `open`/`accion` de canal WhatsApp sin `source_ts`, traer el mensaje con
   `wacli messages show --chat <channel_ext_id> --id <source_ref> --json`, leer `data.Timestamp`, y
   `store.set_source_ts`. Si wacli no lo encuentra (`success:false`) → se deja sin `source_ts` (graceful).
3. Para cada item `open`/`accion` con `reminder_id IS NOT NULL`: `store.mark_for_resync` (synced_at=NULL,
   reminder_id intacto). Solo los que tienen `reminder_id` (garantiza delete-old, sin duplicados).
4. `reminders_sync.sync(conn)` — **pass 2**: el push borra el reminder viejo y recrea con las notas
   enriquecidas.
5. Imprime: cuántos source_ts backfilleados, cuántos re-sincronizados.

wacli detrás del `run` inyectable (testeable con fakes), igual que el resto.

### 3.8 CLI

- `alfredo backfill-refs` — registra el subcomando; llama `_cmd_backfill_refs`. Envuelve `wacli`/sync en
  try/except donde aplique (no abortar por un fallo puntual de wacli).
- `alfredo run` — sin cambios de interfaz; ya guarda `source_ts` (store) y arma notas completas (sync).

## 4. Ejemplos de notas

WhatsApp:
```
Anotar a Leo en la planilla del kiosco de 7mo
vía Séptimo A y B · 31/05 22:03
[alfredo:2]
```

Email:
```
Pagar tercera cuota Encuentros de Integración — $766.980
vía Colegio Paideia
https://mail.google.com/mail/u/0/#search/rfc822msgid:005201dcf741%24dec09450%24...%40colegiopaideia.edu.ar
[alfredo:44]
```

## 5. Testing (fakes, sin PII)

- `build_notes` WhatsApp: con `source_ts` → incluye `vía <canal> · dd/mm HH:MM` en hora BA; sin
  `source_ts` → solo `vía <canal>`. Conversión UTC→BA determinística (ej. `…T01:03:41Z` → `31/05 22:03`).
- `build_notes` email: `source_ref` con `@` → incluye la URL `rfc822msgid:` con el id URL-encodeado;
  sin `@` → no incluye URL. Respeta `gmail_account_index`.
- `apply_verdicts`: persiste `source_ts` desde `Candidate.ts` (WhatsApp y email).
- `_gmail_url`: encodea caracteres especiales (`$`,`&`,`=`,`@`); None si no parece Message-ID.
- `_local_hhmm`: parsea RFC3339 'Z' y convierte a BA; None si vacío/inválido.
- `set_source_ts` / `mark_for_resync`: efecto correcto (synced_at NULL, reminder_id intacto).
- `backfill-refs`: con fakes de wacli (`messages show` devuelve Timestamp) → setea source_ts de items
  WhatsApp sin él; fuerza re-sync solo de items con reminder_id; dispara delete+recreate. Aislamiento:
  wacli que falla en un item no aborta el resto.
- Regresión: tests existentes de `reminders_sync` siguen verdes (la nueva firma de `build_notes` se
  refleja en sus callers/asserts).

## 6. Fuera de alcance

- Deep link a un mensaje de WhatsApp (no existe en la plataforma).
- Campo `url` nativo de EKReminder (reminders-cli no lo escribe; iría por Swift/EventKit — descartado).
- Backfill de `source_ts` para items no-open o de kinds que no se re-sincronizan.
- Resolver el `u/<n>` de Gmail automáticamente (queda configurable; default `0`).

## 7. Relación con fases previas

Se construye sobre Fase 1 (store/classifier), Fase 2 (reminders_sync, marcador `[alfredo:<id>]`) y Fase 3
(re-sync delete+recreate, comando one-time estilo `dedupe`). El backfill reusa el camino de re-sync de
Fase 3. El collector de WhatsApp ya trae `ts` (`m["Timestamp"]`); solo faltaba persistirlo en el item.
