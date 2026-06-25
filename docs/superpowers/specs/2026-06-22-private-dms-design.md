# Alfredo — Action items from private 1:1 messages (Phase 5) — Design

> Capture action items from private WhatsApp DMs (e.g. "Chico Uno's June pilates fee"),
> with a fine-grained criterion so as not to turn every request into a task. Whitelist of known contacts +
> Ramiro's own acknowledgement as a signal. Date: 2026-06-22.

## 1. Problem

Today `discovery.py` only registers `kind == "group"` chats; **private DMs** (`kind == "dm"`,
jid `@s.whatsapp.net`) are never discovered or collected. Real requests that arrive privately are lost
(e.g. a parent from school: "reminder for Chico Uno's June pilates fee", and Ramiro
replies "hoy te paso, 63?"). There are ~113 DMs: sending them all to the classifier is expensive and an
unnecessary privacy expansion. A **fine-grained criterion** is needed: capture what's relevant (people from school /
concrete requests Ramiro acknowledges) without "anyone who asks for something" becoming a task.

## 2. Decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| Which DMs get collected | privacy + cost | **Whitelist by contact name** (`private_contacts` in the local toml; case-insensitive substring match against the chat's `name`). Non-whitelisted DMs are NOT registered or collected. |
| Relationship context | who is who | **`people_map`** in the local toml (free text, like `family_map`): "Contact One = Chica Uno's mom; Contact Two = Chico Dos's mom, friend of Hijo Uno", etc. Injected into the classifier. |
| Acknowledgement signal | confirm it's a task | In DMs, **include Ramiro's `FromMe` messages** as context (labeled "Ramiro (vos)"). In groups they are still ignored. The classifier uses them as a commitment signal ("hoy te paso", "paso a buscar"), never as a source of action. |
| Classifier criterion | don't grab everything | Conservative: in DMs, action ONLY if it's a concrete, familiar request (pay, bring, pick up, confirm, send) with known context (whitelist/people_map/"X's mom"/kids' names) or with Ramiro's ack. Vague/social request → noise. |
| Tier of whitelisted DMs | collection | **`watch`** (collected by `collect_new`). Different from new groups that come in as `candidate` (not collected until promoted): a whitelisted DM is trusted, collected right away. |
| Backfill | bring in the old stuff | Populate the whitelist in the toml + `alfredo run` (new DMs have no watermark → sweep `SEED_DAYS`=30 days). No new command. |

## 3. Architecture

### 3.1 Config (`config.py`)

- `private_contacts() -> list[str]` — `load_local().get("private_contacts", [])`. Name fragments.
- `people_map() -> str` — `load_local().get("people_map", "")`. Relationship context for the prompt.

### 3.2 Discovery (`discovery.py`)

`discover_whatsapp_channels` now handles DMs in addition to groups:
- `kind == "group"` → tier `candidate` (same as today).
- `kind == "dm"` and the chat's `name` matches the whitelist (case-insensitive substring against
  `private_contacts`) → tier `watch` (collected).
- anything else (`dm` non-whitelisted, `broadcast`) → ignored (not registered).
- Existing ones are skipped (same as today).

Helper `_name_whitelisted(name, whitelist) -> bool`: `bool(name) and any(w in name.lower() for w in whitelist)`.

### 3.3 Collector (`sources/whatsapp.py`)

`collect_whatsapp` distinguishes DM vs group by the jid suffix: `is_dm = ext_id.endswith("@s.whatsapp.net")`.
- Groups: ignores `FromMe` (current behavior, no changes).
- DMs: **includes** `FromMe` as candidates, with `sender = "Ramiro (vos)"` (ack context).
- `Revoked` is still ignored in both. Messages without text are skipped.

### 3.4 Classifier (`classifier.py` + `classifier_prompt.md`)

- `build_prompt` injects the new placeholder `{{PEOPLE_MAP}}` with `config.people_map()`.
- The prompt adds a **"Private messages (1:1)"** section:
  - These are DMs from known contacts (see people_map). Extract action ONLY if it's a concrete request
    for something familiar (pay a fee/installment, take/pick up a kid, confirm attendance, send something).
  - Vague, social, or anything that doesn't imply a concrete action by Ramiro → noise.
  - "Ramiro (vos)" messages are context: if Ramiro has already committed ("hoy te paso", "dale paso
    a buscar"), it's a strong signal that the request is a real action. NEVER emit an action whose `ref` is
    a message from Ramiro; attribute the action to the contact's message.
  - "X's mom/dad" and kids' names from people_map = school context (relevant).

### 3.5 Flow and backfill

No structural changes in `run_pipeline`: discovery (now adds whitelisted DMs) → collect (collects them,
with Ramiro's context) → classify → deduper → store → reminders_sync → notify. DM items are normal
`kind='action'`: they get deduped, pushed to Reminders with enriched notes (Phase 4:
"vía \<contact\> · dd/mm HH:MM").

Backfill: populate `private_contacts` + `people_map` in `~/.alfredo/alfredo.local.toml` and run
`alfredo run`. Since new DMs have no watermark, `collect_new` sweeps `SEED_DAYS`=30 days.

## 4. Privacy and conservatism

- Only DMs from contacts **explicitly whitelisted** by Ramiro are sent to the classifier. The other
  ~113 DMs are never read nor sent to claude.
- The whitelist and the people_map (PII: contact names, children, relationships) live ONLY in the untracked
  local toml. None of that goes into the repo or the tests (tests are 100% synthetic).
- The classifier is conservative in DMs: faced with a vague request or one without known context, noise. Better to lose
  a fuzzy request than to fill the list with spurious tasks.

## 5. Testing (fakes, no PII)

- `config.private_contacts` / `people_map`: empty default; override from toml.
- `discovery`: DM whose name matches the whitelist → registered as tier `watch`; non-whitelisted DM → not
  registered; group → `candidate` (no changes); broadcast → ignored.
- `collect_whatsapp`: for jid `@s.whatsapp.net` includes `FromMe` (sender "Ramiro (vos)"); for
  `@g.us` ignores them (regression). `Revoked` ignored in both.
- `classifier.build_prompt`: injects `{{PEOPLE_MAP}}`; placeholder resolved.
- (Optional) a light integration test: a whitelisted DM with a request + Ramiro's ack → 1 action
  attributed to the contact's message, not Ramiro's.

## 6. Out of scope (Phase 5)

- Collecting non-whitelisted DMs (discarded for privacy/cost; the whitelist is extensible by Ramiro).
- Automatically resolving name→JID or auto-populating the whitelist (Ramiro curates it; the backfill can
  propose candidates by looking at the DM names, but the decision is his).
- Ack detection via NLP outside the classifier (the classifier itself infers it from context).
- Private messages that aren't 1:1 (broadcast, etc.).

## 7. Relationship to previous phases

Reuses the whole pipeline (Phase 1), the dedup (Phase 3) and the time-enriched notes (Phase 4). The only
collection change is to broaden discovery+collector to whitelisted DMs and include Ramiro's context.
