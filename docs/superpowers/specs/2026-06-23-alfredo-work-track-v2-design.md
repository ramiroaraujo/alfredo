# Alfredo — Work track v2 (follow-ups + two-pass cadence + perf) — Design

> Extends the Slack work track (Plan 1, merged-ready on `alfredo-work-track`) with three things the first
> live run made necessary: **awaiting-reply follow-up detection** (action items where Ramiro is waiting on
> someone — "chase them"), a **3–4×/day two-pass cadence** so nothing pending is lost, and a **perf
> foundation** (Opus classifier + parallel chunks + bounded windows) that keeps a strong model practical.
> Language: English (work context). Date: 2026-06-23.

## 1. Problem / motivation

The first real `alfredo work run` (verification, 2026-06-23) proved the Slack track works and produces good
work action items — but surfaced three gaps:

1. **It only sees messages directed *at* Ramiro.** A whole class of action item is invisible: **Ramiro's
   own unanswered asks** — e.g. a DM to Mario ("how do I test the kiosk flow / what URL?") that got only a
   non-answer ("Perfect"), or a thread to Toni followed up twice ("got compliance approval?") with no
   resolution. The action is to **follow up / insist**. The current design *structurally forbids* this:
   `apply_verdicts` never creates an item from a `SELF_SENDER` message.
2. **One batch/day isn't enough.** Pending follow-ups and incoming asks need catching multiple times a day.
3. **Strong-model runs are slow + were flaky.** Each 50-message chunk took ~3–5 min (the model "thinks"
   ~3 min before output); a 30-day seed ≈ ~3 h. Real Slack data also tripped transient `claude -p` exit-1s
   and empty/non-JSON results. (The transient-retry + skip-bad-chunk robustness fixes already landed:
   commits `03e9f61`, `6c92b70`.)

Volume reality: ~2084 messages / 30 days, mostly DM backlog. So windows must be bounded and the engine fast.

## 2. Decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| New item class | follow-ups | **`seguimiento`** kind: "you're waiting on someone → chase them." Sourced from Ramiro's own unanswered asks. |
| Follow-up scope | where to look | **Broadest**: DMs + threads Ramiro is in + his channel asks. Found via `search.messages from:@you`. |
| Follow-up timing | when it fires | **Immediately** when an ask sits unanswered (incl. a non-answer); **urgency grows with age**. |
| Follow-up granularity | dedup | **One open `seguimiento` per conversation/thread** (keyed by conversation). Two different asks in one DM collapse to one item (accepted). |
| Follow-up lifecycle | resolve | **Reconcile each rescan**: when the counterparty finally replies adequately → auto-`done`. (ClickUp-reconcile pattern.) |
| `SELF_SENDER` guard | conflict | **Keep it for the incoming pass.** The follow-up pass is a **separate store path** that intentionally creates items from Ramiro's own messages; it never goes through `apply_verdicts`. |
| Cadence | frequency | **3–4×/day recurring pass** (incoming incremental + follow-up rescan) **+ one daily broad re-eval**. Via a LaunchAgent like `wacli-sync`. |
| Model | quality vs speed | **Opus** for the work classifier via config knob `WORK_CLASSIFIER_MODEL` (default Opus; dial to Sonnet for speed). Personal flow stays Sonnet 4.6. |
| Throughput | perf | **Parallelize chunks** — run several `claude -p` calls concurrently (cap ~8) instead of sequentially. |
| Windows | volume | **Bounded**: first seed 7 days (not 30); daily broad re-eval 7 days; follow-up scan 14 days; no full-DM-backlog sweep. |
| Build order | risk | **Perf first**, then follow-ups, then cadence — perf unblocks a practical render immediately. |

## 3. Architecture

Three increments (separate plans, §4). Shared engine reused; the personal flow stays unchanged.

### 3.1 Perf foundation (Plan v2-1)

- **Model knob.** `classifier.classify(..., model=None)` (default `config.CLASSIFIER_MODEL`); `_classify_chunk`
  passes it to `claude -p --model`. New `config.WORK_CLASSIFIER_MODEL` (default `"claude-opus-4-8"`, env-
  overridable via `ALFREDO_WORK_MODEL`). The work pipeline passes `model=config.WORK_CLASSIFIER_MODEL`.
  Backward-compatible: personal callers omit `model` → unchanged. (Exact CLI model id verified in the plan.)
- **Parallel chunks.** `classify` runs chunks via a `ThreadPoolExecutor(max_workers=_CLASSIFY_CONCURRENCY)`
  (`=8`), collecting results in input order. Each `_classify_chunk` is already independent and self-healing
  (retry + skip-bad-chunk). I/O-bound (subprocess), so threads are correct. A small pass ≈ one chunk's wall-
  clock; a 42-chunk broad seed ≈ ~6 waves ≈ ~30 min on the strong model.
- **Bounded windows.** `config.WORK_SEED_DAYS` (=7) used by the work collector instead of the personal
  `SEED_DAYS=30`; `config.WORK_FOLLOWUP_DAYS` (=14).
- **Deliverable:** a complete real `alfredo work run` render on the strong model, in minutes.

### 3.2 Follow-up / awaiting-reply detection (Plan v2-2)

The new feature. A **per-conversation** analysis, distinct from the incoming flat-message classifier.

