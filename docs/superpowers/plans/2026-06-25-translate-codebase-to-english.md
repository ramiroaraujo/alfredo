# Translate Codebase to English — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Translate the Spanish codebase (comments, docstrings, CLI help, identifiers, the category enum, and design docs) to English while keeping runtime behavior bit-identical (personal track stays Spanish, work track stays English).

**Architecture:** Behavior-preserving refactor. The existing 243-test suite is the regression guard — every task ends with `python -m pytest` green plus a residual-Spanish sweep over its scope. The category enum is renamed end-to-end first (code + prompts + fixtures + tests) and the two live SQLite DBs are migrated to match, then the remaining prose is translated file-cluster by file-cluster (parallelizable), then a final whole-tree verification.

**Tech Stack:** Python 3.14, pytest, SQLite (`~/.alfredo/alfredo.db`, `~/.alfredo/alfredo-work.db`), Claude CLI classifier, prompt `.md` files.

## Global Constraints

- **Run tests with** `python -m pytest -q` from repo root (NOT `pytest` — needs cwd on `sys.path`). Use `.venv/bin/python -m pytest -q`.
- **Bit-identical behavior.** No change to runtime behavior, output language, CLI interface, config-file format, or DB schema.
- **Do NOT touch (external contracts):** DB column names; TOML keys (`own_jid`, `family_map`, `people_map`, `channels`, `gmail_account_index`, `private_contacts`, `slack_user_id`, `slack_workspace`, `work_email`, `work_name`, `slack_handle`); CLI subcommand names (`run`, `seed`, `channels`, `items`, `item`, `dedupe`, `backfill-refs`, `work`) and arg choices (`set`, `done`, `dismiss`); already-English enum values (`items.status`: `pending_review`/`open`/`done`/`dismissed`/`merged`; `channels.tier`: `core`/`watch`/`candidate`/`ignored`; `decisions.kind`: `dismiss`/`promote_core`/`ignore_channel`/`confirm`/`done`); paths (`~/.alfredo/`, `*.local.toml`).
- **Keep Spanish where it is input/output, not code:** the personal prompts' prose, examples, and Spanish output language (`classifier_prompt.md`, `deduper_prompt.md`); Spanish message bodies and Spanish expected `title`/`detail` in test fixtures (they model real Spanish input/output).
- **Category enum mapping (canonical):** `accion`→`action`, `aviso`→`notice`, `dudoso`→`uncertain`, `seguimiento`→`followup`, `ruido`→`noise`. The accented Spanish prose words `acción`/`acciones` are NOT the enum token — never touch them.
- **Commit style:** end commit messages with the Co-Authored-By + Claude-Session trailers (per repo convention). Commit only the files named in the task.

---

### Task 1: Translate the category enum end-to-end

Behavior-sensitive and coupled — do this atomically so the suite never goes red mid-rename. Touches code, fixtures, tests, and all prompts together.

**Files (all that contain a Spanish enum token — verify with the grep in Step 1):**
- Modify code: `alfredo/classifier.py`, `alfredo/store.py`, `alfredo/deduper.py`, `alfredo/notifier.py`, `alfredo/reminders_sync.py`, `alfredo/backfill.py`, `alfredo/cli.py`, `alfredo/sources/whatsapp.py`, `alfredo/sources/slack.py`, `alfredo/work/answered.py`, `alfredo/work/collector.py`, `alfredo/work/notifier.py`, `alfredo/work/pipeline.py`, `alfredo/schema.sql` (comment only)
- Modify prompts: `alfredo/classifier_prompt.md`, `alfredo/deduper_prompt.md`, `alfredo/classifier_work_prompt.md`, `alfredo/classifier_answered_prompt.md`, `alfredo/classifier_followup_prompt.md`
- Modify fixtures/tests: `tests/fixtures/classifier_result.json` and every `tests/test_*.py` containing a token

- [ ] **Step 1: Enumerate the exact file set**

Run:
```bash
cd /Users/ramiroaraujo/Development/alfredo
git ls-files 'alfredo/*' 'tests/*' | tr '\n' '\0' | xargs -0 grep -lE '\b(accion|aviso|ruido|dudoso|seguimiento)\b' 2>/dev/null
```
Expected: the file list above. Note any extras and include them.

- [ ] **Step 2: Mechanically replace tokens in code + fixtures + tests**

