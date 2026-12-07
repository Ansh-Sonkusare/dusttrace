"""Keeps the database inside the free plan's 500 MB (issue #84).

Nothing reads most of an old run's detail. The console draws only each ward's latest run, and the rules that
look back read Safe-Work Windows for 7-9 days, windows a site manager accepted, and exposures at receptors that
host a DustTrace Node (`db.hot_node_sites`, live and in `replay-rules`). So, for runs issued more than
`detail_days` ago, the plumes go, and the exposures except at node receptors. After `window_days` the Safe-Work
Windows go too, unless a site manager accepted that run's plan. Each ward's latest run keeps everything, and
runs, forecasts and the small per-run tables are never touched.
"""
from __future__ import annotations

import logging

import pandas as pd
import psycopg

log = logging.getLogger(__name__)

CHUNK = 25  # runs per delete, so no statement runs long on the free plan's small instance

# Per table: which of an old run's rows may go (alias x).
DELETABLE = {
    "plumes": "true",
    "exposures": "not exists (select 1 from nodes n where n.receptor_id = x.receptor_id)",
    "safe_windows": "not exists (select 1 from plan_acceptances p where p.run_id = x.run_id)",
}


def prune(conn, now, detail_days: int = 3, window_days: int = 14) -> dict:
    """Delete old runs' detail as above. Returns the rows deleted per table, and under `reclaimed` the tables
    rewritten to hand the space back (only after a prune of more than half a table, such as the first one)."""
    now = pd.Timestamp(now)
    cut = {"plumes": now - pd.Timedelta(days=detail_days), "exposures": now - pd.Timedelta(days=detail_days),
           "safe_windows": now - pd.Timedelta(days=window_days)}
    latest = [r[0] for r in conn.execute(
        "select distinct on (ward_id) id from runs order by ward_id, issued_at desc, id desc")]
    out, big = {}, []
    for table, keep_out in DELETABLE.items():
        total = conn.execute(f"select count(*) from {table}").fetchone()[0]
        runs = [r[0] for r in conn.execute(
            f"""select r.id from runs r where r.issued_at < %s and r.id <> all(%s)
                  and exists (select 1 from {table} x where x.run_id = r.id and {keep_out}) order by r.id""",
            (cut[table].to_pydatetime(), latest))]
        n = 0
        for i in range(0, len(runs), CHUNK):
            n += conn.execute(f"delete from {table} x where x.run_id = any(%s) and {keep_out}", (runs[i:i + CHUNK],)).rowcount
            conn.commit()
        out[table] = n
        if n and 2 * n > total:
            big.append(table)
    conn.commit()
    if big:
        out["reclaimed"] = reclaim(conn, big)
    return out


def reclaim(conn, tables: list[str]) -> list[str]:
    """VACUUM FULL: a plain delete leaves the space inside the table, and the plan counts the database's size on
    disk. Locks each table for the moment it takes to copy what is left. Returns the tables rewritten."""
    done = []
    conn.autocommit = True
    try:
        for t in tables:
            try:
                conn.execute(f"vacuum (full, analyze) {t}")
                done.append(t)
            except psycopg.Error as e:  # the space is still reused by later runs; the forecast must not fail on this
                log.warning("could not rewrite %s: %s", t, e)
    finally:
        conn.autocommit = False
    return done


def database_size(conn) -> str:
    return conn.execute("select pg_size_pretty(pg_database_size(current_database()))").fetchone()[0]
