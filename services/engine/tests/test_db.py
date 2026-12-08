"""Database integration tests. They need TEST_DATABASE_URL (Postgres + PostGIS) and skip without it."""

import json
import re

import numpy as np
import psycopg
import pytest
import pandas as pd

from dusttrace import agent, audit, db, pipeline


def one(conn, sql, params=()):
    return conn.execute(sql, params).fetchone()


def test_migrations_are_safe_to_rerun(conn):
    assert db.migrate(conn, force=True) == db.migrate(conn, force=True)
    assert one(conn, "select count(*) from sites")[0] == 6


def test_init_db_with_nothing_new_takes_no_table_lock(conn, db_url):
    # The hourly job runs init-db. Re-running every migration took exclusive table locks that queued behind
    # a long back-test read and blocked every reader behind them (a production back-test timed out in init-db).
    assert db.migrate(conn) == []
    reader = db.connect(db_url)
    reader.execute("select count(*) from backtests")  # an open transaction holding a read lock, like a back-test
    try:
        c = db.connect(db_url)
        c.execute("set statement_timeout = '3s'")
        assert db.migrate(c) == []
        c.close()
    finally:
        reader.rollback()
        reader.close()


def test_migrations_running_at_once_wait_for_each_other(conn, db_url):
    # Two jobs (the hourly run, a back-test, a deploy) can run init-db at the same moment; on Supabase four
    # at once deadlocked and timed out. Each run of the migrations must take its turn.
    import threading

    errors = []

    def run():
        c = db.connect(db_url)
        try:
            db.migrate(c)
        except Exception as e:  # noqa: BLE001 - the test reports whatever a racing run raised
            errors.append(e)
        finally:
            c.close()

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_a_vanishingly_small_probability_is_stored_as_zero(conn):
    # The exceedance classifier can return values like 1e-60, which a Postgres real column refuses
    # ("value out of range: underflow"), crashing the run. A probability below 1e-6 means nothing; store 0.
    run_id = conn.execute("""insert into runs (ward_id, issued_at, data_mode, model) values ('K-East', now(), 'synthetic', 'test')
                             returning id""").fetchone()[0]
    ts = pd.Timestamp("2026-11-23T13:00Z")
    db.write_forecasts(conn, run_id, pd.DataFrame({"station_id": ["ward"], "ts": [ts], "pm10": [40.0], "pm10_lo": [30.0],
                                                   "pm10_hi": [55.0], "p_exceed": [1e-60]}))
    db.write_forecast_daily(conn, run_id, pd.DataFrame({"station_id": ["ward"], "day": [1], "starts_at": [ts],
                                                        "ends_at": [ts + pd.Timedelta(hours=23)], "p_exceed": [1e-60]}))
    conn.commit()
    assert one(conn, "select p_exceed from forecasts where run_id=%s", (run_id,))[0] == 0
    assert one(conn, "select p_exceed from forecast_daily where run_id=%s", (run_id,))[0] == 0


def test_synthetic_pipeline_end_to_end(conn, settings):
    report = pipeline.ingest(conn, settings, mode="synthetic", days=60)
    assert not report["weather"]["live"] and not report["readings"]["live"]

    out = pipeline.run(conn, settings)
    assert out["data_mode"] == "synthetic"
    assert one(conn, "select id from latest_run")[0] == out["run_id"]

    h = settings.horizon_hours
    assert one(conn, "select count(*) from forecasts where run_id=%s and station_id='ward'", (out["run_id"],))[0] == 72
    assert one(conn, "select count(distinct station_id) from forecasts where run_id=%s", (out["run_id"],))[0] == 4
    assert one(conn, "select count(*) from safe_windows where run_id=%s", (out["run_id"],))[0] == 6 * h
    assert one(conn, "select count(*) from plumes where run_id=%s", (out["run_id"],))[0] == 6 * h
    statuses = {r[0] for r in conn.execute("select distinct status from safe_windows").fetchall()}
    assert statuses <= {"go", "caution", "avoid"}


def _reading(station, ts, pm10):
    return pd.DataFrame({"station_id": [station], "ts": [ts], "pm10": [pm10], "pm25": [None]})


def test_synthetic_never_overwrites_real(conn):
    ts = pd.Timestamp("2026-01-01 00:00", tz="UTC")
    db.write_readings(conn, _reading("seed-powai", ts, 100.0), synthetic=False)
    db.write_readings(conn, _reading("seed-powai", ts, 5.0), synthetic=True)
    assert one(conn, "select pm10, synthetic from readings where ts=%s", (ts,)) == (100.0, False)
    db.write_readings(conn, _reading("seed-powai", ts, 120.0), synthetic=False)
    assert one(conn, "select pm10 from readings where ts=%s", (ts,))[0] == 120.0

    w = pd.DataFrame({"ts": [ts], "wind_speed": [3.0], "wind_dir": [90.0], "blh": [500.0],
                      "temp": [25.0], "rh": [60.0], "precip": [0.0]})
    db.write_weather(conn, "K-East", w, ts, synthetic=False)
    db.write_weather(conn, "K-East", w.assign(wind_speed=9.9), ts, synthetic=True)
    assert one(conn, "select wind_speed, synthetic from weather_hourly where ts=%s", (ts,)) == (3.0, False)


def _real_station(conn, hours_ago_newest):
    db.upsert_station(conn, {"id": "openaq-1", "name": "Real station", "source": "openaq",
                             "lat": 19.11, "lon": 72.86}, "K-East")
    end = pipeline.now_hour() - pd.Timedelta(hours=hours_ago_newest)
    ts = pd.date_range(end=end, periods=24 * 30, freq="h", tz="UTC")
    df = pd.DataFrame({"station_id": "openaq-1", "ts": ts, "pm10": 90.0, "pm25": 40.0})
    db.write_readings(conn, df, synthetic=False)


