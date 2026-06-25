# Routing to Calendar + Reminders with event identity

Date: 2026-06-25
Status: approved (brainstorming), implementation plan pending

## Context / problem

Trigger: Mia's "Prueba de Naturales — Thursday 25/6" (item 78) never made it to
Mac Reminders. It wasn't lost — it's still `open` in the DB — but it came out as `kind=notice`, and
`reminders_sync` only pushes `action` (`reminders_sync.py:108`). An exam with a date is
exactly what the user wants to see, but it's not an "action".

More generally: there are two classes of thing that today are treated the same (or lost):
- **Events** (dated occurrences: birthdays, exams, meetings, workshops,
  holidays) → should go to the **calendar**.
- **Actions / tasks** (pay, confirm, bring, transfer) → **Reminders** (as today).

And an event can be rescheduled (Sam's case: 19/6 → 27/6 tentative → 26/6). Today the
deduper **only deduplicates actions** (`deduper.py:120`: `new_items = [v for v in verdicts
if v.kind != "action"]`), so events/notices get duplicated instead of updated.
That's why the Sam saga generated several items with different dates.

## Goals

1. Route **events → Google Calendar** (personal account, dedicated "Alfredo" calendar),
   all-day if there's no time, timed if there is, with location if we have it.
2. Keep **actions → Reminders** as today.
3. When something is an event **and** has a separable action (Sam's birthday) → **both**: event in
   Calendar + reminder with the action.
4. **Event identity**: a reschedule updates/moves the existing event (no duplicate),
   and a cancellation deletes it.

## Non-goals

- Audio transcription (a separate feature).
- Bidirectional Calendar→item sync beyond detecting deletion (parallel to reminders).
- Recurring events.
- Touching the work flow (work track).

## Design

### Data model

We keep **one item per message** (`UNIQUE(channel_id, source_ref)` is not touched). The
"event-ness" is **orthogonal** to `kind` (action/notice/uncertain), via a new flag:

New columns on `items` (via the idempotent `_migrate`, like the other extra cols):
- `is_event INTEGER NOT NULL DEFAULT 0` — the classifier marks it when the item is a
  dated occurrence.
- `calendar_event_id TEXT` — id of the event in Google Calendar (mirror of `reminder_id`).
- `calendar_synced_at TEXT` — mirror of `reminder_synced_at`.

`due_date` / `due_time` / `location` (already exist) are the when/where of the event.

Routing rules (one item can trigger **both** artifacts):
| case | kind | is_event | due_date | → Calendar | → Reminders |
|---|---|---|---|---|---|
| exam | notice | 1 | yes | all-day | — |
| Sam's birthday (confirm/bring) | action | 1 | yes (+time) | timed | yes (the action) |
| pay pilates | action | 0 | yes/no | — | yes |
| holiday | notice | 1 | yes | all-day | — |
| FYI without date | notice | 0 | no | — | — |

- Calendar: if `is_event=1` and `due_date` present and in the future → create/update event.
  all-day if there's no `due_time`; timed if there is.
- Reminders: if `kind='action'` and `status='open'` → create/update reminder (as today).

This resolves the exam gap (it now goes to Calendar via `is_event`) without changing the
Reminders policy or the one-item-per-message constraint.

### Classification

- `Verdict` gains `is_event: bool` (default False).
- `classifier_prompt.md`: instruct it to extract events (birthday/exam/meeting/workshop/holiday)
  marking them `is_event=true` with `due_date`/`due_time`/`location`, and to mark separable actions
  as today (`kind=action`). A birthday message that requires attendance →
  `kind=action`, `is_event=true` (triggers both).
- `_rows_to_verdicts` maps the new field.

### Calendar sync (new module `alfredo/calendar_sync.py`, mirror of `reminders_sync`)

- `ensure_calendar()`: finds/creates the "Alfredo" calendar in the personal account via
  `gws-personal calendar` (`calendarList`/`calendars`). Caches its id.
- Identity: `[alfredo:<item_id>]` marker in the event description + `calendar_event_id`
  stored on the item (same dual strategy as reminders, robust to `calendar_event_id`
  NULL in the window between push and reconcile).
- **Push**: items `is_event=1`, `status='open'`, future `due_date`, `calendar_synced_at IS NULL`
  → `events insert` (all-day vs timed per `due_time`, with `location` and a description with
  the detail + `vía <channel>` + marker) → store `calendar_event_id`, mark synced.
- **Update (reschedule)**: when the deduper updates an event-item (new date), the
  pipeline clears `calendar_synced_at` (re-sync signal) → the calendar sync **patches** the
  existing event (same `calendar_event_id`) to the new date. No duplicate, nothing left dangling.
- **Delete (cancellation/dismiss)**: items `dismissed`/`merged` with a live `calendar_event_id`
  → `events delete`. (Cancellation: the classifier detects it → item to `dismissed`.)
- **Reconcile**: an event deleted by hand in Calendar → item to `dismissed` (parallel to reminders),
  optional phase.

### Identity and reschedules (the key part)

Extend `deduper.resolve` to also deduplicate **events** (today only actions):
- Change `new_items = [v for v in verdicts if v.kind != "action"]` so that verdicts
  with `is_event` also enter the semantic matching.
- The match is by **event identity** (who + what: "Sam's birthday"), explicitly
  ignoring the date, so that a reschedule **matches** and produces an `Update` (not a new item).
  Two different birthdays in the same group must NOT merge.
- The `Update` updates `due_date`/`due_time`/`title`/etc. in-place → `calendar_sync` moves
  the event. (Same mechanism actions already use for Reminders.)

### Pipeline (`cli.run_pipeline`)

After `reminders_sync.sync(...)`, add `calendar_sync.sync(conn, run=run)` with the same
try/except guard (don't abort the pipeline if Calendar/permission fails).

## Edge cases

- Past event: not created/updated (filter `due_date >= today` in the event push).
- Reschedule to a past date / cancellation: delete the event.
- `gws-personal` fails / no permission: degrade (log), don't abort.
- Dedup of same-named but distinct events (two "meeting"s) → the matching uses identity +
  context, not just the title; when in doubt, no merge (creates a new one, as today).

## Testing (TDD)

- classifier: emits the correct `is_event` (pure event, event+action, pure action, FYI).
- calendar_sync: push creates an all-day vs timed event with marker; stores `calendar_event_id`;
  update patches the same event; dismiss deletes it; all with injected `run` (no real gws).
- deduper: an event reschedule produces an `Update` (not a new item); two distinct events
  don't merge.
- run_pipeline: wires up calendar_sync; an event+action item produces an event AND a reminder.
- Whole suite green; `gws-personal` and the real API kept out of the tests (`run` injection).

## Risks

- Quality of the event dedup (false merge/split) — mitigated with a tuned prompt and tests.
- Volume of events in the calendar — mitigated by a dedicated, toggleable calendar.
- `gws-personal calendar` quirks (all-day vs timed date format) — verify live
  with a test event before wiring up (as was done with vision).
