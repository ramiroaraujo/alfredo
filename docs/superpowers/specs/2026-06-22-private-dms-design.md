# Alfredo — Action items de mensajes privados 1:1 (Fase 5) — Diseño

> Capturar action items de DMs privados de WhatsApp (ej. "el arancel de pilates de Chico Uno de junio"),
> con un criterio fino para no convertir cualquier pedido en task. Whitelist de contactos conocidos +
> el propio acknowledgement de Ramiro como señal. Fecha: 2026-06-22.

## 1. Problema

Hoy `discovery.py` solo registra chats `kind == "group"`; los **DMs privados** (`kind == "dm"`,
jid `@s.whatsapp.net`) nunca se descubren ni recolectan. Se pierden pedidos reales que llegan por
privado (ej. un padre del colegio: "recordatorio del arancel de pilates de Chico Uno de junio", y Ramiro
responde "hoy te paso, 63?"). Hay ~113 DMs: mandarlos todos al classifier es caro y una expansión de
privacidad innecesaria. Hace falta un **criterio fino**: capturar lo relevante (gente del colegio /
pedidos concretos que Ramiro reconoce) sin que "cualquiera que pida algo" se vuelva un task.

## 2. Decisiones (locked)

| # | Decisión | Elección |
|---|----------|----------|
| Qué DMs se recolectan | privacidad + costo | **Whitelist por nombre de contacto** (`private_contacts` en el toml local; match substring case-insensitive sobre el `name` del chat). Los DMs no-whitelisted NO se registran ni recolectan. |
| Contexto de relaciones | quién es quién | **`people_map`** en el toml local (texto libre, como `family_map`): "Contacto Uno = mamá de Chica Uno; Contacto Dos = mamá de Chico Dos, amigo de Hijo Uno", etc. Se inyecta al classifier. |
| Señal de acknowledgement | confirmar que es task | En DMs, **incluir los mensajes `FromMe` de Ramiro** como contexto (etiquetados "Ramiro (vos)"). En grupos se siguen ignorando. El classifier los usa como señal de compromiso ("hoy te paso", "paso a buscar"), nunca como fuente de accion. |
| Criterio del classifier | no agarrar cualquier cosa | Conservador: en DMs, accion SOLO si es un pedido concreto y familiar (pagar, llevar, buscar, confirmar, mandar) con contexto conocido (whitelist/people_map/"mamá de X"/nombres de chicos) o con ack de Ramiro. Pedido vago/social → ruido. |
| Tier de los DMs whitelisted | recolección | **`watch`** (recolectado por `collect_new`). Distinto de los grupos nuevos que entran como `candidate` (no recolectados hasta promover): un DM whitelisted es de confianza, se recolecta ya. |
| Backfill | traer lo viejo | Poblar la whitelist en el toml + `alfredo run` (los DM nuevos no tienen watermark → barren `SEED_DAYS`=30 días). Sin comando nuevo. |

## 3. Arquitectura

### 3.1 Config (`config.py`)

- `private_contacts() -> list[str]` — `load_local().get("private_contacts", [])`. Fragmentos de nombre.
- `people_map() -> str` — `load_local().get("people_map", "")`. Contexto de relaciones para el prompt.

### 3.2 Discovery (`discovery.py`)

`discover_whatsapp_channels` ahora maneja DMs además de grupos:
- `kind == "group"` → tier `candidate` (igual que hoy).
- `kind == "dm"` y el `name` del chat matchea la whitelist (substring case-insensitive contra
  `private_contacts`) → tier `watch` (recolectado).
- cualquier otro (`dm` no-whitelisted, `broadcast`) → se ignora (no se registra).
- Los ya existentes se saltan (igual que hoy).

Helper `_name_whitelisted(name, whitelist) -> bool`: `bool(name) and any(w in name.lower() for w in whitelist)`.

### 3.3 Collector (`sources/whatsapp.py`)