Word-boundary replace (does NOT match accented `acción`):
```bash
cd /Users/ramiroaraujo/Development/alfredo
git ls-files 'alfredo/*.py' 'alfredo/**/*.py' 'alfredo/schema.sql' 'tests/*' | tr '\n' '\0' | xargs -0 perl -pi -e '
  s/\baccion\b/action/g;
  s/\baviso\b/notice/g;
  s/\bdudoso\b/uncertain/g;
  s/\bseguimiento\b/followup/g;
  s/\bruido\b/noise/g;
'
```

- [ ] **Step 3: Edit the 5 prompt files by hand (Approach A)**

In each prompt, replace the category **keyword** (`accion`/`aviso`/`ruido`/`dudoso`/`seguimiento`) with its English equivalent, keeping it quoted where it was quoted. In the **personal** prompts (`classifier_prompt.md`, `deduper_prompt.md`) leave ALL surrounding Spanish prose, examples, and output-language instructions intact — only the category label becomes English (e.g. `- "accion": requiere algo de Ramiro…` → `- "action": requiere algo de Ramiro…`). In the **work** prompts the prose is already English; just swap the keyword (e.g. `"kind": "accion|aviso|ruido|dudoso"` → `"kind": "action|notice|noise|uncertain"`). Re-grep each prompt afterward to confirm no Spanish token remains as a keyword:
```bash
grep -nE '\b(accion|aviso|ruido|dudoso|seguimiento)\b' alfredo/*_prompt.md
```
Expected: empty.

- [ ] **Step 4: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (all 243). If a test fails on a literal mismatch, it means a token appears in a test assertion but not its paired mock (or vice-versa) — fix by replacing the token consistently within that test. Do NOT change behavior to make a test pass.

- [ ] **Step 5: Verify no enum token left in tracked code**

Run:
```bash
git ls-files 'alfredo/*' 'tests/*' | tr '\n' '\0' | xargs -0 grep -nE '\b(accion|aviso|ruido|dudoso|seguimiento)\b' 2>/dev/null
```
Expected: empty.

- [ ] **Step 6: Commit**

```bash
git add alfredo tests
git commit -m "refactor: translate category enum to English (action/notice/uncertain/followup/noise)"
```

---

### Task 2: Migrate the two live SQLite databases

Operational step on the user's machine (no git change). Must run after Task 1 so the running app's English enums match stored data.

**Files:** `~/.alfredo/alfredo.db`, `~/.alfredo/alfredo-work.db` (live data — not in repo)

- [ ] **Step 1: Back up both DBs (timestamped)**

```bash
ts=$(date +%Y%m%d-%H%M%S)
cp ~/.alfredo/alfredo.db      ~/.alfredo/alfredo.db.bak-$ts
cp ~/.alfredo/alfredo-work.db ~/.alfredo/alfredo-work.db.bak-$ts
ls -la ~/.alfredo/*.bak-$ts
```
Expected: two backup files exist.

- [ ] **Step 2: Record before-counts**