def test_stale_real_station_leaves_the_run_on_synthetic_samples(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_station(conn, hours_ago_newest=96)
    out = pipeline.run(conn, settings)
    assert "openaq-1" not in out["stations"]
    assert out["issued_at"] == pipeline.now_hour().isoformat()


def test_fresh_real_station_replaces_the_samples(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_station(conn, hours_ago_newest=1)
    out = pipeline.run(conn, settings)
    assert out["stations"] == ["openaq-1"]
    assert out["data_mode"] == "mixed"  # real readings, synthetic weather


def test_the_run_lists_only_the_stations_it_forecast_and_says_why_others_were_left_out(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_station(conn, hours_ago_newest=0)
    db.upsert_station(conn, {"id": "openaq-2", "name": "Late station", "source": "openaq", "lat": 19.12, "lon": 72.87}, "K-East")
    late = pd.date_range(end=pipeline.now_hour() - pd.Timedelta(hours=3), periods=24 * 30, freq="h", tz="UTC")
    db.write_readings(conn, pd.DataFrame({"station_id": "openaq-2", "ts": late, "pm10": 80.0, "pm25": 35.0}), synthetic=False)
    out = pipeline.run(conn, settings)
    forecast = {r[0] for r in conn.execute("select distinct station_id from forecasts where run_id=%s and station_id <> 'ward'",
                                           (out["run_id"],)).fetchall()}
    assert forecast == {"openaq-1"}  # no reading at the issue hour, nothing to start the forecast from
    assert out["stations"] == out["metrics"]["stations"] == ["openaq-1"]
    assert out["metrics"]["stations_left_out"] == [{"station_id": "openaq-2", "newest": late[-1].isoformat(),
                                                    "reason": "no_reading_at_issue_hour"}]
    assert out["metrics"]["inputs"]["hours"] == 24 * 7  # the week behind the forecast: openaq-1's hours only
    lines = {r[0] for r in conn.execute("select distinct station_id from back_trajectories where run_id=%s",
                                        (out["run_id"],)).fetchall()}
    assert lines <= {"openaq-1"}  # the map draws air paths only to the stations it shows


def test_osm_schools_and_hospitals_replace_the_demo_ones(conn):
    kinds = lambda: sorted({(r["kind"], r["source"]) for r in db.read_receptors(conn, "K-East").to_dict("records")})
    assert ("school", "seed") in kinds()
    db.upsert_receptors(conn, [{"id": "osm-node-1", "name": "Real School", "kind": "school", "lat": 19.11,
                                "lon": 72.86, "population": 800, "source": "osm"}], "K-East")
    conn.commit()
    assert kinds() == [("housing", "seed"), ("school", "osm")]


def test_run_audits_every_site_sensor(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    rows = conn.execute("""select a.site_id, a.score, a.band, a.reasons, s.injected_fault
                             from sensor_audits a join site_sensors s on s.id = a.sensor_id
                            where a.run_id=%s order by a.site_id""", (out["run_id"],)).fetchall()
    assert [r[0] for r in rows] == ["A", "B", "C", "E", "F"]  # D, the unregistered debris yard, has no sensor
    by_site = {r[0]: r for r in rows}
    assert by_site["C"][4] == "too_clean" and by_site["C"][2] == "untrusted" and by_site["C"][3]
    assert by_site["A"][4] == "none" and by_site["A"][2] == "trusted"
    assert one(conn, "select bool_and(synthetic), count(*) > 0 from site_readings") == (True, True)
    bench = out["metrics"]["audit"]
    assert bench["precision"] >= 0.9 and bench["recall"] >= 0.85
    assert set(bench["methods"]) == {"rules", "forest", "both"} and bench["n"] == 50
    assert set(bench["methods"]["forest"]["detected"]) == {"none", "flatline", "dropout", "too_clean", "drift", "rh_bias"}
    names = {r[0]: r[1] for r in conn.execute("select id, name from stations").fetchall()}
    st = bench["stations"]
    assert st and all(names[k] == v["name"] for k, v in st.items()) and sum(v["sensors"] for v in st.values()) == 50
    assert all(v["measured"] + v["next_station"] + v["interpolated"] == v["hours"] == 168 for v in st.values())
    assert bench["synthetic_ambient"] is True  # a synthetic run says so
    assert bench["nodes"] == []


def test_the_forest_compares_with_dusttrace_nodes_when_the_ward_has_them(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    hours = pd.date_range(end=pipeline.now_hour(), periods=24 * 8, freq="h", tz="UTC")
    _node_with_hours(conn, "node-marol", 19.117, 72.879, pipeline.now_hour(), {h: 70.0 for h in hours})
    assert pipeline.run(conn, settings)["metrics"]["audit"]["nodes"] == ["node-marol"]


def test_run_gives_simulated_sensors_a_calibration_date_and_names_their_station(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    rows = conn.execute("""select n.calibrated_on, a.checks from site_sensors n
                             join sensor_audits a on a.sensor_id = n.id and a.run_id=%s""", (out["run_id"],)).fetchall()
    issued = pd.Timestamp(out["issued_at"]).date()
    assert rows and all(0 <= (issued - r[0]).days < 30 for r in rows)  # monthly, on schedule
    stations = {r[0] for r in conn.execute("select name from stations").fetchall()}
    assert all(r[1]["neighbour"]["station"] in stations and r[1]["calibration"]["ok"] for r in rows)
    assert all(r[1]["calibration"]["on"] == r[0].isoformat() for r in rows)  # the run keeps the date it used


def test_only_a_recent_scene_up_to_the_audited_week_counts_as_active(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    now = pipeline.now_hour()
    for site, d in (("A", now - pd.Timedelta(days=10)),    # recent: counts
                    ("B", now - pd.Timedelta(days=200)),   # found today, but an old scene
                    ("C", now + pd.Timedelta(days=5)),     # after the audited week
                    ("E", now)):                           # today: the id has no time, so it may be after the hour
        conn.execute("""insert into site_candidates (ward_id, scene_before, scene_after, lat, lon, area_m2, site_id)
                        values ('K-East', 'S2B_43QBV_20250101_0_L2A', %s, 19.1, 72.86, 9000, %s)""",
                     (f"S2B_43QBV_{d:%Y%m%d}_0_L2A", site))
    conn.commit()
    out = pipeline.run(conn, settings)
    checks = dict(conn.execute("select site_id, checks from sensor_audits where run_id=%s", (out["run_id"],)).fetchall())
    assert checks["A"]["work_signature"]["imagery"] == f"{now - pd.Timedelta(days=10):%Y-%m-%d}"
    assert all(checks[s]["work_signature"]["imagery"] is None for s in "BCE")


def test_run_ranks_every_site_for_inspection(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    rows = conn.execute("""select site_id, rank, score, components, reasons from inspection_rank
                            where run_id=%s order by rank""", (out["run_id"],)).fetchall()
    assert [r[1] for r in rows] == [1, 2, 3, 4, 5, 6]
    assert sorted(r[0] for r in rows) == list("ABCDEF")
    assert all(r[4] for r in rows)  # every site says why
    scores = [r[2] for r in rows]
    assert scores == sorted(scores, reverse=True)
    by_site = {r[0]: r for r in rows}
    assert by_site["D"][3]["unsensored"] > 0 and by_site["A"][3]["unsensored"] == 0
    assert by_site["C"][3]["trust"] > by_site["A"][3]["trust"]  # C's monitor is untrusted


def _ranking(conn, run_id):
    return conn.execute("""select site_id, rank, score, dust_score, incentive, reasons from inspection_rank
                            where run_id=%s order by rank""", (run_id,)).fetchall()


def test_the_ranking_reads_the_latest_dust_scores(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    first = pipeline.run(conn, settings)["run_id"]
    rows = _ranking(conn, first)
    # First run: no Dust Score exists yet, so the order is the priority order and nothing mentions one.
    assert [r[0] for r in rows] == [r[0] for r in sorted(rows, key=lambda r: (-r[2], r[0]))]
    assert all(r[3] is None and r[4] is None for r in rows)
    assert not any("Dust Score" in x for r in rows for x in r[5])

    lowest, highest = rows[-1][0], rows[0][0]
    conn.execute("update dust_scores set score=60, band='fair' where run_id=%s", (first,))
    conn.execute("update dust_scores set score=31.5, band='poor' where run_id=%s and site_id=%s", (first, lowest))
    conn.execute("update dust_scores set score=88, band='good' where run_id=%s and site_id=%s", (first, highest))
    # A place residents reported, confirmed by an officer after the first run (as Inspect today stores it).
    lat, lon = one(conn, "select lat, lon from sites where id='A'")
    conn.execute("""insert into sites (id, name, activity, lat, lon, ward_id, sensor_status, demo, source)
                    values ('rep-7', 'Construction site reported by residents (place 7)', 'excavation', %s, %s, %s,
                            'not_connected', false, 'citizen')""", (round(lat + 0.004, 3), round(lon - 0.004, 3), settings.ward_id))
    conn.commit()
    second = pipeline.run(conn, settings)["run_id"]
    rows = _ranking(conn, second)
    top, bottom = rows[0], rows[-1]
    assert (top[0], top[1], top[3], top[4]) == (lowest, 1, 31.5, "top")
    assert top[5][0] == "Its latest Dust Score is 31.5/100: below 40 puts it at the top of the list."
    assert (bottom[0], bottom[3], bottom[4]) == (highest, 88, "fewer_visits")
    assert "earns fewer routine visits" in bottom[5][0]
    middle = rows[1:-1]
    assert [r[2] for r in middle] == sorted((r[2] for r in middle), reverse=True)
    # The new site has no score yet, so its place is its priority's, among the sites without a good score.
    assert [(r[3], r[4]) for r in middle if r[0] == "rep-7"] == [(None, None)]
    assert all(r[4] is None and r[3] == 60 for r in middle if r[0] != "rep-7")
    # It is scored in this run, so the public map shows it from now on.
    assert one(conn, "select count(*) from dust_scores where run_id=%s and site_id='rep-7'", (second,))[0] == 1
    # The run's own scores are written after the ranking, so the next run reads these, not run one's.
    assert one(conn, "select count(*) from dust_scores where run_id=%s", (second,))[0] == len(rows)


def test_run_stores_each_station_s_back_trajectory_as_the_ranking_read_it(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    rid, t0 = out["run_id"], pd.Timestamp(out["issued_at"])
    rows = conn.execute("""select s.name, t.ts, t.p_exceed, st_x(st_startpoint(t.geom)) - s.lon, st_y(st_startpoint(t.geom)) - s.lat,
                                  st_npoints(t.geom), t.sites
                             from back_trajectories t join stations s on s.id = t.station_id where t.run_id=%s""", (rid,)).fetchall()
    assert len(rows) == 24 * len(out["stations"])  # each station, each hour the ranking reads
    assert {r[1] for r in rows} == {t0 + pd.Timedelta(hours=h) for h in range(1, 25)}
    assert all(abs(r[3]) < 1e-9 and abs(r[4]) < 1e-9 and r[5] >= 2 for r in rows)  # from the station, upwind
    assert all(r[6] == [] for r in rows if r[2] < 0.4)
    upwind = 0
    for site, reasons in conn.execute("select site_id, reasons from inspection_rank where run_id=%s", (rid,)).fetchall():
        hours = {r[1] for r in rows if any(x["site_id"] == site for x in r[6])}
        said = next((x for x in reasons if x.startswith("Sits upwind of")), None)
        if said is None:
            continue
        upwind += 1
        m = re.match(r"Sits upwind of (.+) for (\d+) likely-spike hours?(?:, and of other stations for (\d+))?\.", said)
        station, n, rest = m.group(1), int(m.group(2)), int(m.group(3) or 0)
        assert n + rest == len(hours)
        assert len({r[1] for r in rows if r[0] == station and any(x["site_id"] == site for x in r[6])}) >= n
    assert upwind  # demo site A sits upwind of a station in the synthetic winter


def _case_actions(conn, site):
    return {(r[0], r[1]): r[2] for r in conn.execute(
        """select a.action, a.rule, a.status from case_actions a join cases c on c.id = a.case_id
            where c.site_id=%s and c.closed_at is null and a.phase='final'""", (site,)).fetchall()}


def test_run_opens_one_case_per_site_and_keeps_officer_decisions(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    pipeline.run(conn, settings)
    c = _case_actions(conn, "C")  # untrusted monitor: D5
    assert c[("FLAG_SENSOR_FOR_AUDIT", "D5")] == "done" and c[("ADD_TO_INSPECTION", "D5")] == "proposed"
    d = _case_actions(conn, "D")  # no monitor, one signal: D1 spot check, no enforcement
    assert d[("REQUEST_SPOT_CHECK", "D1")] == "requested" and ("ADD_TO_INSPECTION", "D6") not in d

    conn.execute("""update case_actions set status='approved', decided_by='test', decided_at=now()
                     where action='ADD_TO_INSPECTION' and case_id=(select id from cases where site_id='C')""")
    conn.commit()
    pipeline.run(conn, settings)
    assert one(conn, "select count(*) from cases where closed_at is null and site_id='C'")[0] == 1
    assert _case_actions(conn, "C")[("ADD_TO_INSPECTION", "D5")] == "approved"


def test_unanswered_request_escalates_under_d7(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    pipeline.run(conn, settings)
    conn.execute("""update case_actions set deadline = now() - interval '1 hour'
                     where action='REQUEST_SPOT_CHECK' and case_id=(select id from cases where site_id='D')""")
    conn.commit()
    pipeline.run(conn, settings)
    d = _case_actions(conn, "D")
    assert d[("REQUEST_SPOT_CHECK", "D1")] == "expired" and d[("ADD_TO_INSPECTION", "D7")] == "proposed"
    note = one(conn, "select what_changed from cases where site_id='D' and closed_at is null")[0]
    assert "none was assumed" in note


def test_confirmed_violations_raise_priority_and_reach_the_agent(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    first = pipeline.run(conn, settings)
    before = one(conn, "select components->>'violations' from inspection_rank where run_id=%s and site_id='A'",
                 (first["run_id"],))[0]
    assert float(before) == 0
    conn.execute("insert into inspections (site_id, outcome, note, officer) values ('A','violation','dry cutting','test')")
    conn.execute("insert into inspections (site_id, outcome, officer) values ('B','compliant','test')")
    conn.commit()
    a = db.site_signals(conn, "K-East")["A"]
    assert (a["reports"], a["violations"], a["confirmed_violation"]) == (0, 1, True)
    assert db.site_signals(conn, "K-East")["B"]["violations"] == 0
    second = pipeline.run(conn, settings)
    after = one(conn, "select components->>'violations', reasons from inspection_rank where run_id=%s and site_id='A'",
                (second["run_id"],))
    assert float(after[0]) > 0
    # A's case now counts the officer's finding as evidence
    sig = one(conn, "select signals from cases where site_id='A' and closed_at is null")
    assert sig is None or "officer inspection" in sig[0]


def test_run_scores_every_site_and_counts_citizen_reports(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    conn.execute("insert into citizen_reports (site_id, kind) values ('C','dry_excavation'), ('C','uncovered_truck')")
    conn.execute("insert into citizen_reports (site_id, kind, status) values ('C','other','verified'), ('B','other','rejected')")
    conn.commit()
    sig = db.site_signals(conn, "K-East")
    assert sig["C"]["reports"] == 3 and sig["C"]["verified_reports"] == 1 and sig["B"]["reports"] == 0
    out = pipeline.run(conn, settings)
    rows = {r[0]: r for r in conn.execute(
        "select site_id, score, band, components from dust_scores where run_id=%s", (out["run_id"],)).fetchall()}
    assert sorted(rows) == list("ABCDEF")
    assert rows["A"][1] > rows["C"][1]  # trusted monitor, no reports
    assert rows["D"][3]["trust"] == 0   # no monitor
    rank_c = one(conn, "select components->>'reports' from inspection_rank where run_id=%s and site_id='C'", (out["run_id"],))
    assert float(rank_c[0]) > 0


def test_an_officer_verdict_moves_the_dust_score_and_the_priority(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    ids = [r[0] for r in conn.execute(
        """insert into citizen_reports (site_id, ward_id, kind, lat, lon) values
           ('C', 'K-East', 'dry_excavation', 19.11, 72.87), ('C', 'K-East', 'other', null, null) returning id""").fetchall()]
    conn.commit()
    score = lambda run: one(conn, "select inputs, components from dust_scores where run_id=%s and site_id='C'", (run["run_id"],))
    priority = lambda run: float(one(conn, "select components->>'reports' from inspection_rank where run_id=%s and site_id='C'",
                                     (run["run_id"],))[0])
    before = pipeline.run(conn, settings)
    assert score(before)[0]["verified_reports"] == 0 and score(before)[1]["reports"] == 15
    conn.execute("update citizen_reports set status='verified' where id=%s", (ids[0],))
    conn.execute("update citizen_reports set status='rejected' where id=%s", (ids[1],))
    conn.commit()
    after = pipeline.run(conn, settings)
    assert score(after)[0]["verified_reports"] == 1 and score(after)[1]["reports"] == 10
    assert priority(after) == pytest.approx(priority(before) / 2)  # two reports counted, now one


def test_a_report_with_no_site_needs_a_place_and_its_photo_goes_with_it(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into citizen_reports (ward_id, kind) values ('K-East', 'other')")
    conn.rollback()
    rid = one(conn, """insert into citizen_reports (ward_id, kind, lat, lon, accuracy_m)
                       values ('K-East', 'other', 19.11, 72.87, 12) returning id""")[0]
    conn.execute("insert into report_photos (report_id, jpeg, width, height) values (%s, %s, 64, 48)", (rid, b"\xff\xd8\xff\xd9"))
    conn.commit()
    assert one(conn, "select label, label_confidence, label_model from report_photos where report_id=%s", (rid,)) == (None, None, None)
    assert "C" in db.site_signals(conn, "K-East")
    conn.execute("delete from citizen_reports where id=%s", (rid,))
    assert one(conn, "select count(*) from report_photos")[0] == 0


def test_an_outcome_resent_from_the_phone_is_stored_once_and_its_photo_goes_with_it(conn):
    log = """insert into inspections (site_id, outcome, officer, at, client_id)
             values ('A', 'violation', 'test', now() - interval '3 hours', %s)
             on conflict (client_id) do nothing returning id"""
    cid = "3f2b8c1e-9d4a-4b6e-8f10-2c3d4e5f6a7b"
    first = one(conn, log, (cid,))
    assert first is not None and one(conn, log, (cid,)) is None     # the reply was lost and the phone sent it again
    iid = first[0]
    conn.execute("insert into inspection_photos (inspection_id, jpeg, width, height) values (%s, %s, 64, 48)", (iid, b"\xff\xd8\xff\xd9"))
    conn.execute("insert into inspections (site_id, outcome, officer) values ('A', 'compliant', 'test'), ('A', 'compliant', 'test')")
    conn.commit()
    tapped, received = one(conn, "select at, received_at from inspections where id=%s", (iid,))
    assert received - tapped > pd.Timedelta(hours=2)                # logged offline, received later
    assert db.site_signals(conn, "K-East")["A"]["violations"] == 1
    db.migrate(conn, force=True)  # re-applying the migrations keeps when each outcome was tapped and received
    assert one(conn, "select at, received_at from inspections where id=%s", (iid,)) == (tapped, received)
    assert one(conn, "select count(*) from inspections where received_at is not null")[0] == 3
    conn.execute("delete from inspections where id=%s", (iid,))
    assert one(conn, "select count(*) from inspection_photos")[0] == 0


def test_an_outcome_logged_at_another_ward_s_site_belongs_to_that_site_s_ward(conn):
    from dusttrace.config import load_seed
    db.upsert_seed(conn, load_seed("P-North"))
    conn.execute("""insert into sites (id, name, activity, lat, lon, ward_id, sensor_status, demo, source)
                    values ('osm-way-9', 'Construction site', 'excavation', 19.18, 72.84, 'P-North', 'not_connected', false, 'osm')""")
    # the officer had K-East selected in the console; the outcome still names the P-North site
    conn.execute("""insert into inspections (site_id, outcome, officer, at, client_id)
                    values ('osm-way-9', 'violation', 'ward officer', now() - interval '1 hour', '0d8f6a57-3c1e-4b2a-9e7d-5f4c3b2a1908')""")
    conn.commit()
    assert db.site_signals(conn, "P-North")["osm-way-9"]["violations"] == 1
    assert "osm-way-9" not in db.site_signals(conn, "K-East")
    assert all(s["violations"] == 0 for s in db.site_signals(conn, "K-East").values())
    assert one(conn, """select s.ward_id from inspections i join sites s on s.id = i.site_id
                         where i.client_id = '0d8f6a57-3c1e-4b2a-9e7d-5f4c3b2a1908'""")[0] == "P-North"


def test_older_reports_get_their_site_s_ward(conn):
    conn.execute("insert into citizen_reports (site_id, kind) values ('C', 'other')")
    conn.commit()
    db.migrate(conn, force=True)  # the migration runs over reports stored before it
    assert one(conn, "select ward_id from citizen_reports where site_id='C'")[0] == "K-East"


def test_accepted_plans_count_as_windows_followed(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    conn.execute("insert into safe_windows (run_id, site_id, ts, status, reason) "
                 "select %s, 'A', now() + interval '30 days', 'avoid', 'test' "
                 "where not exists (select 1 from safe_windows where run_id=%s and site_id='A' and status='avoid')",
                 (out["run_id"], out["run_id"]))
    conn.commit()
    assert db.windows_followed(conn, "K-East")["A"] == 0.0
    conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours) values ('A', %s, 3)", (out["run_id"],))
    conn.commit()
    assert db.windows_followed(conn, "K-East")["A"] == 1.0
    second = pipeline.run(conn, settings)
    comp = one(conn, "select components->>'windows' from dust_scores where run_id=%s and site_id='A'", (second["run_id"],))
    assert float(comp[0]) == 20.0


def test_run_logs_ward_alerts_with_actions(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    rows = conn.execute("select kind, site_id, case_id, title, action from alerts where run_id=%s", (out["run_id"],)).fetchall()
    sensor = [r for r in rows if r[0] == "sensor"]
    assert [r[1] for r in sensor] == ["C"] and sensor[0][2] is not None and sensor[0][4]
    assert all(r[4] for r in rows)


def test_backtest_is_stored_and_labelled(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=90)
    out = pipeline.backtest(conn, settings, days=10)
    row = one(conn, "select data_mode, origins, metrics, stations from backtests where id=%s", (out["id"],))
    assert row[0] == "synthetic"          # no real readings in this database
    assert row[1] >= 7 and "1-24" in row[2] and row[3]



def test_run_forecasts_72_hours_and_stores_daily_exceedance_but_windows_stay_48(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    rid, t0 = out["run_id"], pd.Timestamp(out["issued_at"])
    per = conn.execute("select station_id, count(*), max(ts) from forecasts where run_id=%s group by station_id", (rid,)).fetchall()
    assert len(per) == 4 and all(n == 72 and mx == t0 + pd.Timedelta(hours=72) for _, n, mx in per)
    assert one(conn, "select max(ts) from safe_windows where run_id=%s", (rid,))[0] == t0 + pd.Timedelta(hours=48)
    assert one(conn, "select max(ts) from plumes where run_id=%s", (rid,))[0] == t0 + pd.Timedelta(hours=48)
    days = conn.execute("""select station_id, day, starts_at, ends_at, p_exceed from forecast_daily where run_id=%s
                            order by station_id, day""", (rid,)).fetchall()
    assert {r[0] for r in days} == {r[0] for r in per} and len(days) == 4 * 3
    assert all(0 <= r[4] <= 1 for r in days)
    assert [(r[1], r[2], r[3]) for r in days if r[0] == "ward"] == [
        (d, t0 + pd.Timedelta(hours=24 * d - 23), t0 + pd.Timedelta(hours=24 * d)) for d in (1, 2, 3)]
    assert [d["day"] for d in out["ward_days"]] == [1, 2, 3]
    assert out["metrics"]["forecast_inputs"] == {"cams": False, "festival": False, "upwind_sites": False, "evidence": None}


def test_the_forecast_stops_where_the_weather_forecast_does(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    t0 = one(conn, "select max(ts) from readings")[0]
    conn.execute("delete from weather_hourly where ts > %s", (t0 + pd.Timedelta(hours=60),))
    conn.commit()
    out = pipeline.run(conn, settings)
    assert pd.Timestamp(out["issued_at"]) == t0
    assert one(conn, "select count(*), max(ts) from forecasts where run_id=%s and station_id='ward'",
               (out["run_id"],)) == (60, t0 + pd.Timedelta(hours=60))
    assert out["metrics"]["weather_hours"] == 60 and out["metrics"]["forecast_hours"] == 72
    assert [d["day"] for d in out["ward_days"]] == [1, 2]  # day 3 would have 12 of its 24 hours of weather


def test_backtest_scores_49_to_72_hours_and_the_daily_calls(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=90)
    out = pipeline.backtest(conn, settings, days=10)
    m, daily, note = one(conn, "select metrics, daily, note from backtests where id=%s", (out["id"],))
    assert set(m) == {"1-24", "25-48", "49-72"} and set(daily) == {"ward", "stations", "window"}
    assert set(daily["ward"]) == {"1", "2", "3"} and daily["ward"]["3"]["n"] == out["origins"]
    assert "exceed_days" in daily["stations"]["1"] and "Inputs as in runs" in note


def _osm_site_near_chakala(conn):
    db.upsert_sites(conn, [{"id": "osm-way-202", "name": "Andheri works", "activity": "excavation", "lat": 19.1150,
                            "lon": 72.8622, "area_m2": 30000, "source": "osm"}], "K-East")
    conn.commit()


def test_compare_inputs_stores_each_input_and_runs_follow_only_real_evidence(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=90)
    _osm_site_near_chakala(conn)
    out = pipeline.compare_inputs(conn, settings, days=4)
    kind, mode, m, daily = one(conn, "select kind, data_mode, metrics, daily from backtests where id=%s", (out["id"],))
    assert kind == "inputs" and mode == "synthetic"
    assert set(m) == {"without", "festival", "upwind_sites", "change"} and set(daily) == {"without", "festival", "upwind_sites"}
    assert set(m["change"]) == {"festival", "upwind_sites"} and {"mae", "f1_hourly", "f1_daily", "on"} <= set(m["change"]["festival"])
    assert m["without"]["1-24"]["n"] == m["festival"]["1-24"]["n"] == m["upwind_sites"]["1-24"]["n"]
    # synthetic evidence never switches an input on
    assert pipeline.run(conn, settings)["metrics"]["forecast_inputs"]["evidence"] is None

    real = {"festival": {"mae": -0.2, "f1_hourly": 0.01, "f1_daily": 0.0, "on": True},
            "upwind_sites": {"mae": 0.3, "f1_hourly": 0.0, "f1_daily": -0.02, "on": False}}
    ev = conn.execute("""insert into backtests (ward_id, kind, data_mode, train_end, test_end, origins, metrics)
                         values ('K-East', 'inputs', 'live', now(), now(), 30, %s) returning id""",
                      (json.dumps({"change": real}),)).fetchone()[0]
    conn.commit()
    out = pipeline.run(conn, settings)
    assert out["metrics"]["forecast_inputs"] == {"cams": False, "festival": True, "upwind_sites": False, "evidence": ev}
    assert one(conn, "select model from runs where id=%s", (out["run_id"],))[0] == "lightgbm-direct-v1+festival"


def test_upwind_sites_use_real_sites_only(conn, settings):
    assert pipeline.upwind_tables(conn, ["seed-chakala"]) is None  # only the demo sites A-F so far
    db.upsert_sites(conn, [{"id": "osm-way-303", "name": "Far works", "activity": "structure", "lat": 19.2000,
                            "lon": 72.9500, "area_m2": 50000, "source": "osm"}], "K-East")
    assert pipeline.upwind_tables(conn, ["seed-chakala"]) is None  # 13 km away: nothing upwind of any station
    _osm_site_near_chakala(conn)
    t = pipeline.upwind_tables(conn, ["seed-chakala"])["seed-chakala"]
    assert t[0] == pytest.approx(3.0) and t[180] == 0  # 3 ha about 530 m north of the station


def test_backtest_uses_only_real_stations_and_replays_their_days_above_100(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=90)
    db.upsert_station(conn, {"id": "openaq-9", "name": "Real", "source": "openaq", "lat": 19.11, "lon": 72.86}, "K-East")
    ts = pd.date_range(end=pipeline.now_hour(), periods=24 * 80, freq="h", tz="UTC")
    wave = 110 + 30 * np.sin(np.arange(len(ts)) / 24 * 2 * np.pi)  # every day's mean is 110
    db.write_readings(conn, pd.DataFrame({"station_id": "openaq-9", "ts": ts, "pm10": wave, "pm25": None}), synthetic=False)
    out = pipeline.backtest(conn, settings, days=10)
    assert out["stations"] == ["openaq-9"]
    assert out["data_mode"] == "mixed"  # real readings, synthetic weather
    replays = one(conn, "select replays from backtests where id=%s", (out["id"],))[0]
    assert replays["quiet"] == {"days": 0, "flagged": 0}  # no day stayed at or below 100
    # 9 whole IST days in the window; the first began 18.5 h into it, before any forecast was 24 h old
    assert len(replays["days"]) == 8 and len(replays["without_forecast"]) == 1
    for d in replays["days"]:
        assert pd.Timestamp(d["issued_at"]) <= pd.Timestamp(d["starts_at"]) - pd.Timedelta(hours=24)
        assert len(d["hours"]) == 24 and d["measured_mean"] == pytest.approx(110, abs=1)


def test_run_records_when_real_station_data_stops(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    assert pipeline.run(conn, settings)["metrics"]["newest_real_reading"] is None
    _real_station(conn, hours_ago_newest=96)
    out = pipeline.run(conn, settings)
    newest = pd.Timestamp(out["metrics"]["newest_real_reading"])
    assert newest == pipeline.now_hour() - pd.Timedelta(hours=96)


def test_satellite_candidates_are_stored_and_reach_the_agent(conn, settings):
    cands = [{"lat": 19.1255, "lon": 72.8750, "area_m2": 9000, "site_id": "D"},
             {"lat": 19.1350, "lon": 72.8880, "area_m2": 16000, "site_id": None}]
    db.write_candidates(conn, "K-East", "S2_before", "S2_after", cands)
    db.write_candidates(conn, "K-East", "S2_before", "S2_after", cands)  # re-running replaces, not duplicates
    assert one(conn, "select count(*) from site_candidates")[0] == 2
    assert db.site_signals(conn, "K-East")["D"]["satellite"] is True
    assert db.site_signals(conn, "K-East")["A"]["satellite"] is False
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    pipeline.run(conn, settings)
    acts = _case_actions(conn, "D")
    assert ("REGISTER_UNSENSORED_SITE", "D6") in acts and ("REQUEST_SPOT_CHECK", "D1") not in acts


SCORE = "select candidates, near_osm, near_confirmed, rejected, unchecked, osm_sites, osm_found, precision, recall, reference " \
        "from discovery_runs where ward_id='K-East' order by id desc limit 1"


def test_a_discovery_run_stores_its_precision_and_recall_against_a_named_reference(conn, settings, monkeypatch):
    from dusttrace import discover
    db.upsert_sites(conn, [{"id": "osm-way-1", "name": "Mapped works", "activity": "excavation", "lat": 19.1150, "lon": 72.8622,
                            "area_m2": 30000, "source": "osm"},
                           {"id": "osm-way-2", "name": "Mapped tower", "activity": "structure", "lat": 19.1350, "lon": 72.8880,
                            "area_m2": 20000, "source": "osm"}], "K-East")
    conn.commit()
    found = [{"lat": 19.1151, "lon": 72.8623, "area_m2": 9000},   # on a mapped area
             {"lat": 19.1100, "lon": 72.8800, "area_m2": 8000},   # nobody has looked yet
             {"lat": 19.0950, "lon": 72.8600, "area_m2": 7000},
             {"lat": 19.1172, "lon": 72.8563, "area_m2": 6000},   # on demo site A: a demo position is no reference
             {"lat": 19.1300, "lon": 72.8400, "area_m2": 5000}]   # outside the ward's boundary
    monkeypatch.setattr(discover, "discover", lambda bbox, sites, after, before: {
        "after": "S2B_43QBV_20260210_0_L2A", "before": "S2A_43QBV_20250205_0_L2A", "candidates": discover.match(found, sites)})

    pipeline.discover_sites(conn, settings)
    row = one(conn, SCORE)
    assert row[:7] == (4, 1, 0, 0, 3, 2, 1) and row[7] == pytest.approx(0.25) and row[8] == pytest.approx(0.5)
    assert "OpenStreetMap" in row[9] and "officer" in row[9]

    # An officer confirms one candidate (it becomes a site) and rejects another; the next run counts both verdicts.
    a, b = (one(conn, "select id from site_candidates where abs(lat - %s) < 1e-6", (lat,))[0] for lat in (19.1100, 19.0950))
    conn.execute("""insert into sites (id, name, activity, lat, lon, ward_id, area_m2, sensor_status, demo, source)
                    values (%s, 'Found from satellite', 'excavation', 19.11, 72.88, 'K-East', 8000, 'not_connected', false,
                            'satellite')""", (f"sat-{a}",))
    conn.execute("update site_candidates set status='confirmed', site_id=%s where id=%s", (f"sat-{a}", a))
    conn.execute("update site_candidates set status='rejected' where id=%s", (b,))
    conn.commit()
    pipeline.discover_sites(conn, settings)
    second = one(conn, SCORE)
    assert second[:7] == (4, 1, 1, 1, 1, 2, 1) and second[7] == pytest.approx(0.5) and second[8] == pytest.approx(0.5)
    pipeline.discover_sites(conn, settings)
    assert one(conn, SCORE) == second  # the same scenes and verdicts give the same numbers
    assert one(conn, "select count(*) from discovery_runs")[0] == 3


def _real_with_cams(conn, stale_hours, days=70):
    """A real station whose feed stopped `stale_hours` ago, with CAMS (reading 40% low) up to now."""
    db.upsert_station(conn, {"id": "openaq-7", "name": "Real seven", "source": "openaq", "lat": 19.11, "lon": 72.86}, "K-East")
    ts = pd.date_range(end=pipeline.now_hour() + pd.Timedelta(hours=48), periods=24 * days + 48, freq="h", tz="UTC")
    truth = 70 + 25 * np.sin(np.arange(len(ts)) / 24 * 2 * np.pi)
    real = pd.DataFrame({"station_id": "openaq-7", "ts": ts, "pm10": truth, "pm25": truth * 0.4})
    real = real[real["ts"] <= pipeline.now_hour() - pd.Timedelta(hours=stale_hours)]
    db.write_readings(conn, real, synthetic=False)
    db.write_cams(conn, pd.DataFrame({"station_id": "openaq-7", "ts": ts, "pm10": truth * 0.6, "pm25": truth * 0.25}))
    conn.commit()


def test_stale_station_is_filled_from_corrected_cams_not_samples(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_with_cams(conn, stale_hours=96)
    out = pipeline.run(conn, settings)
    assert out["stations"] == ["openaq-7"]           # the real station, not the seed-* samples
    f = out["metrics"]["filled"]
    assert f["stations"] == 1 and 95 <= f["hours"] <= 97
    assert f["corrections"]["openaq-7"]["mae"] < 3     # CAMS was a clean 0.6x of the truth
    latest = f["corrections"]["openaq-7"]["latest"]    # the station's newest filled hour, for the public page
    assert pd.Timestamp(latest["ts"]) == pipeline.now_hour()
    truth = 70 + 25 * np.sin((24 * 70 + 48 - 1 - 48) / 24 * 2 * np.pi)
    assert abs(latest["pm10"] - truth) < 3
    assert out["metrics"]["newest_real_reading"] is not None
    assert one(conn, "select count(*) from readings where station_id='openaq-7' and ts > now() - interval '90 hours'")[0] == 0


def test_long_dead_station_is_not_revived(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_with_cams(conn, stale_hours=24 * 40)
    out = pipeline.run(conn, settings)
    assert "openaq-7" not in out["stations"] and out["metrics"]["filled"]["stations"] == 0


def test_real_osm_sites_join_the_run_without_false_d6(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    db.upsert_sites(conn, [{"id": "osm-way-101", "name": "Metro works", "activity": "excavation", "lat": 19.1172,
                            "lon": 72.8561, "area_m2": 9000, "source": "osm", "demo": False}], "K-East")
    conn.commit()
    out = pipeline.run(conn, settings)
    assert one(conn, "select count(*) from safe_windows where run_id=%s and site_id='osm-way-101'", (out["run_id"],))[0] == 48
    assert one(conn, "select components->>'unsensored' from inspection_rank where run_id=%s and site_id='osm-way-101'",
               (out["run_id"],))[0] in ("0", "0.0")
    acts = _case_actions(conn, "osm-way-101")
    assert ("REGISTER_UNSENSORED_SITE", "D6") not in acts and ("REQUEST_SPOT_CHECK", "D1") not in acts


def test_demo_sites_can_be_switched_off(conn, settings, monkeypatch):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    db.upsert_sites(conn, [{"id": "osm-way-101", "name": "Metro works", "activity": "excavation", "lat": 19.1172,
                            "lon": 72.8561, "area_m2": 9000, "source": "osm", "demo": False}], "K-East")
    conn.commit()
    monkeypatch.setenv("DUSTTRACE_DEMO_SITES", "0")
    out = pipeline.run(conn, settings)
    assert [r[0] for r in conn.execute("select distinct site_id from safe_windows where run_id=%s", (out["run_id"],))] == ["osm-way-101"]


def test_verify_stores_how_real_the_latest_run_is(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    assert out["metrics"]["inputs"]["synthetic"] == 1.0  # every station hour this week is synthetic
    chk = pipeline.verify(conn, settings)
    row = one(conn, "select run_id, ok, shares->>'synthetic', jsonb_array_length(problems) from data_checks order by id desc limit 1")
    assert row[0] == out["run_id"] and row[1] is False and float(row[2]) == 1.0 and row[3] >= 2
    assert chk["weather_live"] == 0.0 and any("synthetic weather" in p for p in chk["problems"])
    assert chk["receptors_osm"] == 0 and chk["sites_real"] == 0


def test_verify_measures_the_cams_fill_on_real_stations(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_with_cams(conn, stale_hours=96)
    pipeline.run(conn, settings)
    chk = pipeline.verify(conn, settings)
    st = {s["station_id"]: s for s in chk["stations"]}
    assert st["openaq-7"]["status"] == "stale" and 95 <= st["openaq-7"]["age_h"] <= 98
    h = chk["cams"]["openaq-7"]
    assert h["hours"] >= 24 * 29 and h["mae"] < 10


def test_real_housing_replaces_demo_housing_but_not_demo_schools(conn, settings, monkeypatch):
    from dusttrace import housing
    from dusttrace.sources import ohsome
    calls = []

    def fake_areas(cells, **k):
        calls.append(len(cells))
        return {c["id"]: (20_000.0 if i % 10 == 0 else 0.0) for i, c in enumerate(cells)}
    monkeypatch.setattr(ohsome, "area_by_cell", fake_areas)
    out = pipeline.load_housing_osm(conn, settings)
    assert out["receptors"] > 0 and out["census_2011"] == 823_885
    # spread over the ward's own cells, so the in-ward estimate adds back up to the census figure
    assert out["population_in_ward"] == pytest.approx(823_885, rel=0.01)
    kinds = db.read_receptors(conn, "K-East").groupby(["kind", "source"]).size().to_dict()
    assert ("housing", "seed") not in kinds and kinds[("housing", "osm")] == out["receptors"]
    assert ("school", "seed") in kinds  # no OSM schools yet, so the demo ones stay

    # a refresh with fewer homes drops cells that no longer qualify
    from dusttrace.config import load_seed
    ward = load_seed("K-East")["ward"]
    monkeypatch.setattr(ohsome, "area_by_cell", lambda cells, **k: {housing.in_ward(cells, ward)[0]["id"]: 20_000.0})
    out2 = pipeline.load_housing_osm(conn, settings)
    assert out2["receptors"] == 1
    assert one(conn, "select count(*) from receptors where kind='housing' and source='osm'")[0] == 1


def test_a_coarse_spike_at_a_real_station_reaches_the_agent(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    # A fresh real station next to Site A whose last hours show PM10 up far more than PM2.5.
    db.upsert_station(conn, {"id": "openaq-9", "name": "Chakala test", "source": "openaq", "lat": 19.1175, "lon": 72.8565}, "K-East")
    ts = pd.date_range(end=pipeline.now_hour(), periods=24 * 40, freq="h", tz="UTC")
    pm10 = np.full(len(ts), 60.0)
    pm25 = pm10 * 0.4
    pm10[-3:], pm25[-3:] = 170.0, 34.0
    db.write_readings(conn, pd.DataFrame({"station_id": "openaq-9", "ts": ts, "pm10": pm10, "pm25": pm25}), synthetic=False)
    conn.commit()
    out = pipeline.run(conn, settings)
    sig = out["metrics"]["signatures"]["openaq-9"]
    assert sig["signature"] in ("coarse_work", "coarse_night") and sig["ratio"] < 0.8 * sig["base_ratio"]
    hyp = one(conn, """select hypotheses from cases where site_id='A' and closed_at is null""")[0]
    assert hyp  # the case exists; the signature moved its causes
    assert "dry_windy_hours" in one(conn, "select metrics from runs where id=%s", (out["run_id"],))[0]


def _case_with_mist(conn, at):
    cid = conn.execute("""insert into cases (site_id, state, triggers) values ('A', 'ACTING', '{forecast_spike}')
                          returning id""").fetchone()[0]
    aid = conn.execute("""insert into case_actions (case_id, phase, action, type, route, rule, reason, status, at)
                          values (%s, 'final', 'SCHEDULE_MIST', 'preventive', 'auto', 'D2', 'test', 'done', %s)
                          returning id""", (cid, at.to_pydatetime())).fetchone()[0]
    return cid, aid


def _downwind_station(conn, now, during):
    """A real station 2 km east of Site A under a steady westerly, with 22 days of history."""
    db.upsert_station(conn, {"id": "openaq-11", "name": "East of A", "source": "openaq", "lat": 19.117, "lon": 72.875}, "K-East")
    ts = pd.date_range(end=now, periods=24 * 22, freq="h", tz="UTC")
    wx = pd.DataFrame({"ts": ts, "wind_speed": 3.0, "wind_dir": 270.0, "blh": 600.0, "temp": 30.0, "rh": 60.0, "precip": 0.0})
    db.write_weather(conn, "K-East", wx, now, synthetic=False)
    pm = pd.Series(80.0, index=ts)
    pm[(ts >= now - pd.Timedelta(hours=8)) & (ts < now - pd.Timedelta(hours=2))] = during
    db.write_readings(conn, pd.DataFrame({"station_id": "openaq-11", "ts": ts, "pm10": pm.to_numpy(), "pm25": pm.to_numpy() * 0.4}),
                      synthetic=False)
    conn.commit()


def test_a_verified_drop_closes_the_case(conn, settings):
    now = pipeline.now_hour()
    cid, aid = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    _downwind_station(conn, now, during=55.0)
    out = pipeline.verify_actions(conn, "K-East", now)
    assert out["checked"] == 1 and out["drop"] == 1
    v = one(conn, "select station_id, verdict, round(change_pct) from verifications where action_id=%s", (aid,))
    assert v[0] == "openaq-11" and v[1] == "drop" and v[2] < -25
    assert one(conn, "select closed_at is not null, state from cases where id=%s", (cid,)) == (True, "DONE")
    assert pipeline.verify_actions(conn, "K-East", now)["checked"] == 0  # each action is checked once


def test_no_drop_keeps_the_case_open_and_a_dead_feed_is_insufficient(conn, settings):
    now = pipeline.now_hour()
    cid, aid = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    _downwind_station(conn, now, during=84.0)
    assert pipeline.verify_actions(conn, "K-East", now)["no_drop"] == 1
    assert one(conn, "select closed_at from cases where id=%s", (cid,))[0] is None
    conn.execute("delete from verifications")
    conn.execute("delete from readings where station_id='openaq-11' and ts > %s", ((now - pd.Timedelta(hours=10)).to_pydatetime(),))
    conn.commit()
    assert pipeline.verify_actions(conn, "K-East", now)["insufficient"] == 1
    assert one(conn, "select verdict, note from verifications where action_id=%s", (aid,))[0] == "insufficient"


def test_compare_cams_stores_both_variants_on_one_window(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=90)
    rd = db.read_frame(conn, "select station_id, ts, pm10 from readings")
    rd["ts"] = pd.to_datetime(rd["ts"], utc=True)
    db.write_cams(conn, rd.assign(pm10=rd["pm10"].astype(float) * 0.6, pm25=None))
    conn.commit()
    out = pipeline.compare_cams(conn, settings, days=5)
    assert set(out["metrics"]) == {"without", "with_cams"} and out["origins"] >= 3
    kind, m = one(conn, "select kind, metrics from backtests where id=%s", (out["id"],))
    assert kind == "cams_feature" and m["with_cams"]["1-24"]["n"] == m["without"]["1-24"]["n"]


def test_runs_use_the_cams_features_when_cams_is_stored(conn, settings, monkeypatch):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_with_cams(conn, stale_hours=2)  # a fresh real station with CAMS around it
    out = pipeline.run(conn, settings)
    assert one(conn, "select model from runs where id=%s", (out["run_id"],))[0].endswith("+cams")
    monkeypatch.setenv("DUSTTRACE_CAMS_FEATURES", "0")
    out = pipeline.run(conn, settings)
    assert not one(conn, "select model from runs where id=%s", (out["run_id"],))[0].endswith("+cams")


def _cams_comparison(conn, mode, mae_without, mae_with, f1_without=0.9, f1_with=0.9):
    bucket = lambda mae, f1: {"1-24": {"mae_model": mae, "f1_exceed_model": f1}, "25-48": {"mae_model": mae, "f1_exceed_model": f1}}
    conn.execute("""insert into backtests (ward_id, kind, data_mode, train_end, test_end, origins, metrics)
                    values ('K-East', 'cams_feature', %s, now(), now(), 30, %s)""",
                 (mode, json.dumps({"without": bucket(mae_without, f1_without), "with_cams": bucket(mae_with, f1_with)})))
    conn.commit()


def test_runs_follow_the_latest_real_cams_comparison(conn, settings):
    # Issue #65: on Sep-Nov real data CAMS raised K-East's 1-24 h error (17.42 -> 18.39 µg/m³). Like the
    # festival and upwind inputs, CAMS stays on only while the ward's latest real-data comparison says it helps.
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _real_with_cams(conn, stale_hours=2)
    model = lambda: one(conn, "select model from runs where id=%s", (pipeline.run(conn, settings)["run_id"],))[0]
    _cams_comparison(conn, "synthetic", 17.0, 19.0)  # synthetic evidence decides nothing
    assert model().endswith("+cams")
    _cams_comparison(conn, "live", 17.42, 18.39, 0.927, 0.924)
    assert not model().endswith("+cams")
    _cams_comparison(conn, "live", 10.30, 9.67, 0.57, 0.69)  # the Oct comparison that switched it on
    assert model().endswith("+cams")


def test_an_insufficient_check_is_retried_when_the_feed_backfills(conn, settings):
    now = pipeline.now_hour()
    cid, aid = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    _downwind_station(conn, now, during=55.0)
    window = conn.execute("""select ts, pm10 from readings where station_id='openaq-11' and ts >= %s and ts < %s""",
                          ((now - pd.Timedelta(hours=8)).to_pydatetime(), (now - pd.Timedelta(hours=2)).to_pydatetime())).fetchall()
    conn.execute("delete from readings where station_id='openaq-11' and ts >= %s", ((now - pd.Timedelta(hours=8)).to_pydatetime(),))
    conn.commit()
    assert pipeline.verify_actions(conn, "K-East", now)["insufficient"] == 1
    assert pipeline.verify_actions(conn, "K-East", now + pd.Timedelta(hours=1))["checked"] == 0  # not again within 6 h
    with conn.cursor() as cur:  # CPCB backfills the outage
        cur.executemany("insert into readings (station_id, ts, pm10, synthetic) values ('openaq-11', %s, %s, false)", window)
    conn.commit()
    out = pipeline.verify_actions(conn, "K-East", now + pd.Timedelta(hours=7))
    assert out["drop"] == 1
    assert one(conn, "select count(*), max(verdict) from verifications where action_id=%s", (aid,)) == (1, "drop")


def test_a_station_belongs_to_the_nearer_ward_whoever_finds_it_first(conn, settings):
    from dusttrace.config import load_seed
    db.upsert_seed(conn, load_seed("P-North"))
    malad = {"id": "openaq-77", "name": "Malad West", "source": "openaq", "lat": 19.1864, "lon": 72.8485}
    db.upsert_station(conn, malad, "K-East")   # K-East's wide search finds it first
    db.upsert_station(conn, malad, "P-North")
    assert one(conn, "select ward_id from stations where id='openaq-77'")[0] == "P-North"
    chakala = {"id": "openaq-78", "name": "Chakala", "source": "openaq", "lat": 19.1102, "lon": 72.8622}
    db.upsert_station(conn, chakala, "K-East")
    db.upsert_station(conn, chakala, "P-North")  # P-North's search reaching it doesn't take it
    assert one(conn, "select ward_id from stations where id='openaq-78'")[0] == "K-East"
    assert one(conn, "select boundary->>'type' from wards where id='P-North'")[0] == "Polygon"
    # Order doesn't matter: Powai, found first (and only) by P-North's wider search, is still K-East's.
    powai = {"id": "openaq-79", "name": "Powai", "source": "openaq", "lat": 19.1375, "lon": 72.9151}
    db.upsert_station(conn, powai, "P-North")
    assert one(conn, "select ward_id from stations where id='openaq-79'")[0] == "K-East"


def test_p_north_runs_end_to_end_with_no_demo_sites(conn, settings):
    import dataclasses
    from dusttrace.config import load_seed
    pn = dataclasses.replace(settings, ward_id="P-North")
    db.upsert_seed(conn, load_seed("P-North"))
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    pipeline.ingest(conn, pn, mode="synthetic", days=60)
    out = pipeline.run(conn, pn)
    assert out["data_mode"] == "synthetic"
    assert one(conn, "select ward_id from runs where id=%s", (out["run_id"],))[0] == "P-North"
    assert one(conn, "select count(*) from safe_windows where run_id=%s", (out["run_id"],))[0] == 0  # no sites yet
    k = pipeline.run(conn, settings)  # K-East is untouched by P-North's run
    assert one(conn, "select count(distinct site_id) from safe_windows where run_id=%s", (k["run_id"],))[0] == 6


def test_osm_sites_outside_the_ward_or_gone_from_osm_are_retired(conn, settings, monkeypatch):
    from dusttrace.sources import ohsome
    inside = {"id": "osm-way-1", "name": "Inside K/E", "activity": "excavation", "lat": 19.1172, "lon": 72.8561,
              "area_m2": 9000, "source": "osm", "demo": False}
    outside = {**inside, "id": "osm-way-2", "name": "Goregaon, P/S ward", "lat": 19.1689, "lon": 72.8427}
    monkeypatch.setattr(pipeline, "fetch_osm_sites", lambda bbox: ([inside, outside], "ohsome"))
    db.upsert_sites(conn, [outside], "K-East")  # loaded by an earlier, box-only pull
    conn.commit()
    assert pipeline.load_sites_osm(conn, settings) == 1
    rows = dict(conn.execute("select id, active from sites where source='osm'").fetchall())
    assert rows == {"osm-way-1": True, "osm-way-2": False}
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    out = pipeline.run(conn, settings)
    planned = {r[0] for r in conn.execute("select distinct site_id from safe_windows where run_id=%s", (out["run_id"],))}
    assert "osm-way-1" in planned and "osm-way-2" not in planned


def test_two_wards_housing_does_not_collide(conn, settings, monkeypatch):
    import dataclasses
    from dusttrace.config import load_seed
    from dusttrace.sources import ohsome
    db.upsert_seed(conn, load_seed("P-North"))
    monkeypatch.setattr(ohsome, "area_by_cell", lambda cells, **k: {c["id"]: 20_000.0 for c in cells})
    k = pipeline.load_housing_osm(conn, settings)
    p = pipeline.load_housing_osm(conn, dataclasses.replace(settings, ward_id="P-North"))
    counts = dict(conn.execute("""select ward_id, count(*) from receptors where kind='housing' and source='osm'
                                  group by ward_id""").fetchall())
    assert counts == {"K-East": k["receptors"], "P-North": p["receptors"]}
    # each ward's homes sit in its own box
    lat = dict(conn.execute("select ward_id, avg(lat) from receptors where kind='housing' and source='osm' group by 1").fetchall())
    assert float(lat["K-East"]) < 19.15 < float(lat["P-North"])


def test_a_node_is_provisioned_with_a_one_time_key_stored_only_as_a_hash(conn, settings):
    import hashlib
    key = db.add_node(conn, {"id": "node-marol-school", "name": "Marol school roof", "host_kind": "school",
                             "lat": 19.1172, "lon": 72.8790}, "K-East")
    conn.commit()
    row = one(conn, "select key_hash, active, ward_id from nodes where id='node-marol-school'")
    assert row[0] == hashlib.sha256(key.encode()).hexdigest() and key not in row[0]
    assert row[1] is True and row[2] == "K-East" and len(key) >= 32
    # Re-provisioning rotates the key: the old one stops matching.
    key2 = db.add_node(conn, {"id": "node-marol-school", "name": "Marol school roof", "host_kind": "school",
                              "lat": 19.1172, "lon": 72.8790}, "K-East")
    assert key2 != key and one(conn, "select key_hash from nodes where id='node-marol-school'")[0] == hashlib.sha256(key2.encode()).hexdigest()


def _node_with_hours(conn, node_id, lat, lon, now, pm10_by_hour, receptor_id=None, host_kind="school", minutes=(0, 20, 40)):
    """A node whose minute readings average to the given PM10 per hour (corrected = raw at RH 0)."""
    db.add_node(conn, {"id": node_id, "name": node_id, "host_kind": host_kind, "lat": lat, "lon": lon,
                       "receptor_id": receptor_id}, "K-East")
    with conn.cursor() as cur:
        cur.executemany(
            """insert into node_readings (node_id, ts, pm25_raw, pm10_raw, rh, pm25_corrected, pm10_corrected)
               values (%s, %s, %s, %s, 0, %s, %s)""",
            [(node_id, (h + pd.Timedelta(minutes=m)).to_pydatetime(), v * 0.4, v, v * 0.4, v)
             for h, v in pm10_by_hour.items() for m in minutes])
    conn.commit()


def test_a_fix_check_uses_a_node_beside_the_site(conn, settings):
    now = pipeline.now_hour()
    cid, aid = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    ts = pd.date_range(end=now, periods=24 * 22, freq="h", tz="UTC")
    wx = pd.DataFrame({"ts": ts, "wind_speed": 3.0, "wind_dir": 270.0, "blh": 600.0, "temp": 30.0, "rh": 60.0, "precip": 0.0})
    db.write_weather(conn, "K-East", wx, now, synthetic=False)
    window = (ts >= now - pd.Timedelta(hours=8)) & (ts < now - pd.Timedelta(hours=2))
    _node_with_hours(conn, "node-east-of-a", 19.117, 72.861, now,   # ~0.5 km east of Site A, downwind
                     {t: (50.0 if w else 80.0) for t, w in zip(ts, window)})
    out = pipeline.verify_actions(conn, "K-East", now)
    assert out["drop"] == 1
    v = one(conn, "select node_id, station_id, verdict from verifications where action_id=%s", (aid,))
    assert v == ("node-east-of-a", None, "drop")


def _past_exposure(conn, site, receptor, ts, issued):
    """The forecast in force at `ts` (a run issued at `issued`) had `site`'s plume over `receptor`."""
    run_id = db.create_run(conn, "K-East", issued.to_pydatetime(), "synthetic", "test", {})
    conn.execute("insert into exposures (run_id, site_id, receptor_id, ts, conc) values (%s,%s,%s,%s,30)",
                 (run_id, site, receptor, ts.to_pydatetime()))
    conn.commit()


def test_the_receptor_signal_goes_to_the_site_whose_plume_was_there_when_the_node_read_high(conn, settings):
    now = pipeline.now_hour()
    rid = one(conn, "select id from receptors where kind='school' limit 1")[0]
    hot_hour = now - pd.Timedelta(hours=2)
    _node_with_hours(conn, "node-at-school", 19.11, 72.86, now, {hot_hour: 150.0}, receptor_id=rid)
    _past_exposure(conn, "A", rid, hot_hour, issued=now - pd.Timedelta(hours=6))                       # A's plume, that hour
    _past_exposure(conn, "B", rid, now - pd.Timedelta(hours=20), issued=now - pd.Timedelta(hours=24))  # B's, a day earlier
    # Hourly runs: one issued exactly at the hot hour forecasts only the hours after it, so it isn't the
    # forecast in force at that hour.
    _past_exposure(conn, "C", rid, hot_hour + pd.Timedelta(hours=1), issued=hot_hour)
    assert db.hot_node_sites(conn, "K-East", now) == {"A"}


def test_a_hot_node_reaches_the_agent_through_the_run(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    now = pipeline.now_hour()
    rid = one(conn, "select id from receptors where kind='school' limit 1")[0]
    hot_hour = now - pd.Timedelta(hours=1)
    _node_with_hours(conn, "node-at-school", 19.11, 72.86, now, {hot_hour: 150.0}, receptor_id=rid)
    _past_exposure(conn, "D", rid, hot_hour, issued=now - pd.Timedelta(hours=5))  # D always has a case (unsensored)
    pipeline.run(conn, settings)
    assert "receptor monitor" in one(conn, "select signals from cases where site_id='D' and closed_at is null")[0]


def test_a_node_without_history_does_not_take_the_verdict_from_a_station(conn, settings):
    now = pipeline.now_hour()
    cid, aid = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    _downwind_station(conn, now, during=55.0)  # real station 2 km downwind, 22 days of history
    db.add_node(conn, {"id": "node-new", "name": "New node", "host_kind": "school", "lat": 19.117, "lon": 72.861}, "K-East")
    conn.commit()                              # 0.5 km downwind, no readings yet
    assert pipeline.verify_actions(conn, "K-East", now)["drop"] == 1
    assert one(conn, "select station_id, node_id from verifications where action_id=%s", (aid,)) == ("openaq-11", None)


# Issue #56: D8, D9 and D10 on measured station data.
WORKS = {"id": "osm-way-101", "name": "Metro works", "activity": "excavation", "lat": 19.1172, "lon": 72.8561,
         "area_m2": 9000, "source": "osm", "demo": False}


def _background_stations(conn, ts):
    """Two real stations 5-6 km away at 60 µg/m³: the rest of the network a local exceedance must stand above."""
    for sid, lat, lon in (("openaq-24", 19.085, 72.84), ("openaq-25", 19.16, 72.92)):
        db.upsert_station(conn, {"id": sid, "name": sid, "source": "openaq", "lat": lat, "lon": lon}, "K-East")
        db.write_readings(conn, pd.DataFrame({"station_id": sid, "ts": ts, "pm10": 60.0, "pm25": 24.0}), synthetic=False)


def _works_upwind_of_a_station(conn, days_ago, ratio=0.2, synthetic=False):
    """A real OSM site 300 m west of a real station under a measured westerly, so its plume adds 20-40 µg/m³
    there. The station's PM10 sits at 60 (PM2.5/PM10 0.4) except one hour on each of `days_ago`, when it reads
    140 with PM2.5/PM10 `ratio`."""
    db.upsert_sites(conn, [WORKS], "K-East")
    db.upsert_station(conn, {"id": "openaq-21", "name": "East of the works", "source": "openaq",
                             "lat": 19.1172, "lon": 72.8590}, "K-East")
    now = pipeline.now_hour()
    ts = pd.date_range(end=now, periods=24 * 40, freq="h", tz="UTC")
    wx = pd.DataFrame({"ts": ts[-24 * 9:], "wind_speed": 3.0, "wind_dir": 270.0, "blh": 600.0, "temp": 30.0,
                       "rh": 60.0, "precip": 0.0})
    db.write_weather(conn, "K-East", wx, now, synthetic=False)
    pm10, pm25 = pd.Series(60.0, index=ts), pd.Series(24.0, index=ts)
    for d in days_ago:
        t = now - pd.Timedelta(days=d, hours=2)
        pm10[t], pm25[t] = 140.0, 140.0 * ratio
    db.write_readings(conn, pd.DataFrame({"station_id": "openaq-21", "ts": ts, "pm10": pm10.to_numpy(),
                                          "pm25": pm25.to_numpy()}), synthetic=synthetic)
    _background_stations(conn, ts)
    conn.commit()
    return now


def _report(conn, site="osm-way-101", ago="1 day"):
    conn.execute("insert into citizen_reports (site_id, kind, at) values (%s, 'dry_excavation', now() - %s::interval)",
                 (site, ago))
    conn.commit()


def test_d8_three_days_of_measured_exceedances_downwind_propose_a_notice_to_the_officer(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _works_upwind_of_a_station(conn, days_ago=[1, 3, 5])
    _report(conn)  # D1: a second, independent signal
    out = pipeline.run(conn, settings)
    ev = one(conn, "select metrics->'evidence'->'osm-way-101' from runs where id=%s", (out["run_id"],))[0]
    assert ev["exceedances_7d"] == 3 and ev["non_construction"] is False and len(ev["days"]) == 3
    hours = [h for d in ev["days"].values() for h in d["hours"]]  # the station hours and winds behind each day
    assert {(h["station"], h["pm10"], h["background"], h["wind_dir"], h["wind_speed"]) for h in hours} == \
        {("East of the works", 140.0, 60.0, 270, 3.0)}
    # What the Cases page lists: the ward's open cases with their actions; a proposed one gets Approve / Decline.
    rows = conn.execute("""select c.state, a.route, a.rule, a.status, a.reason from cases c join sites s on s.id = c.site_id
                             join case_actions a on a.case_id = c.id
                            where c.closed_at is null and s.ward_id='K-East' and c.site_id='osm-way-101'
                              and a.phase='final' and a.action='ISSUE_NOTICE'""").fetchall()
    assert len(rows) == 1
    state, route, rule, status, reason = rows[0]
    assert (state, route, rule, status) == ("APPROVAL_ROUTING", "L1", "D8", "proposed")
    assert "on 3 days in 7" in reason and "East of the works 140 µg/m³ against 60 µg/m³ at the other stations" in reason
    assert "from this site's plume" in reason and "wind from 270° at 3.0 m/s" in reason
    assert "station attribution" in one(conn, "select signals from cases where site_id='osm-way-101' and closed_at is null")[0]


def test_city_wide_haze_is_not_attributed_to_a_site(conn, settings):
    now = _works_upwind_of_a_station(conn, days_ago=[1, 3, 5])
    sites = db.read_sites(conn, "K-East")
    ev, _ = pipeline.rule_evidence(conn, "K-East", sites, now, db.site_signals(conn, "K-East"))
    assert ev["osm-way-101"]["exceedances_7d"] == 3 and ev["osm-way-101"]["exceedance_days"][0]["background"] == 60.0
    # The same three hours, but the whole network was as high: regional haze, nothing local to attribute.
    hazy = [(now - pd.Timedelta(days=d, hours=2)).to_pydatetime() for d in (1, 3, 5)]
    conn.execute("update readings set pm10 = 140 where station_id in ('openaq-24', 'openaq-25') and ts = any(%s)", (hazy,))
    conn.commit()
    ev, _ = pipeline.rule_evidence(conn, "K-East", sites, now, db.site_signals(conn, "K-East"))
    assert ev["osm-way-101"]["exceedances_7d"] == 0


def test_d8_two_days_of_measured_exceedances_are_not_enough(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _works_upwind_of_a_station(conn, days_ago=[1, 3])
    _report(conn)
    pipeline.run(conn, settings)
    assert not conn.execute("""select 1 from case_actions a join cases c on c.id = a.case_id
                                where c.site_id='osm-way-101' and a.action='ISSUE_NOTICE'""").fetchall()
    assert "repeat_exceedance" not in one(conn, "select triggers from cases where site_id='osm-way-101' and closed_at is null")[0]


def test_d8_never_counts_synthetic_or_cams_filled_hours(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _works_upwind_of_a_station(conn, days_ago=[1, 3, 5], synthetic=True)  # the same spikes, but synthetic
    # A real station beside it whose feed stopped 4 days ago; CAMS since then corrects to about 300 µg/m³.
    db.upsert_station(conn, {"id": "openaq-22", "name": "Stale beside it", "source": "openaq",
                             "lat": 19.1172, "lon": 72.8590}, "K-East")
    now = pipeline.now_hour()
    ts = pd.date_range(end=now, periods=24 * 70, freq="h", tz="UTC")
    truth = pd.Series(np.where(ts > now - pd.Timedelta(hours=96), 300.0, 60.0 + 10 * np.sin(np.arange(len(ts)) / 24 * 2 * np.pi)), index=ts)
    real = truth[ts <= now - pd.Timedelta(hours=96)]
    db.write_readings(conn, pd.DataFrame({"station_id": "openaq-22", "ts": real.index, "pm10": real.to_numpy(),
                                          "pm25": real.to_numpy() * 0.4}), synthetic=False)
    db.write_cams(conn, pd.DataFrame({"station_id": "openaq-22", "ts": ts, "pm10": truth.to_numpy() * 0.6, "pm25": None}))
    _report(conn)
    conn.commit()
    out = pipeline.run(conn, settings)
    assert out["metrics"]["filled"]["stations"] == 1  # the stale station was filled, far above 100 ...
    triggers = one(conn, "select triggers from cases where site_id='osm-way-101' and closed_at is null")[0]
    assert "repeat_exceedance" not in triggers        # ... and neither kind of hour counted
    sites = db.read_sites(conn, "K-East")
    ev, att = pipeline.rule_evidence(conn, "K-East", sites, now, db.site_signals(conn, "K-East"))
    assert ev["osm-way-101"]["exceedances_7d"] == 0 and att["osm-way-101"] == []


def test_d10_pm25_carried_exceedances_are_referred_and_the_case_closes_once_approved(conn, settings):
    from dusttrace import agent
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _works_upwind_of_a_station(conn, days_ago=[1, 3, 5], ratio=0.75)  # PM2.5 carried every spike: combustion
    _report(conn)
    pipeline.run(conn, settings)
    acts = _case_actions(conn, "osm-way-101")
    assert acts[("REFER_NON_CONSTRUCTION", "D10")] == "proposed"
    assert not {a for a, _ in acts} & (agent.SITE_ACTIONS | agent.ENFORCEMENT_FROM_CAUSE)
    reason = one(conn, """select a.reason from case_actions a join cases c on c.id = a.case_id where c.site_id='osm-way-101'
                           and a.action='REFER_NON_CONSTRUCTION'""")[0]
    assert "PM2.5 carried the PM10 spikes on 3 of the 3 days" in reason and "East of the works" in reason

    conn.execute("""update case_actions set status='approved', decided_by='test', decided_at=now()
                     where action='REFER_NON_CONSTRUCTION'""")
    conn.commit()
    pipeline.run(conn, settings)
    closed = one(conn, """select c.id, c.state, c.closed_at is not null from cases c where c.site_id='osm-way-101'""")
    assert closed[1:] == ("DONE", True)
    close = one(conn, "select route, rule, status from case_actions where case_id=%s and action='CLOSE_NO_ACTION'", (closed[0],))
    assert close == ("auto", "D10", "done")
    pipeline.run(conn, settings)  # still referred: no new case is opened for the site
    assert one(conn, "select count(*) from cases where site_id='osm-way-101'")[0] == 1


def test_a_verified_drop_is_recorded_as_close_no_action(conn, settings):
    now = pipeline.now_hour()
    cid, _ = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    _downwind_station(conn, now, during=55.0)
    pipeline.verify_actions(conn, "K-East", now)
    row = one(conn, "select route, rule, status, reason from case_actions where case_id=%s and action='CLOSE_NO_ACTION'", (cid,))
    assert row[:3] == ("auto", "verified drop", "done") and row[3].startswith("Verified: PM10 at East of A")


def _accepted_avoid_hour(conn, site, hour, accepted=True):
    """A run issued 2 h before `hour` gave `site` an Avoid window at `hour`; its manager accepted the plan an hour before."""
    run_id = db.create_run(conn, "K-East", (hour - pd.Timedelta(hours=2)).to_pydatetime(), "live", "test", {})
    conn.execute("insert into safe_windows (run_id, site_id, ts, status, reason) values (%s,%s,%s,'avoid','test')",
                 (run_id, site, hour.to_pydatetime()))
    if accepted:
        conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_at) values (%s,%s,1,%s)",
                     (site, run_id, (hour - pd.Timedelta(hours=1)).to_pydatetime()))


def test_d8_a_window_counts_as_ignored_only_on_measured_evidence_at_the_gate(conn, settings):
    now = pipeline.now_hour()
    day = lambda k: now.normalize() - pd.Timedelta(days=k) + pd.Timedelta(hours=5)  # 10:30 IST, k days ago
    db.add_node(conn, {"id": "node-gate-a", "name": "Gate of A", "host_kind": "site_gate", "site_id": "A",
                       "lat": 19.1172, "lon": 72.8565}, "K-East")
    db.upsert_station(conn, {"id": "openaq-23", "name": "Ambient", "source": "openaq", "lat": 19.11, "lon": 72.87}, "K-East")
    gate, ambient = {}, {}
    for k in (1, 2, 3, 4, 5):
        _accepted_avoid_hour(conn, "A", day(k), accepted=(k != 4))
        gate[day(k)], ambient[day(k)] = 200.0, 60.0
    gate[day(3)] = 100.0           # under twice the ambient: followed
    del ambient[day(5)]            # no measured ambient that hour: no evidence, so not ignored
    _accepted_avoid_hour(conn, "B", day(1))  # B has no gate node: silence is not evidence
    with conn.cursor() as cur:
        cur.executemany("""insert into node_readings (node_id, ts, pm25_raw, pm10_raw, rh, pm25_corrected, pm10_corrected)
                           values ('node-gate-a', %s, %s, %s, 0, %s, %s)""",
                        [(t.to_pydatetime(), v * 0.4, v, v * 0.4, v) for t, v in gate.items()])
        cur.executemany("insert into readings (station_id, ts, pm10, synthetic) values ('openaq-23', %s, %s, false)",
                        [(t.to_pydatetime(), v) for t, v in ambient.items()])
    conn.commit()
    # Day 1 and day 2 count; day 3 was under 2x, day 4's plan wasn't accepted, day 5 has no ambient.
    assert db.ignored_windows(conn, "K-East", now) == {"A": 2}
    assert db.ignored_windows(conn, "K-East", day(2)) == {"A": 1}  # nothing after now is visible
    ev, _ = pipeline.rule_evidence(conn, "K-East", db.read_sites(conn, "K-East"), now, db.site_signals(conn, "K-East"))
    assert ev["A"]["ignored_windows"] == 2 and ev["B"]["ignored_windows"] == 0


def test_replay_sees_nothing_after_its_as_of_hour_and_writes_nothing(conn, settings):
    now = _works_upwind_of_a_station(conn, days_ago=[1, 3, 5])
    _report(conn, ago="1 day")
    before = one(conn, "select count(*) from cases")[0]
    past = pipeline.replay_rules(conn, settings, now - pd.Timedelta(days=2))
    site = next(s for s in past["sites"] if s["site_id"] == "osm-way-101")
    assert site["exceedance_days"] == 2 and all(h["ts"] <= now - pd.Timedelta(days=2) for h in site["hours"])
    assert "citizen reports" not in site["signals"] and not any(a["action"] == "ISSUE_NOTICE" for a in site["actions"])
    today = next(s for s in pipeline.replay_rules(conn, settings, now)["sites"] if s["site_id"] == "osm-way-101")
    assert today["exceedance_days"] == 3
    assert {"action": "ISSUE_NOTICE", "route": "L1", "rule": "D8", "status": "proposed"}.items() <= \
        next(a for a in today["actions"] if a["action"] == "ISSUE_NOTICE").items()
    assert one(conn, "select count(*) from cases")[0] == before


def test_d9_stop_work_is_proposed_to_l2_with_a_confirmed_violation_d8_and_a_school_exposed(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    now = _works_upwind_of_a_station(conn, days_ago=[1, 3, 5])
    rid = one(conn, "select id from receptors where kind='school' limit 1")[0]
    hot_hour = now - pd.Timedelta(hours=1)
    _node_with_hours(conn, "node-at-school", 19.11, 72.86, now, {hot_hour: 150.0}, receptor_id=rid)
    _past_exposure(conn, "osm-way-101", rid, hot_hour, issued=now - pd.Timedelta(hours=5))
    pipeline.run(conn, settings)
    first = _case_actions(conn, "osm-way-101")
    # The school's node and the station both tie the dust to the site through the wind alone: no notice yet.
    assert ("RECOMMEND_STOP_WORK", "D9") not in first and ("ISSUE_NOTICE", "D8") not in first
    conn.execute("insert into inspections (site_id, outcome, note, officer) values ('osm-way-101','violation','dry cutting','test')")
    conn.commit()
    pipeline.run(conn, settings)
    acts = _case_actions(conn, "osm-way-101")
    assert acts[("ISSUE_NOTICE", "D8")] == "proposed" and acts[("RECOMMEND_STOP_WORK", "D9")] == "proposed"
    stop = one(conn, """select a.route from case_actions a join cases c on c.id = a.case_id
                         where c.site_id='osm-way-101' and a.action='RECOMMEND_STOP_WORK' and a.phase='final'""")
    assert stop[0] == "L2"
    assert "node_at_school_or_hospital" in one(conn, "select triggers from cases where site_id='osm-way-101' and closed_at is null")[0]


def _pin_forecast_weather(conn):
    """Calm easterly air at 06:00 and 20:00-22:00 IST (site A's plume onto the school west of it: Avoid) and a westerly
    breeze otherwise, so the run has Avoid hours with better hours the same day whatever the synthetic weather."""
    calm = "extract(hour from ts at time zone 'Asia/Kolkata') in (6, 20, 21)"
    conn.execute(f"""update weather_hourly set precip = 0, wind_dir = case when {calm} then 73 else 270 end,
                       wind_speed = case when {calm} then 1.2 else 4 end, blh = case when {calm} then 200 else 1200 end
                     where ward_id = 'K-East' and ts > now() - interval '3 hours'""")
    conn.commit()


def test_run_stores_exposure_avoided_per_site_and_for_the_ward(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _pin_forecast_weather(conn)
    rid = pipeline.run(conn, settings)["run_id"]
    rows = {r[0]: r[1:] for r in conn.execute(
        """select site_id, without_plan, with_plan, avoided, avoided_pct, without_15, with_15, avoided_15, avoided_15_pct,
                  moved_hours, stuck_hours, without_ward from exposure_avoided where run_id=%s""", (rid,)).fetchall()}
    assert sorted(rows) == list("ABCDEF")
    allowed = "extract(epoch from ({} at time zone 'Asia/Kolkata')::time) / 3600 between 6 and 21"  # ends by 22:00
    # The 15 µg/m³ figure by hand from the exposures rows: people x µg/m³ added, over the hours 06:00-22:00 IST.
    by_hand = dict(conn.execute(
        f"""select s.id, coalesce(sum(r.population * e.conc::float8) filter (where {allowed.format('e.ts')}), 0)
              from sites s left join exposures e on e.site_id = s.id and e.run_id = %s
              left join receptors r on r.id = e.receptor_id where s.ward_id = 'K-East' group by s.id""", (rid,)).fetchall())
    per_hour = {r[0]: r[1:] for r in conn.execute(
        f"""select site_id, sum(person_exposure::float8) filter (where {allowed.format('ts')}),
                   sum(avoided::float8), sum(avoided_15::float8),
                   count(*) filter (where status = 'avoid' and {allowed.format('ts')}),
                   sum(person_exposure_ward::float8) filter (where {allowed.format('ts')})
              from safe_windows where run_id=%s group by site_id""", (rid,)).fetchall()}
    for sid, (wo, wi, av, pct, wo15, wi15, av15, pct15, moved, stuck, wo_ward) in rows.items():
        hour_wo, hour_av, hour_av15, avoid_hours, hour_wo_ward = per_hour[sid]
        assert wo_ward == pytest.approx(hour_wo_ward, rel=1e-4, abs=5) and 0 <= wo_ward <= wo + 1  # inside the boundary
        assert wo15 == pytest.approx(float(by_hand[sid]), rel=1e-4, abs=1)
        assert wo == pytest.approx(hour_wo, rel=1e-4, abs=5) and wo >= wo15 - 1  # faint dust adds to the rows
        assert av >= 0 and av15 >= 0 and wi == pytest.approx(wo - av, abs=1) and wi15 == pytest.approx(wo15 - av15, abs=1)
        assert av == pytest.approx(hour_av, rel=1e-4, abs=5) and av15 == pytest.approx(hour_av15, rel=1e-4, abs=5)
        assert moved + stuck == avoid_hours
        if avoid_hours == 0:
            assert av == av15 == 0
        if wo:
            assert pct == pytest.approx(100 * av / wo, abs=0.01)
    # Each moved hour names an open hour of the same IST day, lower on both counts, and its gain is what it keeps off.
    moves = conn.execute(
        """select (w.ts at time zone 'Asia/Kolkata')::date = (d.ts at time zone 'Asia/Kolkata')::date, d.status,
                  w.person_exposure - d.person_exposure, w.avoided, w.person_exposure_15 - d.person_exposure_15, w.avoided_15
             from safe_windows w join safe_windows d on d.run_id = w.run_id and d.site_id = w.site_id and d.ts = w.move_to
            where w.run_id=%s""", (rid,)).fetchall()
    assert len(moves) == sum(r[8] for r in rows.values()) > 0
    for same_day, status, gain, avoided, gain15, avoided15 in moves:
        assert same_day and status != "avoid" and gain > 0 and gain15 > 0
        assert avoided == pytest.approx(gain, rel=1e-3, abs=1) and avoided15 == pytest.approx(gain15, rel=1e-3, abs=1)
    assert one(conn, "select count(*) from safe_windows where run_id=%s and move_to is not null and status <> 'avoid'",
               (rid,))[0] == 0
    ward = one(conn, """select sites, avoided, demo_sites, demo_avoided, accepted_plans, accepted_avoided
                          from exposure_avoided_ward where run_id=%s""", (rid,))
    assert ward[:2] == (0, 0)  # the seed's sites are all demo: kept out of the ward total, and counted apart
    assert ward[2] == 6 and ward[3] == pytest.approx(sum(r[2] for r in rows.values()), abs=1)
    assert ward[4:] == (0, 0)


def test_the_ward_view_counts_what_accepted_plans_keep_off_people(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _pin_forecast_weather(conn)
    rid = pipeline.run(conn, settings)["run_id"]
    site, first = one(conn, """select site_id, min(ts) from safe_windows where run_id=%s and move_to is not null
                                group by site_id order by 2, 1 limit 1""", (rid,))
    other = one(conn, "select min(site_id) from safe_windows where run_id=%s and move_to is not null and site_id <> %s",
                (rid, site))[0]
    conn.execute("update sites set demo = false where id = %s", (site,))  # a real site; the rest stay demo
    ward = "select sites, avoided, accepted_plans, accepted_sites, accepted_avoided from exposure_avoided_ward where run_id=%s"
    assert one(conn, ward, (rid,))[0] == 1 and one(conn, ward, (rid,))[2:] == (0, 0, 0)
    assert one(conn, "select without_ward from exposure_avoided_ward where run_id=%s", (rid,))[0] == pytest.approx(
        one(conn, "select without_ward from exposure_avoided where run_id=%s and site_id=%s", (rid, site))[0])

    # The manager accepts the plan an hour before the site's first moved hour.
    at = first - pd.Timedelta(hours=1)
    conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_at) values (%s,%s,1,%s)",
                 (site, rid, at))
    issued = one(conn, "select issued_at from runs where id=%s", (rid,))[0]
    kept = one(conn, """select sum(avoided::float8) from safe_windows where run_id=%s and site_id=%s and move_to >= %s
                          and ts >= %s and ts <= %s""", (rid, site, at, at, issued + pd.Timedelta(hours=24)))[0]
    assert kept > 0 and one(conn, ward, (rid,))[2:4] == (1, 1)
    assert one(conn, ward, (rid,))[4] == pytest.approx(kept, rel=1e-6)
    # Accepting again later takes over the hours after it; nothing is counted twice.
    conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_at) values (%s,%s,1,%s)",
                 (site, rid, at + pd.Timedelta(minutes=30)))
    assert one(conn, ward, (rid,))[4] == pytest.approx(kept, rel=1e-6)
    # A demo site's accepted plan stays out of the ward figure.
    if other:
        conn.execute("insert into plan_acceptances (site_id, run_id, avoid_hours, accepted_at) values (%s,%s,1,%s)",
                     (other, rid, issued))
        assert one(conn, ward, (rid,))[3:] == (1, pytest.approx(kept, rel=1e-6))
    conn.rollback()


def test_forecast_rain_reaches_the_windows_through_the_run(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    conn.execute("update weather_hourly set precip = 3 where ward_id = 'K-East' and ts > now() - interval '3 hours'")
    conn.commit()
    rid = pipeline.run(conn, settings)["run_id"]
    rows = conn.execute("select status, reason, person_exposure from safe_windows where run_id=%s", (rid,)).fetchall()
    assert rows and all(s != "avoid" and "rain (3.0 mm) keeps the dust down" in r and pe == 0 for s, r, pe in rows)
    assert one(conn, "select count(*) from exposures where run_id=%s", (rid,))[0] == 0
    assert one(conn, "select max(avoided) from exposure_avoided where run_id=%s", (rid,))[0] == 0


# Issue #72: the Node alert, photo requests an officer answers, state history, the case file, fixes per cause.
JPEG = bytes.fromhex("ffd8ffd9")  # the console checks the photo; the engine only reads that a reply has one


def test_a_school_node_above_100_in_its_last_complete_hour_is_one_node_alert_and_below_is_none(conn, settings):
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    now = pipeline.now_hour()
    hour, most = pd.Timedelta(hours=1), range(50)  # a node sends a reading a minute; 45 of 60 make a complete hour
    _node_with_hours(conn, "node-hot-school", 19.1125, 72.872, now, {now - 2 * hour: 80.0, now - hour: 146.0},
                     receptor_id="r-school-1", minutes=most)
    _node_with_hours(conn, "node-cooled-school", 19.1157, 72.8515, now, {now - 2 * hour: 180.0, now - hour: 70.0},
                     receptor_id="r-school-4", minutes=most)  # above 100 earlier, below it in its last complete hour
    _node_with_hours(conn, "node-sparse-school", 19.115, 72.8895, now, {now - hour: 160.0}, receptor_id="r-school-2",
                     minutes=range(10))  # 10 minutes of the hour: too few to call the hour
    _node_with_hours(conn, "node-just-now", 19.1178, 72.8785, now, {now: 170.0}, receptor_id="r-school-5",
                     minutes=(1,))  # one reading in the hour still running
    _node_with_hours(conn, "node-homes", 19.1095, 72.869, now, {now - hour: 160.0}, receptor_id="r-house-1",
                     host_kind="housing", minutes=most)
    out = pipeline.run(conn, settings)
    rows = conn.execute("select node_id, site_id, case_id, title, action from alerts where run_id=%s and kind='node'",
                        (out["run_id"],)).fetchall()
    assert len(rows) == 1
    node_id, site_id, case_id, title, action = rows[0]
    assert (node_id, site_id, case_id) == ("node-hot-school", None, None)
    assert title.startswith("School near Chakala (demo): PM10 146 µg/m³ at its DustTrace Node")
    assert action.startswith("Tell the school to close windows and run purifiers")


def _photo_request(conn, settings, monkeypatch):
    """Site A has a monitor and gets a D8 notice on station attribution alone, so D1 asks the site for a photo.

    D4 reads the site sensor over the latest working hours (08-19 IST), so on the wall clock A's simulated
    sensor adds "site sensor" as a second line for half the day, and D1 asks for nothing. Held quiet here."""
    monkeypatch.setattr(audit, "hot_hours", lambda *a, **k: {})
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    _works_upwind_of_a_station(conn, days_ago=[1, 3, 5])
    pipeline.run(conn, settings)
    return one(conn, """select a.id from case_actions a join cases c on c.id = a.case_id where c.site_id='A' and c.closed_at is null
                          and a.phase='final' and a.action='REQUEST_SITE_PHOTO' and a.status='requested'""")[0]


def _reply(conn, action_id, finding):
    """What the Cases page stores: the photo the officer received and what it shows, or, with no finding, not received."""
    got = finding is not None
    if got:
        conn.execute("update case_actions set status='answered' where id=%s", (action_id,))
    conn.execute("""insert into evidence_replies (action_id, received, finding, jpeg, width, height, answered_by)
                    values (%s, %s, %s, %s, %s, %s, 'test')""",
                 (action_id, got, finding, JPEG if got else None, 64 if got else None, 48 if got else None))
    conn.commit()


def _case_note(conn, site):
    return one(conn, "select state, signals, what_changed from cases where site_id=%s and closed_at is null", (site,))


def test_a_photo_marked_received_counts_as_evidence_on_the_next_run(conn, settings, monkeypatch):
    aid = _photo_request(conn, settings, monkeypatch)
    assert ("ISSUE_NOTICE", "D8") not in _case_actions(conn, "A")
    _reply(conn, aid, "problem")
    pipeline.run(conn, settings)
    acts = _case_actions(conn, "A")
    assert acts[("REQUEST_SITE_PHOTO", "D1")] == "answered" and acts[("ISSUE_NOTICE", "D8")] == "proposed"
    assert ("ADD_TO_INSPECTION", "D7") not in acts
    state, signals, changed = _case_note(conn, "A")
    assert "site photo" in signals and state == "APPROVAL_ROUTING" and "shows a dust problem" in changed


def test_a_photo_marked_not_received_escalates_under_d7_and_nothing_is_assumed(conn, settings, monkeypatch):
    aid = _photo_request(conn, settings, monkeypatch)
    with pytest.raises(psycopg.errors.CheckViolation):  # a reply marked received always carries the photo itself
        conn.execute("""insert into evidence_replies (action_id, received, finding, answered_by)
                        values (%s, true, 'problem', 'test')""", (aid,))
    conn.rollback()
    _reply(conn, aid, None)  # its deadline is still ahead
    pipeline.run(conn, settings)
    acts = _case_actions(conn, "A")
    assert acts[("REQUEST_SITE_PHOTO", "D1")] == "expired" and acts[("ADD_TO_INSPECTION", "D7")] == "proposed"
    state, signals, changed = _case_note(conn, "A")
    assert "site photo" not in signals and "marked REQUEST_SITE_PHOTO not received and none was assumed" in changed


def test_a_photo_request_nobody_answers_still_expires_under_d7(conn, settings, monkeypatch):
    aid = _photo_request(conn, settings, monkeypatch)
    conn.execute("update case_actions set deadline = now() - interval '1 hour' where id=%s", (aid,))
    conn.commit()
    pipeline.run(conn, settings)
    acts = _case_actions(conn, "A")
    assert acts[("REQUEST_SITE_PHOTO", "D1")] == "expired" and acts[("ADD_TO_INSPECTION", "D7")] == "proposed"
    assert "No reply to REQUEST_SITE_PHOTO by its deadline" in _case_note(conn, "A")[2]


def test_every_case_keeps_its_states_in_time_order_and_exports_in_the_prd_shape(conn, settings):
    from dusttrace import casefile
    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    pipeline.run(conn, settings)
    cid = one(conn, "select id from cases where site_id='C' and closed_at is null")[0]  # D5: an inspection to approve
    conn.execute("""update case_actions set status='approved', decided_by='test', decided_at=now()
                     where case_id=%s and status='proposed'""", (cid,))
    conn.commit()
    pipeline.run(conn, settings)  # nothing waits on the officer any more
    states = conn.execute("select state, at from case_states where case_id=%s order by at, id", (cid,)).fetchall()
    assert [s for s, _ in states] == ["CASE_OPENED", "APPROVAL_ROUTING", "VERIFYING"]
    assert [t for _, t in states] == sorted(t for _, t in states)

    doc = casefile.export(conn, cid)
    assert casefile.problems(doc) == []
    assert doc["case_id"] == f"DT-KE-{cid:04d}" and doc["site"].startswith("Site C, ")
    trig = {t["type"]: t["detail"] for t in doc["triggers"]}
    assert doc["trigger"]["type"] == doc["triggers"][0]["type"] and "/100" in trig["sensor_audit"]
    assert doc["trigger"]["as_of"].endswith("+05:30")
    assert [h["state"] for h in doc["state_history"]] == ["CASE_OPENED", "APPROVAL_ROUTING", "VERIFYING"]
    final = {(a["action"], a["rule"]): a for a in doc["next_best_actions"]["final"]}
    assert final[("ADD_TO_INSPECTION", "D5")]["route"] == "L1" and final[("ADD_TO_INSPECTION", "D5")]["status"] == "approved"
    assert doc["state"] == "VERIFYING" and doc["stop_reason"].startswith("Automatic actions are out")
    assert doc["verification"] is None
    assert casefile.export(conn, cid + 1000) is None


def test_a_received_photo_is_in_the_case_file_with_its_finding(conn, settings, monkeypatch):
    from dusttrace import casefile
    aid = _photo_request(conn, settings, monkeypatch)
    _reply(conn, aid, "in_order")
    cid = one(conn, "select case_id from case_actions where id=%s", (aid,))[0]
    req = next(a for a in casefile.export(conn, cid)["next_best_actions"]["final"] if a["action"] == "REQUEST_SITE_PHOTO")
    assert req["status"] == "answered" and req["deadline"].endswith("+05:30")
    assert req["reply"]["received"] is True and req["reply"]["finding"] == "in_order"
    assert req["reply"]["photo"] == f"/api/site-photos/{aid}"


def test_a_fix_check_is_in_the_case_file_and_counted_under_the_case_s_top_cause(conn, settings):
    from dusttrace import casefile
    now = pipeline.now_hour()
    cid, aid = _case_with_mist(conn, now - pd.Timedelta(hours=8))
    conn.execute("""update cases set hypotheses='[["truck_trackout", 0.41], ["dry_excavation", 0.3]]' where id=%s""", (cid,))
    _downwind_station(conn, now, during=55.0)
    pipeline.verify_actions(conn, "K-East", now)
    assert one(conn, "select cause, verdict from verifications where action_id=%s", (aid,)) == ("truck_trackout", "drop")
    doc = casefile.export(conn, cid)
    v = doc["verification"]
    assert (v["action"], v["monitor"], v["verdict"]) == ("SCHEDULE_MIST", "East of A", "drop") and v["change_pct"] < -25
    assert v["window"].endswith("IST") and v["comparable_days"] >= 3
    mist = next(a for a in doc["next_best_actions"]["final"] if a["action"] == "SCHEDULE_MIST")
    assert mist["check"]["verdict"] == "drop"
    assert doc["state_history"][-1]["state"] == "DONE" and doc["stop_reason"].startswith("Verified")
    assert doc["cause_hypotheses"][0] == {"cause": "truck_trackout", "p": 0.41}


def test_cases_from_before_the_state_history_get_it_from_their_own_record(conn):
    from dusttrace import casefile
    run_id = db.create_run(conn, "K-East", pd.Timestamp("2026-11-23 13:00", tz="UTC").to_pydatetime(), "live", "test", {})
    cid = one(conn, """insert into cases (site_id, state, triggers, opened_at, updated_at, stop_reason, last_run_id)
                       values ('A', 'AWAITING_EVIDENCE', '{forecast_spike}', now() - interval '5 hours',
                               now() - interval '2 hours', 'Waiting for the requested evidence.', %s) returning id""",
              (run_id,))[0]
    conn.commit()
    db.migrate(conn, force=True)  # the migration runs over cases stored before it
    rows = conn.execute("select state, at from case_states where case_id=%s order by at, id", (cid,)).fetchall()
    assert [r[0] for r in rows] == ["CASE_OPENED", "AWAITING_EVIDENCE"] and rows[0][1] < rows[1][1]
    db.migrate(conn, force=True)  # and adds the history only once
    assert one(conn, "select count(*) from case_states where case_id=%s", (cid,))[0] == 2
    # Decided before trigger details were kept: as of its last run's clock, not the time the row was written.
    assert casefile.export(conn, cid)["trigger"]["as_of"] == "2026-11-23T18:30:00+05:30"


def _photo_report(conn, site, status, label="uncovered_debris", conf=0.9, at=None, reviewed=None, marked=None):
    rid = one(conn, """insert into citizen_reports (site_id, ward_id, kind, status, at, reviewed_at)
                       values (%s, 'K-East', 'uncovered_debris', %s, %s, %s) returning id""", (site, status, at, reviewed))[0]
    conn.execute("""insert into report_photos (report_id, jpeg, width, height, label, label_confidence, label_model, labelled_at)
                    values (%s, %s, 640, 480, %s, %s, 'test model', %s)""", (rid, b"\xff\xd8\xff\xd9", label, conf, reviewed))
    if marked is not None:
        conn.execute("""insert into photo_label_marks (report_id, label, label_model, label_confidence, correct, marked_at)
                        values (%s, %s, 'test model', %s, %s, %s)""", (rid, label, conf, marked[0], marked[1]))
    conn.commit()


def test_only_a_verified_report_s_photo_label_informs_the_cause_and_never_enforcement(conn, settings):
    now = pipeline.now_hour()
    sent, checked = (now - pd.Timedelta(hours=5)).to_pydatetime(), (now - pd.Timedelta(hours=1)).to_pydatetime()
    _photo_report(conn, "C", "verified", at=sent, reviewed=checked)
    _photo_report(conn, "E", "rejected", at=sent, reviewed=checked)
    _photo_report(conn, "A", "new", at=sent)
    _photo_report(conn, "F", "verified", at=sent, reviewed=checked, marked=(False, checked))   # an officer said it's wrong
    _photo_report(conn, "B", "verified", at=(now - pd.Timedelta(days=8)).to_pydatetime(), reviewed=checked)  # too old
    _photo_report(conn, "D", "verified", label=None, conf=None, at=sent, reviewed=checked)  # the model could not read it
    sig = db.site_signals(conn, "K-East", now)
    assert sig["C"]["photo_labels"] == [("uncovered_debris", pytest.approx(0.9))]
    assert all(sig[s]["photo_labels"] == [] for s in "ABDEF")
    assert sig["E"]["reports"] == 0 and sig["A"]["reports"] == sig["F"]["reports"] == 1

    sites = {s["site_id"]: s for s in pipeline.replay_rules(conn, settings, now)["sites"]}
    acts = lambda s: {a["action"]: a for a in sites[s]["actions"]}
    assert "photo model" in acts("C")["ORDER_COVER_DEBRIS"]["reason"]
    assert sites["C"]["signals"] == ["citizen reports"]  # the label is no second signal
    assert not set(acts("C")) & agent.ENFORCEMENT_FROM_CAUSE
    for s in "AEF":  # C and E are both "structure" sites; only the verified report's label counted
        assert "ORDER_COVER_DEBRIS" not in acts(s), s
    # Replayed before the officer verified it, the label did not count yet.
    earlier = {s["site_id"]: s for s in pipeline.replay_rules(conn, settings, now - pd.Timedelta(hours=3))["sites"]}
    assert not any(a["action"] == "ORDER_COVER_DEBRIS" for a in earlier["C"]["actions"])


def test_alerts_go_to_phones_once_and_a_failed_send_is_retried_next_run(conn):
    # Issue #92: free channels (ntfy, Telegram). Each alert goes once a day per channel; a failure is kept and retried.
    import httpx

    from dusttrace import alerts, notify

    calls = []
    status = {"code": 500}

    def handle(req):
        calls.append(req)
        return httpx.Response(status["code"], json={})
    client = httpx.Client(transport=httpx.MockTransport(handle))
    env = {"DUSTTRACE_NTFY_TOPIC": "dt-test"}
    rows = [alerts.Alert("critical", "A", None, "A · Metro: spike", "Call the site manager.")]
    today = pd.Timestamp("2026-12-08").date()

    out = notify.deliver(conn, "K-East", rows, client=client, env=env, today=today)
    assert out == {"sent": 0, "failed": 1}
    assert one(conn, "select ok, channel, detail from alert_deliveries")[:2] == (False, "ntfy:dt-test")
    status["code"] = 200
    assert notify.deliver(conn, "K-East", rows, client=client, env=env, today=today) == {"sent": 1, "failed": 0}
    assert notify.deliver(conn, "K-East", rows, client=client, env=env, today=today) == {"sent": 0, "failed": 0}
    assert one(conn, "select count(*), bool_and(ok) from alert_deliveries") == (1, True)
    demo = one(conn, "select demo from sites where id='A'")[0]
    assert json.loads(calls[-1].content)["title"].startswith("Demo site · ") == demo
    assert notify.deliver(conn, "K-East", rows, client=client, env={}, today=today) == {"sent": 0, "failed": 0}
    assert db.alert_channels(conn, "K-East") == ["ntfy:dt-test"]


def test_open_cases_get_an_explanation_once_until_their_decision_changes(conn, settings):
    # Issue #93: Claude explains each open case; it isn't asked again until the case's decision changes.
    import json as _json
    from types import SimpleNamespace

    from dusttrace import explain

    pipeline.ingest(conn, settings, mode="synthetic", days=60)
    pipeline.run(conn, settings)
    open_cases = one(conn, "select count(*) from cases c join sites s on s.id=c.site_id where c.closed_at is null and s.ward_id='K-East'")[0]
    assert open_cases > 0
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", content=[SimpleNamespace(type="text", text=_json.dumps(
            {"headline": "h", "what_happened": "w", "likely_cause": "l", "done_so_far": "d", "needs_you": "n"}))])
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))

    got = explain.explain_cases(conn, "K-East", client, limit=2)
    assert got == {"written": min(2, open_cases), "failed": 0}
    row = one(conn, "select text->>'headline', model from case_explanations limit 1")
    assert row == ("h", "claude-opus-5-5")
    explain.explain_cases(conn, "K-East", client, limit=50)
    n = len(calls)
    assert n == open_cases
    assert explain.explain_cases(conn, "K-East", client, limit=50) == {"written": 0, "failed": 0}  # nothing changed
    assert len(calls) == n
    assert explain.explain_cases(conn, "K-East", None) == {"written": 0, "failed": 0}  # no key: nothing asked
