# Alfredo

Alfredo is a personal assistant that watches your messaging channels, distills
what actually needs a personal reply or action, and keeps a to-do list in
**SQLite** as the source of truth. It runs on a schedule via launchd. The idea:
the equivalent of a daily standup over your inboxes → action items.

It has two tracks:

- **Personal track** — WhatsApp + personal Gmail → de-duplicated action items
  pushed to **Apple Reminders**, plus dated events synced to a dedicated
  **Google Calendar**. Output is rendered in Spanish.
- **Work track** — Slack DMs, @mentions, and awaiting-reply follow-ups → a
  self-DM digest with reaction-to-done reconciliation. Output is rendered in
  English.

Classification is done by Claude (`claude -p`), driven by per-track prompts.

## How it works

```
collector → classifier (claude) → deduper → store (SQLite) → notifier / reminders / calendar
```

- **collector** pulls recent messages per channel (WhatsApp via `wacli`, Gmail
  via `gws`, Slack via the Web API).
- **classifier** labels each message `action` / `notice` / `noise` / `uncertain`
  (the work track also uses `followup`) and extracts dates, times, amounts, and
  who it concerns.
- **deduper** merges semantically-equivalent items.
- **store** is the SQLite source of truth (`~/.alfredo/*.db`).
- **notifier / reminders_sync / calendar_sync** render the output to the
  WhatsApp self-note, Apple Reminders, and Google Calendar.

## Configuration

Private data (contacts, JIDs, identities, tokens) lives **outside the repo** in
`~/.alfredo/*.local.toml` and environment variables — the repo ships no personal
data. See `alfredo/config.py` for the keys each track reads.

## Layout

```
alfredo/              # the package: collector, classifier, deduper, store, sources/, work/
alfredo/*_prompt.md   # classifier/deduper prompts (the personal prompts are Spanish by design)
scripts/              # launchd wrappers + plists for the scheduled runs
tests/                # pytest suite
docs/superpowers/     # design specs + implementation plans
```

## Development

```bash
python -m pytest             # run the test suite
python -m alfredo run        # run the personal pipeline once
python -m alfredo work run   # run the work pipeline once
```

A note on language: the codebase, comments, and tooling are in English. The
**personal** track intentionally renders its output in Spanish (its prompts are
Spanish and tuned for Spanish messages); the **work** track renders in English.
