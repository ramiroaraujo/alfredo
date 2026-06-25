# Alfredo — Traceable references in reminders (Phase 4) — Design

> Make each reminder able to trace back to the source message/email. Today the note only says
> "vía \<channel\>". WhatsApp adds the message's date+time; email adds a direct link to Gmail.
> Date: 2026-06-21. Decisions from a brainstorming session.

## 1. Problem

The reminders Alfredo generates say "vía \<channel\>" but give no way to get back to the source. For
uncertain or old actions, Ramiro needs to trace the exact message. WhatsApp has no deep link to
a message (confirmed: `wa.me` only opens chats by phone number; there is no message permalink nor URL to
open a group). Gmail does allow opening an exact message via a search by Message-ID.

## 2. Decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| Email — where the link goes | the EKReminder URL field is not writable by reminders-cli | **In the notes** (clickable in the Reminders app). NO Swift/EventKit used. |
| Email — which link | open the exact message | **Gmail search by Message-ID**: `https://mail.google.com/mail/u/<n>/#search/rfc822msgid:<encoded-id>`. Reuses the `source_ref` (which is already the RFC822 Message-ID). |
| WhatsApp — what gets added | no deep link possible | **The message's date+time** (local Buenos Aires time), plus the group. |
| Backfill | current reminders | **Full backfill**: one-time `alfredo backfill-refs` command. WhatsApp recovers the old ts via `wacli messages show`; email reconstructs the link from the `source_ref`; everything is re-synced. |
| Gmail account | index in the URL (`u/<n>`) | Configurable in the local toml (`gmail_account_index`, default `"0"`). Avoids hardcoding the email in the repo (privacy). |
| From now on | new items | Automatic: `apply_verdicts` saves `source_ts` on insert; `build_notes` assembles the full notes on every `run`. No command. |

## 3. Architecture

### 3.1 Schema (`items`)

New column **`source_ts TEXT`** — the source message/email's timestamp (RFC3339 for WhatsApp,
`YYYY-MM-DD` for email; only WhatsApp displays it). Idempotent migration via `db._migrate`
(append to `_ITEM_COLUMNS`, same pattern as `reminder_id`/`urgency`). No schema rewrite required.

### 3.2 `store`

- `apply_verdicts`: persist `source_ts` from `Candidate.ts` on insert (column 16 of the INSERT). For
  items consolidated by dedup, the ts is that of the representative message (the candidate of the consolidated
  Verdict's `source_ref`). `update_item_fields` does NOT touch `source_ts` (keeps the original source's).
- `set_source_ts(conn, item_id, ts)` — new helper (for the WhatsApp backfill). Sets `source_ts`.
- `mark_for_resync(conn, item_id)` — new helper: `reminder_synced_at=NULL` WITHOUT touching `reminder_id`
  (reuses the delete+recreate path from Phase 3). Used by the backfill.

### 3.3 `reminders_sync.build_notes`

New signature: `build_notes(detail, channel_name, item_id, *, kind, source_ts, source_ref) -> str`.

Note structure (order): `[detail]` · `vía …` line · link line (email only) · `[alfredo:<id>]`.

- **WhatsApp** (the channel's `kind` == 'whatsapp'): line `vía <channel> · <dd/mm HH:MM>` where the time comes
  from `source_ts` converted to `America/Argentina/Buenos_Aires` (via `zoneinfo`, stdlib). If `source_ts`
  is missing or doesn't parse → just `vía <channel>` (graceful).
- **Email** (`kind` == 'email'): line `vía <channel>` and, if `source_ref` looks like a Message-ID (contains
  `@`), a line with the Gmail URL (see §3.4). If it doesn't contain `@` (edge case: source_ref is Gmail's
  internal id, not a Message-ID) → the link is omitted (graceful).

The push query in `reminders_sync.sync` adds `i.source_ref`, `i.source_ts`, `c.kind` and passes them to
`build_notes`. The rest of the flow (delete+recreate, forward, reconcile) stays the same as Phase 3.

### 3.4 Gmail URL

`https://mail.google.com/mail/u/<n>/#search/rfc822msgid:<url-encoded message-id>`

- `<n>` = `config.gmail_account_index()` (default `"0"`).
- The Message-ID is URL-encoded with `urllib.parse.quote(source_ref, safe="")` (stdlib) — handles `$`, `&`,
  `=`, `+`, `@`, etc. Opens a Gmail search that resolves to the exact message.

