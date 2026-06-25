# Design: Translate the codebase to English

**Date:** 2026-06-25
**Status:** approved (pending spec review)

## 1. Goal

The codebase was originally written in Spanish (comments, docstrings, CLI help
text, some identifiers, the classifier category enum). Translate **the code**
to English while keeping the **end result bit-identical**:

- **Personal track still renders in Spanish** (WhatsApp/Gmail → Reminders/Calendar).
- **Work track still renders in English** (Slack → self-DM).

"Code" here means: comments, docstrings, CLI `help=` strings, Spanish local
identifiers, test names/strings/comments, the internal category enum, and the
Spanish design docs. It does **not** mean changing what the system does.

## 2. What is already English (do NOT touch — external contracts)

Verified during exploration; these stay as-is:

- **DB column names** (`kind`, `status`, `title`, `detail`, `due_date`, …).
- **TOML config keys** — `own_jid`, `family_map`, `people_map`, `channels`,
  `gmail_account_index`, `private_contacts`, `slack_user_id`, `slack_workspace`,
  `work_email`, `work_name`, `slack_handle`. (User's live `*.local.toml` depends
  on these.)
- **CLI subcommand names** — `run`, `seed`, `channels`, `items`, `item`,
  `dedupe`, `backfill-refs`, `work`, and arg choices (`set`, `done`, `dismiss`).
  (User habits + cron scripts/plists depend on these.)
- **Already-English enum values** — `items.status`
  (`pending_review`/`open`/`done`/`dismissed`/`merged`), `channels.tier`
  (`core`/`watch`/`candidate`/`ignored`), `decisions.kind`
  (`dismiss`/`promote_core`/`ignore_channel`/`confirm`/`done`).
- **Paths** — `~/.alfredo/`, `alfredo.local.toml`, `alfredo-work.local.toml`.

## 3. Scope of work

### 3.1 Code language (behavior-neutral)
Translate to English across `alfredo/**` and `tests/**`:
- All Spanish comments and docstrings.
- All CLI `help=` strings (e.g. `"corre el pipeline"` → `"run the pipeline"`).
- Spanish local identifiers (e.g. `nuevos` → `new_count`) — renamed
  consistently with all references, including tests.
- Spanish test strings/comments (test *data* like Spanish message bodies that
  exercise the Spanish classifier may stay Spanish where it represents real
  Spanish input; translate only test prose/comments, not Spanish fixtures that
  model Spanish messages).

### 3.2 Category enum → English (Approach A: translate the keyword everywhere)
Internal category vocabulary becomes English everywhere — code, fixtures, tests,
**and the prompts' emitted output keyword**:

| Spanish | English | Stored in DB? |
|---|---|---|
| `accion` | `action` | yes |
| `aviso` | `notice` | yes |
| `dudoso` | `uncertain` | yes |
| `seguimiento` | `followup` | yes (work) |
| `ruido` | `noise` | no (discarded at classify time) |

- **Personal prompts** (`classifier_prompt.md`, `deduper_prompt.md`): prose,
  examples, and output language **stay Spanish**. Only the structured JSON
  output keyword changes (`"kind": "accion"` → `"kind": "action"`). No
  normalization shim.
- **Work prompts** (`classifier_work_prompt.md`, `classifier_answered_prompt.md`,
  `classifier_followup_prompt.md`): tokens → English (prose already English).
- Code touch points include `classifier._STATUS`, the `kind` default in
  `classifier.classify`, and `store.py` queries
  (`kind='seguimiento'`, `kind IN ('accion','seguimiento','dudoso')`).

### 3.3 Live DB migration (one-time, on user's machine)
Both live DBs hold Spanish `items.kind` values. Migrate the **stored** values:

```sql
-- run against BOTH ~/.alfredo/alfredo.db and ~/.alfredo/alfredo-work.db
UPDATE items SET kind='action'    WHERE kind='accion';
UPDATE items SET kind='notice'    WHERE kind='aviso';
UPDATE items SET kind='uncertain' WHERE kind='dudoso';
UPDATE items SET kind='followup'  WHERE kind='seguimiento';
```

Safety: **back up both `.db` files first** (timestamped copy). Record
before/after `kind` counts and assert the totals match (no rows lost, no
stragglers in old vocabulary). `noise` is not stored, so no row touches it.

Current live counts (read-only, for the assertion):
- `alfredo.db`: accion 29, aviso 48, dudoso 32
- `alfredo-work.db`: accion 43, aviso 1, dudoso 21, seguimiento 7

### 3.4 Design docs → English
Translate the ~15 Spanish docs under `docs/superpowers/{plans,specs}/` to
English (historical records; no functional impact). This spec is written in
English from the start.

## 4. Non-goals

- No change to runtime behavior, output language, classifier prose/examples,
  CLI interface, config-file format, or DB schema.
- No translation of Spanish that models real Spanish *input/output* (e.g.
  Spanish message fixtures, the Spanish persona prose in personal prompts,
  Spanish reminder/calendar output).

## 5. Testing & verification

1. **Full suite green** — `python -m pytest` (243 tests) passes after each
   logical chunk and at the end.
2. **Behavior parity** — `WORK_CONTEXT` renders unchanged; a spot classify on a
   sample Spanish message still yields Spanish `title`/`detail` with an English
   `kind`.
3. **Residual-Spanish sweep** — grep the tracked tree for the old enum tokens
   (`accion|aviso|ruido|dudoso|seguimiento`) and for common Spanish words in
   comments/docstrings; expect zero in code (Spanish remains only inside the
   personal prompt prose/examples and intentional Spanish input fixtures).
4. **Migration assertion** — sum of migrated `kind` counts == original totals in
   both DBs; zero rows left in old vocabulary.

## 6. Risks

- **DB migration touches live data** → mitigated by timestamped backups +
  count assertions + the fact that `kind` is the only column changing.
- **Identifier renames** → must update every reference (incl. tests); the test
  suite is the guardrail.
- **Prompt keyword change** → negligible drift; the model still reads Spanish
  prose and emits Spanish content, only the enum label is English.
