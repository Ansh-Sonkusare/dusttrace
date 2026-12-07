"""Old runs' bulky detail is deleted so the database stays inside the free plan's 500 MB (issue #84)."""
import pandas as pd

from dusttrace import db, pipeline, retention
from dusttrace.config import load_seed

NOW = pipeline.now_hour()


def days_ago(d, h=0):
    return NOW - pd.Timedelta(days=d, hours=h)


def _receptors(conn):
    node_r, plain_r = [r[0] for r in conn.execute("select id from receptors where ward_id='K-East' order by id limit 2")]
    db.add_node(conn, {"id": "node-1", "name": "Node 1", "host_kind": "school", "lat": 19.11, "lon": 72.86,
                       "receptor_id": node_r}, "K-East")
    conn.commit()
    return node_r, plain_r


def _run(conn, issued, ward="K-East", sites=("A", "B")):
    """A run as the pipeline leaves it: a plume, exposures at two receptors and two Avoid hours per site."""
    rid = db.create_run(conn, ward, issued.to_pydatetime(), "live", "test", {})
    conn.execute("update runs set created_at = issued_at where id=%s", (rid,))  # the job writes it within minutes
    recs = [r[0] for r in conn.execute("select id from receptors where ward_id=%s order by id limit 2", (ward,))]
    for s in sites:
        for h in (1, 2):
            ts = (issued + pd.Timedelta(hours=h)).to_pydatetime()
            conn.execute("insert into plumes (run_id, site_id, ts, max_conc, length_m) values (%s,%s,%s,80,900)", (rid, s, ts))
            conn.execute("""insert into safe_windows (run_id, site_id, ts, status, reason)
                            values (%s,%s,%s,'avoid','school downwind')""", (rid, s, ts))
            for r in recs:
                conn.execute("insert into exposures (run_id, site_id, receptor_id, ts, conc) values (%s,%s,%s,%s,30)",
                             (rid, s, r, ts))
    conn.commit()
    return rid


def counts(conn, rid):
    return tuple(conn.execute(f"select count(*) from {t} where run_id=%s", (rid,)).fetchone()[0]
                 for t in ("plumes", "exposures", "safe_windows"))


def test_a_run_older_than_three_days_loses_its_plumes_and_all_but_its_node_exposures(conn):
    node_r, _ = _receptors(conn)
    old, latest = _run(conn, days_ago(4)), _run(conn, days_ago(0, 1))
    assert counts(conn, old) == (4, 8, 4)
    out = retention.prune(conn, NOW)
    assert counts(conn, old) == (0, 4, 4)  # windows stay for 14 days
    assert {r[0] for r in conn.execute("select receptor_id from exposures where run_id=%s", (old,))} == {node_r}
    assert counts(conn, latest) == (4, 8, 4)
    assert out == {"plumes": 4, "exposures": 4, "safe_windows": 0}


def test_a_run_inside_three_days_keeps_everything(conn):
    _receptors(conn)
    recent = _run(conn, days_ago(2, 23))
    _run(conn, days_ago(0, 1))
    retention.prune(conn, NOW)
    assert counts(conn, recent) == (4, 8, 4)


def test_windows_go_after_fourteen_days_unless_a_site_manager_accepted_the_plan(conn):
    _receptors(conn)
    plain, accepted = _run(conn, days_ago(15)), _run(conn, days_ago(15, 1))
    conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_by) values ('A', %s, 2, 'site manager')",
                 (accepted,))
    conn.commit()
    _run(conn, days_ago(0, 1))
    retention.prune(conn, NOW)
    assert counts(conn, plain)[2] == 0
    assert counts(conn, accepted)[2] == 4


def test_each_ward_s_latest_run_keeps_everything_however_old(conn):
    _receptors(conn)
    db.upsert_seed(conn, load_seed("P-North"))
    k_old, k_latest = _run(conn, days_ago(30)), _run(conn, days_ago(20))  # the job stopped 20 days ago
    p_latest = _run(conn, days_ago(20, 5), ward="P-North", sites=("A",))
    p_was = counts(conn, p_latest)  # the P-North seed has no receptors: plumes and windows only
    retention.prune(conn, NOW)
    assert counts(conn, k_old) == (0, 4, 0)
    assert counts(conn, k_latest) == (4, 8, 4)
    assert counts(conn, p_latest) == p_was == (2, 0, 2)