- **Collection** (`sources/slack.py` + a follow-up collector):
  - `search.messages` query `from:<@U00000000> after:<today-WORK_FOLLOWUP_DAYS>` → Ramiro's recent
    messages across DMs, threads, and channels (the broadest scope, uniformly).
  - For each, identify the conversation (`channel` id + `thread_ts` if threaded) and fetch what came
    **after** his message: `conversations.replies` for threads, else `conversations.history(oldest=his_ts)`.
    Enough tail to judge whether/what the counterparty replied.
  - Group by conversation/thread → one analysis unit per conversation (his ask(s) + subsequent messages).
- **Follow-up classifier** (`classifier_followup_prompt.md`, Opus): per conversation returns
  `{awaiting: bool, who, topic, since_ts, urgency, reason}`. `awaiting=true` ⇢ his ask wasn't adequately
  answered/delivered (a non-answer or topic-change still counts as awaiting); `false` ⇢ answered, delivered,
  or not actually an ask. Runs parallelized like the incoming classifier.
- **Store** (`store.upsert_followups` + `store.reconcile_followups`, a path **separate from
  `apply_verdicts`**):
  - One synthetic channel `slack:followups` (kind `slack`, tier `core`). Each awaiting conversation →
    upsert one open `seguimiento` item, `source_ref = "<channel_id>:<thread_ts|root>"` (unique per
    conversation), `kind='seguimiento'`, `who`=who he's waiting on, `title`="Follow up with \<who\> re:
    \<topic\>", `urgency` from age of `since_ts`.
  - **Clickable link (hard requirement).** `source_ref` is an internal dedup/reconcile key only — never
    surfaced. Separately, every `seguimiento` item MUST carry a clickable `ext_url` =
    `chat.getPermalink(channel, <his ask's ts>)`, Slack's deep link to that exact message. Clicking it opens
    the specific DM/thread reference. The follow-up collector resolves this permalink at upsert time.
  - **Reconcile**: existing open `seguimiento` items whose conversation is no longer in the awaiting set
    (now answered or dropped) → auto-`done` (+ `decisions` audit row).
- **Schema**: `items.kind` gains the value `seguimiento` (TEXT column — no DDL change). The `slack:followups`
  channel is created on first run (like `slack:mentions`).
- **`SELF_SENDER`**: untouched. Follow-up items are written only by `upsert_followups`/`reconcile_followups`,
  which intentionally key off Ramiro's own messages; the incoming `apply_verdicts` guard still drops his
  messages from the incoming flow.

### 3.3 Two-pass cadence & scheduling (Plan v2-3)

- **Recurring pass** = `alfredo work run`: incremental incoming classification (watermark-bounded new
  messages directed at Ramiro) **+** follow-up rescan (his asks, last `WORK_FOLLOWUP_DAYS`) + reconcile.
  Cheap & fast (parallel + small windows).
- **Broad re-eval** = `alfredo work run --broad`: once daily, re-reads a **fixed 7-day** incoming lookback
  (`WORK_SEED_DAYS`) from scratch — not watermark-bounded — to catch anything the incremental passes missed
  (edited-late, threaded-late, mis-skipped) + full 14-day follow-up rescan.
- **Scheduling**: a LaunchAgent mirroring `com.ramiroaraujo.wacli-sync` — `work run` at ~09/13/17/20h and
  `work run --broad` once daily (e.g. 07:00). (Install/closeout is a user-gated step, like prior phases.)

## 4. Build order (separate plans)

1. **v2-1 Perf foundation** — model knob (Opus) + parallel chunks + bounded windows. Small; ends with a
   complete real render on the strong model (closes the verification loop).
2. **v2-2 Follow-up detection** — search-my-asks collector + per-conversation Opus follow-up classifier +
   `seguimiento` upsert/reconcile + `slack:followups` channel, wired into `work run`.
3. **v2-3 Cadence/scheduling** — `--broad` mode + LaunchAgent (3–4×/day + daily broad) + closeout.

Each plan produces working, independently-testable software. Tests stay 100% synthetic (mocked HTTP +
mocked `claude -p`); tokens from env only.

## 5. Already landed (live-run robustness, on `alfredo-work-track`)

- Per-chunk **retry** of `claude -p` on transient failure (commit `03e9f61`).
- **Skip-bad-chunk**: empty/non-JSON result is retried then the chunk is skipped (logged), never aborting
  the run; real `is_error` (e.g. credit) still propagates (commit `6c92b70`).

These are model-agnostic and benefit the personal flow too. v2 builds on top.

## 6. Out of scope (later)

- Presentation/notifier (Reminders vs a "Work" list vs dashboard) — still deferred.
- Real-time Slack (socket mode) — batch only.
- Willow Gmail (original Plan 2) and ClickUp (original Plan 3) — still planned; sequenced after v2 or in
  parallel, their own specs/plans.
- Follow-up detection for email/ClickUp — Slack only for now.
- ClickUp/Slack **writes** (sending the follow-up nudge automatically) — read-only; the item reminds Ramiro
  to send it himself.

## 7. Relationship to Plan 1 & the personal track

Reuses everything from Plan 1 (sources/slack, work DB/config/CLI, work classifier, store, watermarks) plus
the shared engine. Adds: a model param + parallelism + window knobs to the shared classifier (backward-
compatible), a follow-up collector + classifier + the `seguimiento` store path, and the cadence layer.
Personal DB, prompt, notifier, Reminders sync, and model (Sonnet) are not modified.