```bash
for db in ~/.alfredo/alfredo.db ~/.alfredo/alfredo-work.db; do echo "--- $db ---"; sqlite3 "$db" "select kind,count(*) from items group by kind order by kind;"; done
```
Expected (today's snapshot): alfredo.db → accion 29, aviso 48, dudoso 32; alfredo-work.db → accion 43, aviso 1, dudoso 21, seguimiento 7. Note the actual totals.

- [ ] **Step 3: Migrate in a transaction per DB**

```bash
for db in ~/.alfredo/alfredo.db ~/.alfredo/alfredo-work.db; do
  sqlite3 "$db" "BEGIN;
    UPDATE items SET kind='action'    WHERE kind='accion';
    UPDATE items SET kind='notice'    WHERE kind='aviso';
    UPDATE items SET kind='uncertain' WHERE kind='dudoso';
    UPDATE items SET kind='followup'  WHERE kind='seguimiento';
  COMMIT;"
done
```

- [ ] **Step 4: Assert no old vocabulary remains and totals match**

```bash
for db in ~/.alfredo/alfredo.db ~/.alfredo/alfredo-work.db; do
  echo "--- $db ---"
  echo "stragglers:"; sqlite3 "$db" "select count(*) from items where kind in ('accion','aviso','dudoso','seguimiento','ruido');"
  sqlite3 "$db" "select kind,count(*) from items group by kind order by kind;"
done
```
Expected: stragglers = 0 for both; new counts map 1:1 to the before-counts (action==old accion, notice==old aviso, uncertain==old dudoso, followup==old seguimiento). If anything is off, restore from the `.bak-$ts` file and investigate.

---

### Task 3: Translate `alfredo/` core modules to English

Behavior-neutral prose/identifier translation. Parallelizable with Tasks 4–7 (disjoint files; enum already done in Task 1).

**Files:** every `.py` directly under `alfredo/` plus `alfredo/schema.sql`:
`config.py`, `db.py`, `store.py`, `classifier.py`, `deduper.py`, `collector.py`, `discovery.py`, `reminders.py`, `reminders_sync.py`, `notifier.py`, `calendar_sync.py`, `backfill.py`, `cli.py`, `shell.py`, `seeds.py`, `schema.sql`, `__main__.py`, `__init__.py`

- [ ] **Step 1: Translate comments, docstrings, CLI `help=` strings, and Spanish identifiers**

For each file: translate Spanish comments and docstrings to English; translate every CLI `help=`/`description=` string in `cli.py` (e.g. `"corre el pipeline"`→`"run the pipeline"`, `"siembra canales y corre la ventana inicial"`→`"seed channels and run the initial window"`, etc.); rename Spanish local identifiers to English, updating every reference. Known identifier: `nuevos` → `new_count` in `seeds.py` (returned by `seed_channels`) and `cli.py` (its caller) — rename in both. Sweep each file for any other Spanish identifier and rename consistently. Keep `schema.sql` column definitions identical; translate only its `--` comments.

- [ ] **Step 2: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (all 243).

- [ ] **Step 3: Residual-Spanish sweep over scope**

Run:
```bash
git ls-files 'alfredo/*.py' 'alfredo/schema.sql' | tr '\n' '\0' | xargs -0 grep -nE '[áéíóúñ¿¡]|#.*\b(el|la|los|las|que|para|con|del|una|por|según|también|corre|canal|fecha)\b' 2>/dev/null
```
Expected: empty (or only deliberate non-issues you can justify). Fix anything real.

- [ ] **Step 4: Commit**

```bash
git add alfredo/*.py alfredo/schema.sql
git commit -m "refactor: translate alfredo/ core modules to English (comments/docstrings/help/identifiers)"
```

---

### Task 4: Translate `alfredo/sources/` to English

**Files:** `alfredo/sources/base.py`, `whatsapp.py`, `gmail.py`, `slack.py`, `media.py`, `__init__.py`

- [ ] **Step 1: Translate comments and docstrings to English** (same rules as Task 3; rename any Spanish identifiers consistently).

- [ ] **Step 2: Run the full suite** — `.venv/bin/python -m pytest -q` → PASS.

- [ ] **Step 3: Residual-Spanish sweep**

Run:
```bash
git ls-files 'alfredo/sources/*.py' | tr '\n' '\0' | xargs -0 grep -nE '[áéíóúñ¿¡]|#.*\b(el|la|los|las|que|para|con|del|una|por|mensaje|página|propio)\b' 2>/dev/null
```
Expected: empty.

- [ ] **Step 4: Commit**

```bash
git add alfredo/sources
git commit -m "refactor: translate alfredo/sources to English"
```

---

### Task 5: Translate `alfredo/work/` to English

**Files:** `alfredo/work/collector.py`, `context.py`, `pipeline.py`, `followup.py`, `answered.py`, `notifier.py`, `__init__.py`

- [ ] **Step 1: Translate comments and docstrings to English** (e.g. `work/notifier.py` docstring "postea items abiertos a la self-DM…", `work/pipeline.py` comments "un fallo de red no debe tirar abajo la corrida"). Rename any Spanish identifiers consistently. Leave `WORK_CONTEXT` logic untouched.

- [ ] **Step 2: Run the full suite** — `.venv/bin/python -m pytest -q` → PASS.

- [ ] **Step 3: Residual-Spanish sweep**

Run:
```bash
git ls-files 'alfredo/work/*.py' | tr '\n' '\0' | xargs -0 grep -nE '[áéíóúñ¿¡]|#.*\b(el|la|los|las|que|para|con|del|una|por|barrido|corrida|canal)\b' 2>/dev/null
```
Expected: empty.

- [ ] **Step 4: Commit**

```bash
git add alfredo/work
git commit -m "refactor: translate alfredo/work to English"
```

---

### Task 6: Translate `tests/` prose to English

Translate test comments, docstrings, and test-function names where Spanish. **Keep Spanish** message bodies and Spanish expected `title`/`detail` strings — they model real Spanish input/output the classifier must handle. (Enum tokens were already done in Task 1.)

**Files:** every `tests/test_*.py` and `tests/conftest.py`

- [ ] **Step 1: Translate test prose**

For each test file: translate Spanish comments/docstrings to English; rename Spanish test-helper identifiers consistently. Do NOT alter Spanish string literals that represent WhatsApp/Gmail message text or expected Spanish output (e.g. `"Cuota del kiosko vence el 25/06"`, expected `title="..."` in Spanish) — those are intentional Spanish fixtures.

- [ ] **Step 2: Run the full suite** — `.venv/bin/python -m pytest -q` → PASS.

- [ ] **Step 3: Sweep for Spanish in comments only** (string literals may stay Spanish)

Run:
```bash
git ls-files 'tests/test_*.py' 'tests/conftest.py' | tr '\n' '\0' | xargs -0 grep -nE '#.*[áéíóúñ¿¡]|#.*\b(el|la|que|para|con|del|una|por|mensaje|prueba|debería)\b' 2>/dev/null
```
Expected: empty (string-literal Spanish is allowed and won't match the `#` comment patterns).

- [ ] **Step 4: Commit**

```bash
git add tests
git commit -m "refactor: translate tests/ prose to English (keep Spanish input fixtures)"
```

---

### Task 7: Translate design docs to English

Behavior-neutral. Parallelizable. The Spanish docs under `docs/superpowers/`.

**Files:** all `docs/superpowers/plans/*.md` and `docs/superpowers/specs/*.md` that are Spanish (the 2026-06-25 translate-* spec is already English).

- [ ] **Step 1: List the docs**

Run: `git ls-files 'docs/superpowers/plans/*.md' 'docs/superpowers/specs/*.md'`

- [ ] **Step 2: Translate each doc to English**

Translate prose, headings, and Spanish inline notes to English. Leave code blocks, file paths, identifiers, and the (now-English) enum tokens as-is. These are historical records — translate faithfully, don't rewrite content.

- [ ] **Step 3: Sweep for residual Spanish**

Run:
```bash
git ls-files 'docs/superpowers/*' | tr '\n' '\0' | xargs -0 grep -lE '[áéíóúñ¿¡]' 2>/dev/null
```
Expected: empty (or only files where Spanish appears inside quoted example message text, which may stay).

- [ ] **Step 4: Commit**

```bash
git add docs/superpowers
git commit -m "docs: translate design docs to English"
```

---

### Task 8: Final whole-tree verification

- [ ] **Step 1: Full suite green** — `.venv/bin/python -m pytest -q` → PASS (243).

- [ ] **Step 2: Whole-tree residual-Spanish sweep**

Run:
```bash
git ls-files | grep -vE 'uv\.lock' | tr '\n' '\0' | xargs -0 grep -lE '[áéíóúñ¿¡]' 2>/dev/null
```
Expected: only `alfredo/classifier_prompt.md`, `alfredo/deduper_prompt.md` (intentional Spanish personal prompts) and any test files holding intentional Spanish input fixtures. Confirm each remaining hit is intentional; fix anything that is leftover code prose.

- [ ] **Step 3: Behavior parity spot-checks**

```bash
.venv/bin/python -c "from alfredo.work.context import WORK_CONTEXT; print(WORK_CONTEXT)"
```
Expected: unchanged English persona string.
Confirm the enum mapping is internally consistent:
```bash
.venv/bin/python -c "from alfredo.classifier import _STATUS; print(_STATUS)"
```
Expected: keys are English (`action`/`notice`/`uncertain`), no Spanish keys.

- [ ] **Step 4: Confirm DB ↔ code agreement** (post-migration)

```bash
for db in ~/.alfredo/alfredo.db ~/.alfredo/alfredo-work.db; do sqlite3 "$db" "select distinct kind from items;"; done
```
Expected: only English values (`action`/`notice`/`uncertain`/`followup`).

- [ ] **Step 5: (No commit — verification only.)** Report the final sweep output and test result.

---

## Self-Review notes

- **Spec coverage:** §3.1 code language → Tasks 3–6; §3.2 enum → Task 1; §3.3 DB migration → Task 2; §3.4 docs → Task 7; §5 verification → every task + Task 8; §2 external contracts → Global Constraints + per-task "do not touch".
- **Execution order:** Task 1 → Task 2 (sequential, behavior-sensitive). Tasks 3, 4, 5, 6, 7 are disjoint and parallelizable. Task 8 last.
- **No new behavior, no new tests** — this is a behavior-preserving refactor; the existing suite is the guard. Intentional deviation from the TDD template, which assumes new functionality.