`collect_whatsapp` distingue DM vs grupo por el sufijo del jid: `is_dm = ext_id.endswith("@s.whatsapp.net")`.
- Grupos: ignora `FromMe` (comportamiento actual, sin cambios).
- DMs: **incluye** los `FromMe` como candidatos, con `sender = "Ramiro (vos)"` (contexto de ack).
- `Revoked` se sigue ignorando en ambos. Mensajes sin texto se saltan.

### 3.4 Classifier (`classifier.py` + `classifier_prompt.md`)

- `build_prompt` inyecta el nuevo placeholder `{{PEOPLE_MAP}}` con `config.people_map()`.
- El prompt suma una sección **"Mensajes privados (1:1)"**:
  - Estos son DMs de contactos conocidos (ver people_map). Extraé accion SOLO si es un pedido concreto
    de algo familiar (pagar arancel/cuota, llevar/buscar a un chico, confirmar asistencia, mandar algo).
  - Pedido vago, social, o que no implica una acción concreta de Ramiro → ruido.
  - Los mensajes de "Ramiro (vos)" son contexto: si Ramiro ya se comprometió ("hoy te paso", "dale paso
    a buscar"), es señal fuerte de que el pedido es un accion real. NUNCA emitas un accion cuyo `ref` sea
    un mensaje de Ramiro; atribuí la accion al mensaje del contacto.
  - "mamá/papá de X" y nombres de chicos del people_map = contexto del colegio (relevante).

### 3.5 Flujo y backfill

Sin cambios estructurales en `run_pipeline`: discovery (ahora agrega DMs whitelisted) → collect (los
recolecta, con el contexto de Ramiro) → classify → deduper → store → reminders_sync → notify. Los items
de DM son `kind='accion'` normales: se dedupean, se pushean a Reminders con notas enriquecidas (Fase 4:
"vía \<contacto\> · dd/mm HH:MM").

Backfill: poblar `private_contacts` + `people_map` en `~/.alfredo/alfredo.local.toml` y correr
`alfredo run`. Como los DM nuevos no tienen watermark, `collect_new` barre `SEED_DAYS`=30 días.

## 4. Privacidad y conservadurismo

- Solo se mandan al classifier los DMs de contactos **explícitamente whitelisted** por Ramiro. Los otros
  ~113 DMs jamás se leen ni se envían a claude.
- La whitelist y el people_map (PII: nombres de contactos, hijos, relaciones) viven SOLO en el toml local
  no versionado. Nada de eso entra al repo ni a los tests (tests 100% sintéticos).
- El classifier es conservador en DMs: ante un pedido vago o sin contexto conocido, ruido. Mejor perder
  un pedido difuso que llenar la lista de tasks espurios.

## 5. Testing (fakes, sin PII)

- `config.private_contacts` / `people_map`: default vacío; override desde toml.
- `discovery`: DM cuyo nombre matchea la whitelist → registrado tier `watch`; DM no-whitelisted → no
  registrado; grupo → `candidate` (sin cambios); broadcast → ignorado.
- `collect_whatsapp`: para jid `@s.whatsapp.net` incluye los `FromMe` (sender "Ramiro (vos)"); para
  `@g.us` los ignora (regresión). `Revoked` ignorado en ambos.
- `classifier.build_prompt`: inyecta `{{PEOPLE_MAP}}`; placeholder resuelto.
- (Opcional) un test de integración liviano: un DM whitelisted con pedido + ack de Ramiro → 1 accion
  atribuida al mensaje del contacto, no al de Ramiro.

## 6. Fuera de alcance (Fase 5)

- Recolectar DMs no-whitelisted (descartado por privacidad/costo; la whitelist es extensible por Ramiro).
- Resolver automáticamente nombre→JID o auto-poblar la whitelist (Ramiro la cura; el backfill puede
  proponer candidatos mirando los nombres de los DMs, pero la decisión es suya).
- Detección de ack por NLP fuera del classifier (el propio classifier lo infiere del contexto).
- Mensajes privados que no sean 1:1 (broadcast, etc.).

## 7. Relación con fases previas

Reusa todo el pipeline (Fase 1), el dedup (Fase 3) y las notas enriquecidas con hora (Fase 4). El único
cambio de recolección es ampliar discovery+collector a DMs whitelisted e incluir el contexto de Ramiro.