def test_runs_and_their_forecasts_are_never_deleted(conn):
    _receptors(conn)
    old = _run(conn, days_ago(40))
    conn.execute("""insert into forecasts (run_id, station_id, ts, pm10, pm10_lo, pm10_hi, p_exceed)
                    values (%s, 'ward', %s, 90, 70, 110, 0.3)""", (old, days_ago(40).to_pydatetime()))
    conn.commit()
    _run(conn, days_ago(0, 1))
    retention.prune(conn, NOW)
    assert conn.execute("select count(*) from runs where id=%s", (old,)).fetchone()[0] == 1
    assert conn.execute("select count(*) from forecasts where run_id=%s", (old,)).fetchone()[0] == 1


def test_the_rules_that_read_past_runs_answer_the_same_after_pruning(conn):
    node_r, _ = _receptors(conn)
    hot = days_ago(10) + pd.Timedelta(hours=2)  # a replay-rules hour: the node read high under A's plume
    with conn.cursor() as cur:
        cur.executemany("""insert into node_readings (node_id, ts, pm25_raw, pm10_raw, rh, pm25_corrected, pm10_corrected)
                           values ('node-1', %s, 60, 150, 0, 60, 150)""",
                        [((hot + pd.Timedelta(minutes=m)).to_pydatetime(),) for m in (0, 20, 40)])
    conn.commit()
    for d in (12, 10, 8, 6, 4, 2):
        _run(conn, days_ago(d))
    _run(conn, days_ago(0, 1))
    conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_by, accepted_at) "
                 "select 'A', id, 2, 'site manager', issued_at from runs where issued_at = %s", (days_ago(10).to_pydatetime(),))
    conn.commit()
    before = (db.hot_node_sites(conn, "K-East", hot + pd.Timedelta(hours=3)),
              db.windows_followed(conn, "K-East"),
              [r for r in conn.execute("select site_id, ts from safe_windows w join plan_acceptances p using (run_id, site_id) order by 1, 2")])
    assert before[0] == {"A", "B"} and before[1] and before[2]
    retention.prune(conn, NOW)
    after = (db.hot_node_sites(conn, "K-East", hot + pd.Timedelta(hours=3)),
             db.windows_followed(conn, "K-East"),
             [r for r in conn.execute("select site_id, ts from safe_windows w join plan_acceptances p using (run_id, site_id) order by 1, 2")])
    assert after == before


def size(conn, table):
    return conn.execute("select pg_relation_size(%s)", (table,)).fetchone()[0]


def test_a_large_prune_gives_the_space_back(conn):
    for d in range(15, 75):  # two months of runs, no node anywhere
        _run(conn, days_ago(d), sites=("A", "B", "C", "D"))
    _run(conn, days_ago(0, 1))
    was = {t: size(conn, t) for t in ("plumes", "exposures", "safe_windows")}
    out = retention.prune(conn, NOW)
    assert (out["plumes"], out["exposures"], out["safe_windows"]) == (60 * 8, 60 * 16, 60 * 8)
    assert set(out["reclaimed"]) == {"plumes", "exposures", "safe_windows"}
    assert all(size(conn, t) < was[t] for t in was)
    # A second prune finds nothing and rewrites nothing.
    assert retention.prune(conn, NOW) == {"plumes": 0, "exposures": 0, "safe_windows": 0}


def test_a_small_prune_leaves_the_tables_alone(conn):
    for d in (5, 4):
        _run(conn, days_ago(d))
    for h in range(1, 6):
        _run(conn, days_ago(0, h))
    out = retention.prune(conn, NOW)
    assert out == {"plumes": 8, "exposures": 16, "safe_windows": 0}  # 2 of 7 runs: no rewrite


def test_nothing_to_prune_on_an_empty_database(conn):
    assert retention.prune(conn, NOW) == {"plumes": 0, "exposures": 0, "safe_windows": 0}