Construction helper in `reminders_sync` (or a small dedicated module): `_gmail_url(source_ref) -> str | None`
(returns None if it doesn't look like a Message-ID).

### 3.5 Timezone (WhatsApp)

`source_ts` is RFC3339 UTC (e.g. `2026-06-01T01:03:41Z`). Parsed with `datetime.fromisoformat`
(Python 3.11+ accepts the `Z` suffix), converted to `ZoneInfo("America/Argentina/Buenos_Aires")`, formatted
`"%d/%m %H:%M"`. Helper `_local_hhmm(source_ts) -> str | None` (None if missing/doesn't parse).

### 3.6 Config

`config.gmail_account_index() -> str` — reads `gmail_account_index` from the local toml; default `"0"`.

### 3.7 Backfill — command `alfredo backfill-refs`

One-time (like `alfredo dedupe`). Steps:

1. `reminders_sync.sync(conn)` — **pass 1**: reconcile fills in `reminder_id` (external_id) of all
   pushed reminders from their marker. (Necessary: a freshly-pushed item has `reminder_id`
   NULL until the next reconcile; without this, forcing a re-sync would create a duplicate reminder.)
2. **WhatsApp**: for each `open`/`action` item of a WhatsApp channel without `source_ts`, fetch the message with
   `wacli messages show --chat <channel_ext_id> --id <source_ref> --json`, read `data.Timestamp`, and
   `store.set_source_ts`. If wacli doesn't find it (`success:false`) → it's left without `source_ts` (graceful).
3. For each `open`/`action` item with `reminder_id IS NOT NULL`: `store.mark_for_resync` (synced_at=NULL,
   reminder_id intact). Only those that have `reminder_id` (guarantees delete-old, no duplicates).
4. `reminders_sync.sync(conn)` — **pass 2**: the push deletes the old reminder and recreates it with the
   enriched notes.
5. Prints: how many source_ts backfilled, how many re-synced.

wacli behind the injectable `run` (testable with fakes), like the rest.

### 3.8 CLI

- `alfredo backfill-refs` — registers the subcommand; calls `_cmd_backfill_refs`. Wraps `wacli`/sync in
  try/except where applicable (don't abort on a one-off wacli failure).
- `alfredo run` — no interface changes; it already saves `source_ts` (store) and assembles full notes (sync).

## 4. Note examples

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

## 5. Testing (fakes, no PII)

- `build_notes` WhatsApp: with `source_ts` → includes `vía <channel> · dd/mm HH:MM` in BA time; without
  `source_ts` → just `vía <channel>`. Deterministic UTC→BA conversion (e.g. `…T01:03:41Z` → `31/05 22:03`).
- `build_notes` email: `source_ref` with `@` → includes the `rfc822msgid:` URL with the URL-encoded id;
  without `@` → does not include a URL. Respects `gmail_account_index`.
- `apply_verdicts`: persists `source_ts` from `Candidate.ts` (WhatsApp and email).
- `_gmail_url`: encodes special characters (`$`,`&`,`=`,`@`); None if it doesn't look like a Message-ID.
- `_local_hhmm`: parses RFC3339 'Z' and converts to BA; None if empty/invalid.
- `set_source_ts` / `mark_for_resync`: correct effect (synced_at NULL, reminder_id intact).
- `backfill-refs`: with wacli fakes (`messages show` returns Timestamp) → sets source_ts of WhatsApp
  items lacking it; forces re-sync only of items with reminder_id; triggers delete+recreate. Isolation:
  a wacli that fails on one item does not abort the rest.
- Regression: existing `reminders_sync` tests stay green (the new `build_notes` signature is
  reflected in their callers/asserts).

## 6. Out of scope

- Deep link to a WhatsApp message (does not exist on the platform).
- EKReminder's native `url` field (reminders-cli does not write it; it would go via Swift/EventKit — discarded).
- Backfill of `source_ts` for non-open items or for kinds that aren't re-synced.
- Resolving Gmail's `u/<n>` automatically (left configurable; default `0`).

## 7. Relationship to previous phases

Built on top of Phase 1 (store/classifier), Phase 2 (reminders_sync, `[alfredo:<id>]` marker) and Phase 3
(re-sync delete+recreate, one-time command à la `dedupe`). The backfill reuses the re-sync path from
Phase 3. The WhatsApp collector already brings `ts` (`m["Timestamp"]`); persisting it on the item was all that was missing.
