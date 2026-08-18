"""Alfredo CLI: run | seed | channels | items | item | dedupe | backfill-refs | backfill-audio | control."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from alfredo import backfill, calendar_sync, classifier, collector, db, deduper, discovery, notifier, reminders_sync, store
from alfredo.seeds import seed_channels
from alfredo.shell import run_cmd
from alfredo.sources import media
from alfredo.sources.base import Runner

_VALID_TIERS = {"core", "watch", "candidate", "ignored"}


def run_pipeline(conn, *, run: Runner = run_cmd, now=None, notify: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")

    discovery.discover_whatsapp_channels(conn, run=run)
    cands = collector.collect_new(conn, run=run, now=now)
    # Enrich attachments (PDF/image) with vision before classifying. Media with no
    # useful content is discarded here; watermarks advance over the ORIGINAL list
    # (`cands`) so we don't re-download the discarded ones on the next run.
    enriched = media.enrich(cands, run=run)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(enriched, today=today, dismissed_hints=hints, run=run)
    try:
        result = deduper.resolve(conn, enriched, verdicts, run=run)
    except Exception as e:   # dedup fails → degrade to inserting without dedup, don't crash
        print(f"deduper failed, inserting without dedup: {e}", file=sys.stderr)
        result = deduper.ResolveResult(new_items=verdicts, updates=[])
    res = store.apply_verdicts(conn, enriched, result.new_items)
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
        store.clear_calendar_synced(conn, u.item_id)   # reschedule → re-sync the event
    store.advance_watermarks(conn, cands)

    sync_res = {"pushed": 0, "done": 0, "dismissed": 0}
    try:
        sync_res = reminders_sync.sync(conn, run=run)
    except Exception as e:  # don't abort the pipeline if Reminders/TCC fails
        print(f"reminders_sync failed (Reminders permission?): {e}", file=sys.stderr)

    cal_res = {"created": 0, "updated": 0, "deleted": 0}
    try:
        cal_res = calendar_sync.sync(conn, run=run, now=now)
    except Exception as e:   # don't abort the pipeline if Calendar/permission fails
        print(f"calendar_sync failed: {e}", file=sys.stderr)

    notified = notifier.notify(conn, today=today,
                               new_by_kind=res.get("new_by_kind"), run=run) if notify else False
    return {"candidates": len(cands), "items": res["inserted"],
            "reminders": sync_res, "calendar": cal_res, "notified": notified}


def _run_work_pipeline(conn, **kw):   # indirection so tests can monkeypatch cli._run_work_pipeline
    from alfredo.work.pipeline import run_work_pipeline
    return run_work_pipeline(conn, **kw)


def _print_items(rows) -> None:
    for r in rows:
        due = f" vence {r['due_date']}" if r["due_date"] else ""
        q = f"  ❓ {r['agent_question']}" if r["agent_question"] else ""
        print(f"#{r['id']} [{r['status']}] {r['kind']}: {r['title']}{due}{q}")


def _cmd_run(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    res = run_pipeline(conn, notify=not args.no_notify)
    print(f"candidates={res['candidates']} new_items={res['items']} "
          f"notified={res['notified']}")
    return 0


def _cmd_seed(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    new_count = seed_channels(conn)
    print(f"seeded channels (new): {new_count}")
    if not args.no_run:
        res = run_pipeline(conn, notify=not args.no_notify)
        print(f"seed run: candidates={res['candidates']} new_items={res['items']}")
    return 0


def _cmd_channels(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    if args.action == "set":
        if args.set_tier not in _VALID_TIERS:
            print(f"invalid tier: {args.set_tier}")
            return 2
        conn.execute("UPDATE channels SET tier=?, updated_at=datetime('now') WHERE ext_id=?",
                     (args.set_tier, args.ext_id))
        conn.commit()
        print(f"{args.ext_id} → {args.set_tier}")
        return 0
    tiers = [args.tier] if args.tier else list(_VALID_TIERS)
    for r in db.channels_by_tier(conn, tiers):
        print(f"[{r['tier']:<10}] {r['kind']:<8} {r['ext_id']}  {r['name']}")
    return 0


def _cmd_items(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    if args.status:
        rows = conn.execute("SELECT * FROM items WHERE status=? ORDER BY due_date",
                            (args.status,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM items WHERE status IN ('pending_review','open') "
            "ORDER BY due_date").fetchall()
    _print_items(rows)
    return 0


def _cmd_item(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    if args.action not in ("done", "dismiss"):
        print("invalid action (done|dismiss)")
        return 2
    status = "done" if args.action == "done" else "dismissed"
    store.mark_item(conn, args.id, status)
    print(f"item #{args.id} → {status}")
    return 0


def _cmd_dedupe(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    n = deduper.dedupe_existing(conn)
    sync_res = {"pushed": 0, "done": 0, "dismissed": 0}
    try:
        sync_res = reminders_sync.sync(conn)
    except Exception as e:
        print(f"reminders_sync failed: {e}", file=sys.stderr)
    print(f"merged={n} reminders={sync_res}")
    return 0


def _cmd_backfill_refs(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    try:
        res = backfill.backfill_refs(conn)
    except Exception as e:
        print(f"backfill-refs failed: {e}", file=sys.stderr)
        return 1
    print(f"source_ts_filled={res['source_ts_filled']} "
          f"resynced={res['resynced']}")
    return 0


def _cmd_backfill_audio(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    try:
        res = backfill.backfill_audio(conn, days=args.days)
    except Exception as e:
        print(f"backfill-audio failed: {e}", file=sys.stderr)
        return 1
    try:
        reminders_sync.sync(conn)
    except Exception as e:
        print(f"reminders_sync failed: {e}", file=sys.stderr)
    try:
        calendar_sync.sync(conn)
    except Exception as e:
        print(f"calendar_sync failed: {e}", file=sys.stderr)
    print(f"audios={res['audios']} items={res['items']}")
    return 0


def _cmd_work_run(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    res = _run_work_pipeline(conn, broad=args.broad, notify=not args.no_notify)
    n = res.get("notify") or {}
    print(f"candidates={res['candidates']} new_items={res['items']} "
          f"followups={res['followups']} closed={res['followups_closed']} "
          f"answered={res.get('answered_closed', 0)} "
          f"posted={n.get('posted', 0)} reposted={n.get('reposted', 0)} "
          f"done={n.get('done', 0)} dismissed={n.get('dismissed', 0)}")
    return 0


def _cmd_work_items(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    if args.status:
        rows = conn.execute("SELECT * FROM items WHERE status=? ORDER BY due_date",
                            (args.status,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM items WHERE status IN ('pending_review','open') "
                            "ORDER BY due_date").fetchall()
    _print_items(rows)
    return 0


def _cmd_work_channels(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    tiers = [args.tier] if args.tier else list(_VALID_TIERS)
    for r in db.channels_by_tier(conn, tiers):
        print(f"[{r['tier']:<10}] {r['kind']:<8} {r['ext_id']}  {r['name']}")
    return 0


def _cmd_control(args) -> int:
    from alfredo.control import daemon
    if args.once:
        daemon.poll_once()
        return 0
    return daemon.run()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="alfredo")
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("run", help="run the pipeline")
    pr.add_argument("--no-notify", action="store_true")
    pr.set_defaults(func=_cmd_run)

    ps = sub.add_parser("seed", help="seed channels and run the initial window")
    ps.add_argument("--no-run", action="store_true")
    ps.add_argument("--no-notify", action="store_true")
    ps.set_defaults(func=_cmd_seed)

    pc = sub.add_parser("channels", help="list or change channel tier")
    pc.add_argument("action", nargs="?", choices=["set"], default=None)
    pc.add_argument("ext_id", nargs="?", default=None)
    pc.add_argument("set_tier", nargs="?", default=None)   # tier for `channels set <ext> <tier>`
    pc.add_argument("--tier", dest="tier", default=None)   # filter for listing
    pc.set_defaults(func=_cmd_channels)

    pi = sub.add_parser("items", help="list items")
    pi.add_argument("--status", default=None)
    pi.set_defaults(func=_cmd_items)

    pit = sub.add_parser("item", help="mark an item done|dismiss")
    pit.add_argument("id", type=int)
    pit.add_argument("action", choices=["done", "dismiss"])
    pit.set_defaults(func=_cmd_item)

    pdd = sub.add_parser("dedupe", help="retroactive dedup of open items")
    pdd.set_defaults(func=_cmd_dedupe)

    pbr = sub.add_parser("backfill-refs",
                         help="one-time backfill of refs (WhatsApp time / email link)")
    pbr.set_defaults(func=_cmd_backfill_refs)

    pba = sub.add_parser("backfill-audio",
                         help="transcribe WhatsApp voice notes from the last N days")
    pba.add_argument("--days", type=int, default=7)
    pba.set_defaults(func=_cmd_backfill_audio)

    pw = sub.add_parser("work", help="work track (Slack/Willow-Gmail/ClickUp)")
    wsub = pw.add_subparsers(dest="work_cmd", required=True)

    pwr = wsub.add_parser("run", help="run the work pipeline")
    pwr.add_argument("--no-notify", action="store_true",
                     help="don't post to the self-DM or reconcile reactions")
    pwr.add_argument("--broad", action="store_true",
                     help="re-read the full incoming window (ignores watermarks); 1×/day")
    pwr.set_defaults(func=_cmd_work_run)

    pwi = wsub.add_parser("items", help="list work items")
    pwi.add_argument("--status", default=None)
    pwi.set_defaults(func=_cmd_work_items)

    pwc = wsub.add_parser("channels", help="list work channels")
    pwc.add_argument("--tier", dest="tier", default=None)
    pwc.set_defaults(func=_cmd_work_channels)

    pctl = sub.add_parser("control", help="WhatsApp self-chat control daemon")
    ctlsub = pctl.add_subparsers(dest="control_cmd", required=True)
    pctlr = ctlsub.add_parser("run", help="run the control daemon loop")
    pctlr.add_argument("--once", action="store_true",
                       help="run a single poll cycle and exit (for testing)")
    pctlr.set_defaults(func=_cmd_control)

    args = p.parse_args(argv)
    return args.func(args)
