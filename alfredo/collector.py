"""Orquestador de colección: lee solo lo nuevo desde watermarks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from alfredo import config, db
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner
from alfredo.sources.gmail import collect_gmail
from alfredo.sources.whatsapp import collect_whatsapp


def _rfc3339(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_new(
    conn,
    *,
    run: Runner = run_cmd,
    seed_days: int = config.SEED_DAYS,
    now: datetime | None = None,
) -> list[Candidate]:
    now = now or datetime.now(timezone.utc)
    seed_floor = now - timedelta(days=seed_days)
    channels = db.channels_by_tier(conn, ["core", "watch"])

    out: list[Candidate] = []
    email_domains: set[str] = set()
    email_after_dates: list[str] = []

    for ch in channels:
        wm = db.get_watermark(conn, ch["ext_id"])
        if ch["kind"] == "whatsapp":
            after = wm["last_ts"] if wm and wm["last_ts"] else _rfc3339(seed_floor)
            out += collect_whatsapp(ch["ext_id"], ch["name"], after=after, run=run)
        elif ch["kind"] == "email":
            email_domains.add(ch["ext_id"])
            if wm and wm["last_ts"]:
                email_after_dates.append(wm["last_ts"])  # 'YYYY-MM-DD'
            else:
                email_after_dates.append(seed_floor.strftime("%Y-%m-%d"))

    if email_domains:
        # Gmail se consulta global; usamos el after más viejo y filtramos por dominio conocido.
        # oldest es 'YYYY-MM-DD' (watermark de email o seed_floor); [:10] es defensivo
        # por si alguna vez llega un timestamp más largo → siempre toma la fecha.
        oldest = min(email_after_dates)
        after_q = oldest[:10].replace("-", "/")  # 'YYYY/MM/DD'
        for c in collect_gmail(after_date=after_q, run=run):
            if c.channel_ext_id in email_domains:
                out.append(c)
    return out
