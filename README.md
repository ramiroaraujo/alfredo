# Alfredo

Mayordomo familiar. Vigila los canales personales (**WhatsApp** + **Gmail personal**), destila lo que
requiere acción de Ramiro y mantiene una lista de pendientes en **SQLite** como source of truth. Corre
**2x/día**. Concepto: el equivalente a un standup familiar → action items.

## Estado

Diseño terminado, **pre-implementación**. Todo el contexto, las decisiones, el esquema de datos y el plan
por fases están en **[`HANDOFF.md`](./HANDOFF.md)** — empezar por ahí.

## Próximo paso

Convertir el diseño en un plan de implementación (skill `superpowers:writing-plans`) y construir la **Fase 1
(MVP)**: collector → classifier → store → notifier, batch 2x/día, con seed del último mes.

## Estructura

```
HANDOFF.md   # diseño + handoff completo (fuente de verdad del proyecto)
docs/        # (vacío por ahora)
```

> Proyecto personal y local. `HANDOFF.md` contiene contexto familiar (nombres, JIDs de grupos). No publicar.
