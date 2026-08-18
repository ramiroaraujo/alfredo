"""Work-track pipeline: collect (Slack) -> classify -> dedup -> store. No reminders/notifier yet."""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from alfredo import classifier, config, deduper, store
from alfredo.shell import run_cmd
from alfredo.sources import slack
from alfredo.work import answered
from alfredo.work import collector as work_collector
from alfredo.work import followup
from alfredo.work import notifier as work_notifier
from alfredo.work.context import WORK_CONTEXT, WORK_PROMPT


def run_work_pipeline(conn, *, token=None, http=slack._http, run=None, now=None,
                      broad: bool = False, notify: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    run = run or run_cmd

    cands = work_collector.collect_work(conn, token=token, http=http, now=now,
                                        seed_days=config.WORK_SEED_DAYS, broad=broad)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(cands, today=today, dismissed_hints=hints, run=run,
                                   prompt_path=WORK_PROMPT, context={"WORK_CONTEXT": WORK_CONTEXT},
                                   model=config.WORK_CLASSIFIER_MODEL)
    try:
        result = deduper.resolve(conn, cands, verdicts, run=run)
    except Exception as e:   # dedup down → insert without dedup, never crash the run
        print(f"deduper failed, inserting without dedup: {e}", file=sys.stderr)
        result = deduper.ResolveResult(new_items=verdicts, updates=[])
    res = store.apply_verdicts(conn, cands, result.new_items)
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
    store.advance_watermarks(conn, cands)

    # --- follow-up pass (awaiting-reply): Ramiro's own unanswered asks ---
    fopen, fclosed = 0, 0
    try:
        units = followup.collect_followups(conn, token=token, http=http, now=now,
                                           followup_days=config.WORK_FOLLOWUP_DAYS)
        fverdicts = followup.classify_followups(units, today=today, run=run,
                                                model=config.WORK_CLASSIFIER_MODEL)
        store.upsert_followups(conn, units, fverdicts)
        awaiting = {v.conv_key for v in fverdicts if v.awaiting}
        fopen = len(awaiting)
        fclosed = store.reconcile_followups(conn, awaiting)
    except Exception as e:   # follow-up pass must never bring down the incoming render
        print(f"follow-up pass failed: {e}", file=sys.stderr)

    # --- answered-action reconcile: incoming asks Ramiro has since answered → done.
    # Stale items (in the DM >= WORK_STALE_BUSINESS_DAYS weekdays, still open) get the
    # source check even without a reply from Ramiro; whatever stays open is re-listed. ---
    answered_closed = 0
    stale_ids: set = set()
    try:
        stale_ids = work_notifier.stale_item_ids(conn, now=now)
        aunits = answered.collect_answered_candidates(conn, token=token, http=http,
                                                      no_reply_ok_ids=stale_ids)
        averdicts = answered.classify_answered(aunits, today=today, run=run,
                                               model=config.WORK_CLASSIFIER_MODEL)
        resolved = [v.item_id for v in averdicts if v.resolved]
        answered_closed = store.reconcile_answered(conn, resolved)
    except Exception as e:   # a network/classifier failure must not bring down the run
        print(f"answered-action pass failed: {e}", file=sys.stderr)

    # --- notifier pass: posts items to the self-DM and reconciles reactions ---
    notify_res = {"posted": 0, "reposted": 0, "done": 0, "dismissed": 0, "annotated": 0}
    if notify:
        try:
            notify_res = work_notifier.notify_work(conn, token=token, http=http,
                                                   stale_ids=stale_ids)
        except Exception as e:   # a network failure must not bring down the run
            print(f"notifier pass failed: {e}", file=sys.stderr)

    return {"candidates": len(cands), "items": res["inserted"],
            "new_by_kind": res.get("new_by_kind"),
            "followups": fopen, "followups_closed": fclosed,
            "answered_closed": answered_closed, "notify": notify_res}
