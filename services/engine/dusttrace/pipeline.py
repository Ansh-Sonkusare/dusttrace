"""Ingest and run steps, wired together. Each step falls back to synthetic data if a live source fails."""

from __future__ import annotations

import json
import logging
import os
from datetime import timedelta

import httpx
import pandas as pd

from psycopg.types.json import Jsonb

from . import agent, alerts, explain, notify, attribution, audit, backtest as bt, db, dust_score, fill, forecast, windows
from . import effect, exposure, geo, housing, signature, verify as verify_mod
from .config import Settings, load_seed
from .sources import cams, ohsome, openaq, openmeteo, overpass, synthetic

log = logging.getLogger("dusttrace")

# Real readings older than this can't anchor a forecast for the next 48 h; synthetic samples stand in.
FRESH_HOURS = 6


def now_hour() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC").floor("h")


def ingest(conn, settings: Settings, mode: str = "auto", days: int = 120) -> dict:
    """Load weather (history + forecast past 72 h) and station readings. Returns what was loaded and how."""
    seed = load_seed(settings.ward_id)
    ward = seed["ward"]
    now = now_hour()
    report = {"weather": None, "readings": None}

    # Weather
    wx, wx_live, gap = None, False, None
    if mode in ("auto", "live"):
        try:
            past = min(days, 92)
            wx = openmeteo.fetch_forecast(ward["center_lat"], ward["center_lon"], past_days=past, forecast_days=4)
            wx_live = not wx.empty
        except Exception as e:  # network blocked, API down, etc.
            if mode == "live":
                raise
            log.warning("Open-Meteo unavailable (%s); using synthetic weather", e)
        if wx_live and days > 92:
            start = (now - timedelta(days=days)).date()
            end = (now - timedelta(days=90)).date()
            try:
                hist = openmeteo.fetch_archive(ward["center_lat"], ward["center_lon"], start, end)
                wx = pd.concat([hist, wx]).drop_duplicates("ts", keep="last").sort_values("ts")
            except Exception as e:  # keep the live recent weather; only the older history is synthetic
                if mode == "live":
                    raise
                log.warning("Open-Meteo archive unavailable (%s); weather before %s is synthetic", e, wx["ts"].min())
                gap = synthetic.weather(now - timedelta(days=days), wx["ts"].min() - timedelta(hours=1))
    if not wx_live:
        wx = synthetic.weather(now - timedelta(days=days), now + timedelta(hours=72))
    n = db.write_weather(conn, ward["id"], wx, now, synthetic=not wx_live)
    if gap is not None:
        n += db.write_weather(conn, ward["id"], gap, now, synthetic=True)
        wx = pd.concat([gap, wx]).sort_values("ts")
    report["weather"] = {"rows": n, "live": wx_live, "history_live": wx_live and gap is None}

    # Readings
    rd_live = False
    total = 0
    latest = None  # newest real PM10 hour
    if mode in ("auto", "live") and settings.openaq_api_key:
        try:
            stations = openaq.find_stations(settings.openaq_api_key, _expand(ward["bbox"], 0.04),
                                            active_since=(now - timedelta(days=30)).to_pydatetime())
            log.info("OpenAQ: %d PM stations near the ward reported in the last 30 days", len(stations))
            for st in stations:
                try:  # one bad station shouldn't cost us the others
                    frames = {}
                    for param, sensor_id in st["sensors"].items():
                        df = openaq.fetch_sensor_hours(settings.openaq_api_key, sensor_id,
                                                       (now - timedelta(days=days)).to_pydatetime(), now.to_pydatetime())
                        frames[param] = df.set_index("ts")["value"]
                except Exception as e:
                    log.warning("OpenAQ station %s skipped (%s)", st["id"], e)
                    continue
                merged = pd.DataFrame({"pm10": frames.get("pm10"), "pm25": frames.get("pm25")})
                merged = merged.reset_index().rename(columns={"index": "ts"})
                if merged.empty:
                    continue
                merged["station_id"] = st["id"]
                db.upsert_station(conn, {**st, "source": "openaq"}, ward["id"])
                total += db.write_readings(conn, merged, synthetic=False)
                last = merged.loc[merged["pm10"].notna(), "ts"].max()
                if pd.notna(last) and (latest is None or last > latest):
                    latest = last
            rd_live = latest is not None and now - latest <= timedelta(hours=FRESH_HOURS)
            if total and not rd_live:
                log.warning("OpenAQ PM10 is stale (newest %s); synthetic readings anchor this run", latest)
        except Exception as e:
            if mode == "live":
                raise
            log.warning("OpenAQ unavailable (%s); using synthetic readings", e)
    elif mode == "live":
        raise RuntimeError("OPENAQ_API_KEY is required for live readings")
    if mode in ("auto", "live"):
        try:
            report["cams"] = ingest_cams(conn, ward["id"], now, max(days, 70))
        except Exception as e:  # CAMS is only a fallback; never fail the run for it
            log.warning("CAMS unavailable (%s)", e)
            report["cams"] = {"rows": 0, "error": str(e)[:200]}

    n_synthetic = 0
    if not rd_live and mode != "live":
        hist_wx = wx[wx["ts"] <= now]
        ids = [s["id"] for s in seed["stations"]]
        n_synthetic = db.write_readings(conn, synthetic.readings(hist_wx, ids), synthetic=True)
    report["readings"] = {"rows": total, "synthetic_rows": n_synthetic, "live": rd_live,
                          "newest_live": latest.isoformat() if latest is not None else None}
    return report


def ingest_cams(conn, ward_id: str, now: pd.Timestamp, days: int) -> dict:
    """CAMS PM at every real station's position, `days` back to 3 days ahead (issue #28)."""
    st = db.read_frame(conn, "select id, lat, lon from stations where ward_id=%s and source='openaq'", (ward_id,))
    if st.empty:
        return {"rows": 0, "stations": 0}
    stations = [{"id": r.id, "lat": float(r.lat), "lon": float(r.lon)} for r in st.itertuples()]
    df = cams.fetch(stations, (now - timedelta(days=days)).date().isoformat(), (now + timedelta(days=3)).date().isoformat())
    n = db.write_cams(conn, df)
    conn.commit()
    return {"rows": n, "stations": len(stations)}


def receptor_bbox(ward_bbox: list[float], margin_deg: float = 0.01) -> list[float]:
    """Ward bbox plus about 1 km, so plumes that cross the ward boundary still find receptors."""
    return _expand(ward_bbox, margin_deg)


def fetch_osm_receptors(bbox: list[float]) -> tuple[list[dict], str]:
    """Schools and hospitals from Overpass (any mirror). If every mirror fails or answers with none, nothing
    is written and the stored ones stay. ohsome, the old fallback, shut down its v1 API on 30 Nov 2026 (#86)."""
    return _from_overpass(overpass.fetch, bbox, "schools and hospitals"), "overpass"


def _from_overpass(fetch, bbox: list[float], what: str) -> list[dict]:
    try:
        got = fetch(bbox)
    except overpass.Unavailable as e:
        raise RuntimeError(f"{e}; the stored {what} stay") from e
    if not got:  # seen on Oct 12: a mirror answered 200 with nothing for a ward with ~22 sites
        raise RuntimeError(f"Overpass returned no {what}; the stored {what} stay")
    return got


def load_receptors_osm(conn, settings: Settings) -> int:
    seed = load_seed(settings.ward_id)
    recs, source = fetch_osm_receptors(receptor_bbox(seed["ward"]["bbox"]))
    log.info("%d schools and hospitals from %s", len(recs), source)
    db.upsert_receptors(conn, recs, seed["ward"]["id"])
    conn.commit()
    return len(recs)


def load_housing_osm(conn, settings: Settings) -> dict:
    """Real housing exposure (issue #31): Census 2011 people spread over OSM residential land,
    one receptor per ~250 m cell with homes in it."""
    seed = load_seed(settings.ward_id)
    ward_id, ward_bbox = seed["ward"]["id"], seed["ward"]["bbox"]
    cells = housing.grid(receptor_bbox(ward_bbox))
    try:
        areas = ohsome.area_by_cell(cells)
    except httpx.HTTPError as e:
        raise RuntimeError(
            f"ohsome refused the residential-land query ({overpass._reason(e)}). Its v1 API shut down on 30 Nov 2026 "
            "and v2 needs an API key, so housing has no source until it is ported (issue #86); the stored housing "
            "receptors stay.") from e
    ward_cells = housing.in_ward(cells, seed["ward"])  # the census counts people inside the ward boundary
    ward_area = sum(areas.get(c["id"], 0.0) for c in ward_cells)
    census = housing.CENSUS_2011[ward_id]
    density = housing.people_per_m2(census, ward_area)
    recs = housing.receptors(cells, areas, density, ward_id=ward_id)
    db.replace_osm_housing(conn, recs, ward_id)
    conn.commit()
    in_ward = {f"res-{ward_id.lower()}-{c['id']}" for c in ward_cells}
    return {"receptors": len(recs), "residential_km2": round(ward_area / 1e6, 2),
            "people_per_km2_of_homes": round(density * 1e6), "census_2011": census,
            "population_in_ward": sum(r["population"] for r in recs if r["id"] in in_ward),
            "population_total": sum(r["population"] for r in recs)}


def fetch_osm_sites(bbox: list[float]) -> tuple[list[dict], str]:
    """Construction sites from Overpass (any mirror); if none answer, the stored ones stay (#86)."""
    return _from_overpass(overpass.fetch_sites, bbox, "construction sites"), "overpass"


def load_sites_osm(conn, settings: Settings) -> int:
    """Construction sites mapped in OpenStreetMap inside the ward (issue #30). Real, not demo."""
    seed = load_seed(settings.ward_id)
    sites, source = fetch_osm_sites(seed["ward"]["bbox"])
    sites = [s for s in sites if geo.in_ward(s["lat"], s["lon"], seed["ward"])]  # the box overlaps neighbours
    db.upsert_sites(conn, sites, seed["ward"]["id"])
    db.retire_osm_sites(conn, seed["ward"]["id"], [s["id"] for s in sites])
    conn.commit()
    log.info("%d construction sites from %s", len(sites), source)
    return len(sites)


def run(conn, settings: Settings) -> dict:
    """Train, forecast 72 h (hourly, and P(24 h mean > 100) for days 1-3), model plumes and issue 48 h of
    Safe-Work Windows. Writes one `runs` row."""
    ward_id = settings.ward_id
    wx = db.read_frame(conn, "select ts, wind_speed, wind_dir, blh, temp, rh, precip, synthetic from weather_hourly where ward_id=%s order by ts", (ward_id,))
    rd = db.read_frame(conn, """select r.station_id, r.ts, r.pm10, r.pm25, r.synthetic from readings r
                                join stations s on s.id = r.station_id where s.ward_id=%s order by r.ts""", (ward_id,))
    if wx.empty or rd.empty:
        raise RuntimeError("No weather or readings yet. Run `dusttrace ingest` first.")
    for c in ["wind_speed", "wind_dir", "blh", "temp", "rh", "precip"]:
        wx[c] = wx[c].astype(float)
    rd["pm10"] = rd["pm10"].astype(float)
    rd["pm25"] = rd["pm25"].astype(float)
    wx["ts"] = pd.to_datetime(wx["ts"], utc=True)
    rd["ts"] = pd.to_datetime(rd["ts"], utc=True)

    real_ts = rd.loc[~rd["synthetic"].astype(bool) & rd["pm10"].notna(), "ts"]
    newest_real = real_ts.max().isoformat() if len(real_ts) else None  # shown when the live feed lags
    rd["filled"] = False
    filled, fill_info = fill_from_cams(conn, ward_id, rd, now_hour())
    if not filled.empty:
        rd = pd.concat([rd, filled], ignore_index=True)
    t0, active = anchor(rd, now_hour())
    sigs = station_signatures(conn, ward_id, rd, t0)  # from measured hours only, before the station filter
    rd = rd[rd["station_id"].isin(active)]

    # Train on measured hours only; filled hours only let the forecast start from now.
    train_rd = rd[~rd["filled"].astype(bool)]
    inputs, inputs_on = forecast_inputs(conn, ward_id, list(active))
    model = forecast.train(train_rd[["station_id", "ts", "pm10"]], wx, settings.forecast_hours, settings.exceed_threshold,
                           **inputs)
    fc = forecast.predict(model, rd[["station_id", "ts", "pm10"]], wx, t0, settings.forecast_hours, cams=inputs["cams"])
    daily = forecast.predict_daily(model, rd[["station_id", "ts", "pm10"]], wx, t0, cams=inputs["cams"])

    data_mode = _mode(wx["synthetic"].any(), wx["synthetic"].all(), rd["synthetic"].any(), rd["synthetic"].all())
    if data_mode == "live" and rd["filled"].astype(bool).any():
        data_mode = "filled"  # real stations, recent hours from corrected CAMS
    audits, bench, hot = audit_sensors(conn, ward_id, rd, wx, t0)
    # The stations the forecast covers: the model learns from every active one, but forecasts only those it can start from.
    stations = sorted(set(fc["station_id"]) - {"ward"})
    left_out = stations_left_out(rd, [s for s in active if s not in stations], t0)
    behind = rd[rd["station_id"].isin(stations)]
    used = behind[behind["filled"].astype(bool)]
    fill_info["stations"] = int(used["station_id"].nunique())
    fill_info["hours"] = int(used.groupby("station_id").size().max()) if len(used) else 0
    metrics = {**model.metrics, "stations": stations, "stations_left_out": left_out, "audit": bench,
               "newest_real_reading": newest_real, "filled": fill_info, "inputs": verify_mod.input_shares(behind, t0),
               "forecast_hours": settings.forecast_hours, "forecast_inputs": inputs_on,
               # Hours after t0 with a weather forecast. The PM10 forecast stops where it does.
               "weather_hours": int(wx["ts"].between(t0 + pd.Timedelta(hours=1), t0 + pd.Timedelta(hours=settings.forecast_hours)).sum()),
               "signatures": {k: {x: v[x] for x in ("signature", "pm10", "ratio", "base_ratio", "ts")} for k, v in sigs.items()}}
    model_name = "lightgbm-direct-v1" + "".join(f"+{k}" for k, on in (("cams", inputs_on["cams"]), ("festival", inputs_on["festival"]),
                                                                       ("upwind-sites", inputs_on["upwind_sites"])) if on)
    run_id = db.create_run(conn, ward_id, t0.to_pydatetime(), data_mode, model_name, metrics)
    db.write_forecasts(conn, run_id, fc)
    db.write_forecast_daily(conn, run_id, daily)
    db.write_audits(conn, run_id, audits)

    ward_fc = fc[fc["station_id"] == "ward"].set_index("ts")["p_exceed"]
    future = wx[(wx["ts"] > t0) & (wx["ts"] <= t0 + pd.Timedelta(hours=settings.horizon_hours))]
    future = future.merge(windows.rain_effect(wx), on="ts", how="left")
    sites = db.read_sites(conn, ward_id)
    recs = db.read_receptors(conn, ward_id)
    for c in ["lat", "lon"]:
        recs[c] = recs[c].astype(float)
    boundary = load_seed(ward_id)["ward"].get("boundary")  # the polygon itself: it runs past the ward's rough box
    recs["in_ward"] = [geo.inside(r.lat, r.lon, boundary) for r in recs.itertuples()]
    hours = windows.evaluate(sites, recs, future, ward_fc, settings)
    plans = exposure.plan(hours)
    db.write_site_hours(conn, run_id, hours, plans)
    db.write_exposure_avoided(conn, run_id, plans)
    ranked, lines = rank_sites(conn, ward_id, sites, stations, future, ward_fc, audits)
    db.write_ranking(conn, run_id, ranked)
    db.write_trajectories(conn, run_id, lines)
    known = sites.set_index("id")["sensor_known"].to_dict()
    db.write_dust_scores(conn, run_id, score_sites(conn, ward_id, ranked, audits, known))
    windy = signature.dry_windy_hours(wx, t0, settings.horizon_hours)
    metrics_extra = {"dry_windy_hours": len(windy)}
    metrics_extra["verified"] = verify_actions(conn, ward_id, now_hour())
    states = respond(conn, ward_id, run_id, now_hour(), hours, recs, ward_fc, audits, hot, sites, sigs, windy)
    metrics_extra["evidence"] = {  # what D8 and D10 saw this run, hour by hour (issue #56)
        s.ctx.site_id: {"exceedances_7d": s.ctx.exceedances_7d, "ignored_windows": s.ctx.ignored_windows,
                        "non_construction": s.ctx.non_construction,
                        "days": {x["date"]: {"cause": x["cause"], "hours": [{**h, "ts": h["ts"].isoformat()} for h in x["hours"]]}
                                 for x in s.ctx.exceedance_days}}
        for s in states if s.ctx.exceedance_days or s.ctx.ignored_windows}
    conn.execute("update runs set metrics = metrics || %s where id=%s", (Jsonb(metrics_extra), run_id))
    ward_alerts = alerts.derive(states, db.school_node_hours(conn, ward_id, now_hour()))
    db.write_alerts(conn, run_id, ward_alerts)
    conn.commit()
    log.info("alerts to phones: %s", notify.deliver(conn, ward_id, ward_alerts))  # free channels, if set (issue #92)
    log.info("case explanations: %s", explain.explain_cases(conn, ward_id, explain.client_from_env()))  # issue #93

    counts = pd.Series([h.status for h in hours]).value_counts().to_dict()
    ward_days = daily[daily["station_id"] == "ward"]
    return {"run_id": run_id, "issued_at": t0.isoformat(), "data_mode": data_mode,
            "metrics": metrics, "window_counts": counts, "stations": stations,
            "sensor_trust": {a.site_id: a.score for a in audits},
            "ward_days": [{"day": int(r.day), "from": r.starts_at.isoformat(), "to": r.ends_at.isoformat(),
                           "p_24h_mean_above_100": round(float(r.p_exceed), 3)} for r in ward_days.itertuples()]}


def rank_sites(conn, ward_id: str, sites: pd.DataFrame, station_ids: list[str], future: pd.DataFrame,
               ward_p: pd.Series, audits) -> tuple[list, list]:
    """The ranked inspection list (F4) for the next 24 h of the forecast, ordered by the Dust Score
    incentives (F8) from each site's latest stored score, and the stations' back-trajectories it read, which
    the console map draws."""
    st = db.read_frame(conn, "select id, name, lat, lon from stations where id = any(%s)", (station_ids,))
    stations = [{"id": r.id, "name": r.name, "lat": float(r.lat), "lon": float(r.lon)} for r in st.itertuples()]
    site_list = [{"id": r.id, "name": r.name, "lat": r.lat, "lon": r.lon,
                  "sensor_known": bool(getattr(r, "sensor_known", True))} for r in sites.itertuples()]
    lines = attribution.back_trajectories(site_list, stations, future.head(24), ward_p)
    up = attribution.upwind_details(site_list, lines)
    trust = {a.site_id: a.score for a in audits}
    signals = db.site_signals(conn, ward_id)
    scores = db.latest_dust_scores(conn, ward_id)
    rows = [{"site_id": s["id"], "name": s["name"], "upwind": up[s["id"]]["exposure"],
             "upwind_station": up[s["id"]]["station"], "upwind_hours": up[s["id"]]["hours"],
             "upwind_station_hours": up[s["id"]]["station_hours"],
             "trust": trust.get(s["id"]), "has_sensor": s["id"] in trust, "sensor_known": s["sensor_known"],
             "reports": signals.get(s["id"], {}).get("reports", 0),
             "violations": signals.get(s["id"], {}).get("violations", 0),
             "dust_score": scores.get(s["id"])} for s in site_list]
    return attribution.rank(rows), lines


def score_sites(conn, ward_id: str, ranked, audits, sensor_known: dict | None = None) -> dict:
    """Dust Score (F8) per site. Windows followed comes from accepted site-manager plans (F7)."""
    trust = {a.site_id: a.score for a in audits}
    signals = db.site_signals(conn, ward_id)
    followed = db.windows_followed(conn, ward_id)
    out = {}
    for r in ranked:
        sig = signals.get(r.site_id, {})
        hours = int(r.upwind_hours or 0)
        out[r.site_id] = dust_score.compute(
            trust=trust.get(r.site_id), has_sensor=r.site_id in trust, spike_hours=hours,
            windows_followed=followed.get(r.site_id), verified_reports=sig.get("verified_reports", 0),
            violations=sig.get("violations_90d", 0),
            sensor_known=bool((sensor_known or {}).get(r.site_id, True)))
    return out


def audit_sensors(conn, ward_id: str, rd: pd.DataFrame, wx: pd.DataFrame, t0: pd.Timestamp):
    """Simulate each site's sensor on its nearest station, store the readings, and score them (F1).

    The ambient is the stations' measured hours, never CAMS-filled ones, so the audit covers the days up
    to the newest measured hour: while the feed lags, reruns score the same week and give the same
    numbers. Each run also scores a 50-sensor benchmark with known faults: precision and recall of the
    rule checks, of the Isolation Forest on residuals against neighbours, and of both, per fault too.
    """
    measured = rd[~rd["filled"].astype(bool) & (rd["ts"] <= t0)].dropna(subset=["pm10"])
    if measured.empty:
        log.warning("No measured station hours up to %s: site sensors not audited", t0)
        return [], {"n": 0, "not_enough_data": "no measured station hours"}, {}
    as_of = measured["ts"].max().floor("h")
    start = as_of - pd.Timedelta(days=audit.SIM_DAYS)
    measured = measured[measured["ts"] > start]
    pm10 = measured.pivot_table(index="ts", columns="station_id", values="pm10").reindex(
        pd.date_range(start + pd.Timedelta(hours=1), as_of, freq="h"))
    if not (pm10.notna().mean() >= 0.5).any():
        log.warning("No station measured PM10 in half the hours to %s: site sensors not audited", as_of)
        return [], {"n": 0, "not_enough_data": "no station measured PM10 in half the hours"}, {}
    st = db.read_frame(conn, "select id, name, lat, lon from stations where id = any(%s)", (list(pm10.columns),))
    ambient = audit.Ambient(tuple(audit.Station(r.id, r.name, float(r.lat), float(r.lon)) for r in st.itertuples()), pm10)
    nodes = db.node_pm10(conn, ward_id, start, as_of)
    w = conn.execute("select center_lat, center_lon from wards where id=%s", (ward_id,)).fetchone()
    centre = (float(w[0]), float(w[1]))

    specs = [audit.SensorSpec(r.sensor_id, r.site_id, float(r.lat), float(r.lon), float(r.area_m2), r.activity, r.fault,
                              calibrated_on=audit.simulated_calibration(r.sensor_id, as_of) if r.simulated
                              else (pd.Timestamp(r.calibrated_on, tz="UTC") if pd.notna(r.calibrated_on) else None),
                              imagery=r.imagery if pd.notna(r.imagery) else None)
             for r in db.read_sensor_specs(conn, ward_id, as_of, audit.IMAGERY_DAYS).itertuples()]
    db.write_calibration(conn, {s.sensor_id: s.calibrated_on for s in specs if s.calibrated_on is not None})
    sim = audit.simulate(specs, ambient, wx, as_of)
    db.write_site_readings(conn, sim)
    results = [audit.score(s, sim, ambient, wx, as_of) for s in specs]
    bench = audit.benchmark(ambient, wx, as_of, centre, nodes=nodes)
    used = measured[measured["station_id"].isin(list(bench["stations"]))]
    bench.update(as_of=as_of.isoformat(), nodes=[] if nodes is None else sorted(nodes.columns),
                 synthetic_ambient=bool(used["synthetic"].astype(bool).any()))
    hot = {}
    if t0 - as_of <= pd.Timedelta(hours=FRESH_HOURS):  # D4 is about now; an old week says nothing about it
        by_site = {s.sensor_id: s.site_id for s in specs}
        hot = {by_site[k]: v for k, v in audit.hot_hours(sim, specs, ambient, as_of).items()}
    return results, bench, hot


def respond(conn, ward_id: str, run_id: int, now: pd.Timestamp, hours, recs: pd.DataFrame,
            ward_p: pd.Series, audits, hot: dict, run_sites: pd.DataFrame | None = None,
            sigs: dict | None = None, dry_windy: list | None = None) -> dict:
    """Dust Response Agent (F12): build each site's context from this run, let the policy engine
    decide, and update the site's open case. Returns each site's state for the ward alerts (F11)."""
    names = recs.set_index("id")["name"].to_dict()
    kinds = recs.set_index("id")["kind"].to_dict()
    sites = db.read_frame(conn, """select s.id, s.name, s.activity, s.lat, s.lon, s.area_m2, n.id is not null as has_sensor,
                                          coalesce(n.has_relay, false) as has_relay
                                     from sites s left join site_sensors n on n.site_id = s.id
                                    where s.ward_id=%s and s.active order by s.id""", (ward_id,))
    if run_sites is not None:  # the sites this run covers (demo ones may be switched off)
        known = run_sites.set_index("id")["sensor_known"].to_dict()
        sites = sites[sites["id"].isin(known)]
    else:
        known = {}
    trust = {a.site_id: a.score for a in audits}
    evidence, _ = rule_evidence(conn, ward_id, sites, now, db.site_signals(conn, ward_id))
    accepted = db.plans_accepted_today(conn, ward_id)
    states = []
    for s in sites.itertuples():
        # Only hours when dusty work is allowed (06:00-22:00 IST) can need a site to act.
        mine = [h for h in hours if h.site_id == s.id and 6 <= plume_hour(h.ts) < 22]
        spikes = [h for h in mine if float(ward_p.get(h.ts, 0.0)) >= 0.6 and h.exposures]
        sig = signature.for_site(float(s.lat), float(s.lon), sigs or {})  # nearest real station's PM signature
        ctx = agent.SiteContext(
            site_id=s.id, name=s.name, activity=s.activity, has_sensor=bool(s.has_sensor),
            has_relay=bool(s.has_relay), trust=trust.get(s.id), now=now,
            sensor_known=bool(known.get(s.id, True)),
            pm_signature=sig["signature"] if sig else None,
            pm_station=sig["name"] if sig else None,
            dry_windy_hours=list(dry_windy or []),
            spike_hours=[h.ts for h in spikes],
            spike_p=max((float(ward_p.get(h.ts, 0.0)) for h in spikes), default=None),
            spike_receptors=_unique(names[r] for h in spikes for r, _ in h.exposures),
            sensitive_avoid=_unique_pairs((h.ts, names[r]) for h in mine if h.status == "avoid" and h.sensitive_hit
                                          for r, c in h.exposures if kinds.get(r) in ("school", "hospital")),
            sensor_hot_hours=hot.get(s.id, 0),
            pending_requests=db.pending_requests(conn, s.id),
            site_photo=db.site_photo(conn, s.id),
            **evidence[s.id],
        )
        decision = agent.decide(ctx)
        case_id = db.write_case(conn, run_id, s.id, decision, as_of=now)
        first = min((h for h in hours if h.site_id == s.id), key=lambda h: h.ts, default=None)
        states.append(alerts.SiteState(ctx, decision, case_id, s.id in accepted,
                                       avoid_now=first is not None and first.status == "avoid"))
    return states


WEEK = pd.Timedelta(days=7)


def rule_evidence(conn, ward_id: str, sites: pd.DataFrame, now: pd.Timestamp, signals: dict) -> tuple[dict, dict]:
    """Per site, the SiteContext fields the evidence rules read (D1, D6-D10), from data up to `now` only, and
    the measured station hours behind D8 (issue #56). `signals` is `db.site_signals` as of the same moment."""
    st = db.read_frame(conn, "select id, name, lat, lon from stations where ward_id=%s and source <> 'seed'", (ward_id,))
    stations = [{"id": r.id, "name": r.name, "lat": float(r.lat), "lon": float(r.lon)} for r in st.itertuples()]
    rd = db.read_frame(conn, """select r.station_id, r.ts, r.pm10, r.pm25, r.synthetic from readings r
                                 join stations s on s.id = r.station_id
                                where s.ward_id=%s and s.source <> 'seed' and not r.synthetic and r.pm10 is not null
                                  and r.ts > %s and r.ts <= %s""",
                       (ward_id, (now - WEEK - pd.Timedelta(days=signature.BASE_DAYS)).to_pydatetime(), now.to_pydatetime()))
    wx = db.read_frame(conn, """select ts, wind_speed, wind_dir, blh, synthetic, is_forecast from weather_hourly
                                 where ward_id=%s and ts > %s and ts <= %s""",
                       (ward_id, (now - WEEK).to_pydatetime(), now.to_pydatetime()))
    for f in (rd, wx):
        f["ts"] = pd.to_datetime(f["ts"], utc=True)
    rd[["pm10", "pm25"]] = rd[["pm10", "pm25"]].astype(float)
    wx[["wind_speed", "wind_dir", "blh"]] = wx[["wind_speed", "wind_dir", "blh"]].astype(float)
    site_list = [{"id": r.id, "lat": float(r.lat), "lon": float(r.lon), "area_m2": float(r.area_m2),
                  "activity": r.activity} for r in sites.itertuples()]
    att = attribution.measured_exceedances(site_list, stations, attribution.local_exceedances(rd), wx, now)
    base = signature.baselines(rd, now - WEEK)
    hot = db.hot_node_sites(conn, ward_id, now)
    hot_sensitive = db.hot_node_sites(conn, ward_id, now, kinds=["school", "hospital"])
    ignored = db.ignored_windows(conn, ward_id, now)
    out = {}
    for s in site_list:
        days = attribution.by_ist_day(att[s["id"]])
        causes = signature.day_causes(days, base)
        sig = signals.get(s["id"], {})
        out[s["id"]] = dict(
            exceedances_7d=len(days),
            exceedance_days=[{**max(h, key=lambda x: x["pm10"]), "date": d, "hours": h, "cause": causes[d]}
                             for d, h in days.items()],
            non_construction=signature.non_construction(causes), ignored_windows=ignored.get(s["id"], 0),
            referred=sig.get("referred", False), citizen_reports=sig.get("reports", 0),
            photo_labels=sig.get("photo_labels", []),
            confirmed_violation=sig.get("confirmed_violation", False), satellite_active=sig.get("satellite", False),
            receptor_node_hot=s["id"] in hot, sensitive_node_hot=s["id"] in hot_sensitive)
    return out, att


def replay_rules(conn, settings: Settings, as_of: pd.Timestamp) -> dict:
    """The evidence rules (D1, D6-D10) as of a past hour, on data up to `as_of` only and with no forecast:
    for weeks the live feed no longer covers (issue #56). Writes nothing."""
    ward_id = settings.ward_id
    sites = db.read_frame(conn, """select s.id, s.name, s.activity, s.lat, s.lon, s.area_m2, s.demo, s.source,
                                          s.sensor_status <> 'not_connected' as sensor_known,
                                          n.id is not null as has_sensor, coalesce(n.has_relay, false) as has_relay
                                     from sites s left join site_sensors n on n.site_id = s.id
                                    where s.ward_id=%s and s.active and (%s or not s.demo) order by s.id""",
                          (ward_id, db.demo_sites()))
    evidence, att = rule_evidence(conn, ward_id, sites, as_of, db.site_signals(conn, ward_id, as_of))
    out = []
    for s in sites.itertuples():
        ctx = agent.SiteContext(site_id=s.id, name=s.name, activity=s.activity, has_sensor=bool(s.has_sensor),
                                has_relay=bool(s.has_relay), trust=None, now=as_of, sensor_known=bool(s.sensor_known),
                                **evidence[s.id])
        d = agent.decide(ctx)
        out.append({"site_id": s.id, "name": s.name, "demo": bool(s.demo), "source": s.source,
                    "exceedance_days": ctx.exceedances_7d, "non_construction": ctx.non_construction,
                    "ignored_windows": ctx.ignored_windows, "hours": att[s.id],
                    "signals": d.signals if d else [], "triggers": d.triggers if d else [],
                    "actions": [{"action": a.action, "route": a.route, "rule": a.rule, "status": a.status, "reason": a.reason}
                                for a in d.final] if d else []})
    return {"ward": ward_id, "as_of": as_of.isoformat(), "sites": out}


FILL_MAX_STALE = pd.Timedelta(days=30)  # a station silent for longer is treated as closed, not filled


def verify(conn, settings: Settings) -> dict:
    """Data check (issue #29) for the latest run: freshness per source, the real/filled/synthetic
    split, and the CAMS fill's error on a hold-out month. Stores one `data_checks` row."""
    ward_id = settings.ward_id
    run = conn.execute("select id, issued_at, metrics from runs where ward_id=%s order by id desc limit 1",
                       (ward_id,)).fetchone()
    if not run:
        raise RuntimeError("No run yet. Run `dusttrace run` first.")
    run_id, issued, metrics = run[0], pd.Timestamp(run[1]), run[2] or {}
    now = now_hour()

    newest = dict(conn.execute("""select s.id, max(r.ts) from stations s
                                    left join readings r on r.station_id = s.id and not r.synthetic and r.pm10 is not null
                                   where s.ward_id=%s and s.source <> 'seed' group by s.id""", (ward_id,)).fetchall())
    stations = verify_mod.station_freshness(newest, now)

    cams = {}
    cm = db.read_frame(conn, """select c.station_id, c.ts, c.pm10 from cams_hourly c join stations s on s.id = c.station_id
                                 where s.ward_id=%s and c.pm10 is not null""", (ward_id,))
    if not cm.empty:
        ob = db.read_frame(conn, """select r.station_id, r.ts, r.pm10 from readings r join stations s on s.id = r.station_id
                                     where s.ward_id=%s and not r.synthetic and r.pm10 is not null
                                       and r.ts > now() - interval '120 days'""", (ward_id,))
        for f in (cm, ob):
            f["ts"] = pd.to_datetime(f["ts"], utc=True)
            f["pm10"] = f["pm10"].astype(float)
        for sid, o in ob.groupby("station_id"):
            h = verify_mod.cams_holdout(o.set_index("ts")["pm10"], cm[cm["station_id"] == sid].set_index("ts")["pm10"])
            if h:
                cams[sid] = h

    horizon = conn.execute("""select count(*), count(*) filter (where not synthetic) from weather_hourly
                               where ward_id=%s and ts > %s and ts <= %s""",
                           (ward_id, issued, issued + pd.Timedelta(hours=settings.horizon_hours))).fetchone()
    weather_live = round(horizon[1] / horizon[0], 4) if horizon[0] else 0.0
    receptors_osm = conn.execute("""select count(*) from receptors where ward_id=%s and source='osm'
                                      and kind in ('school', 'hospital')""", (ward_id,)).fetchone()[0]
    housing_osm = conn.execute("select count(*) from receptors where ward_id=%s and source='osm' and kind='housing'",
                               (ward_id,)).fetchone()[0]
    sites_real = conn.execute("select count(*) from sites where ward_id=%s and not demo", (ward_id,)).fetchone()[0]
    scene = conn.execute("select max(scene_after), max(found_at) from site_candidates where ward_id=%s", (ward_id,)).fetchone()
    shares = metrics.get("inputs") or {"hours": 0, "real": 0.0, "filled": 0.0, "synthetic": 0.0}
    probs = verify_mod.problems(stations, shares, weather_live, receptors_osm, sites_real, housing_osm)
    sources = {"weather_live": weather_live, "receptors_osm": int(receptors_osm), "housing_osm": int(housing_osm), "sites_real": int(sites_real),
               "satellite_scene": scene[0], "satellite_found_at": scene[1].isoformat() if scene[1] else None,
               "run_issued_at": issued.isoformat(), "data_mode": None}
    sources["data_mode"] = conn.execute("select data_mode from runs where id=%s", (run_id,)).fetchone()[0]
    ok = not probs
    conn.execute("""insert into data_checks (ward_id, run_id, ok, shares, stations, cams, sources, problems)
                    values (%s,%s,%s,%s,%s,%s,%s,%s)""",
                 (ward_id, run_id, ok, Jsonb(shares), Jsonb(stations), Jsonb(cams), Jsonb(sources), Jsonb(probs)))
    conn.commit()
    return {"run_id": run_id, "ok": ok, "shares": shares, "stations": stations, "cams": cams, "problems": probs,
            **sources}


VERIFY_ACTIONS = ("SCHEDULE_MIST", "PRE_WET_SITE", "TRIGGER_MIST_NOW", "PAUSE_DUSTY_TASK", "ORDER_COVER_DEBRIS",
                  "ORDER_WHEEL_WASH", "ISSUE_SAFE_WORK_WINDOW")


def verify_actions(conn, ward_id: str, now: pd.Timestamp) -> dict:
    """Verify (F12, issue #33): for each dust-cutting action whose window has passed, compare PM10 at the
    nearest monitor downwind of the site (a real station or a DustTrace Node) that has the data for it, with
    comparable earlier days. A verified drop closes the case."""
    todo = conn.execute("""select a.id, a.case_id, c.site_id, a.action, coalesce(a.at, a.created_at), s.lat, s.lon
                             from case_actions a join cases c on c.id = a.case_id join sites s on s.id = c.site_id
                            where s.ward_id=%s and c.closed_at is null and a.phase='final'
                              and a.status in ('done', 'sent', 'approved') and a.action = any(%s)
                              and coalesce(a.at, a.created_at) + make_interval(hours => %s) <= %s
                              and not exists (select 1 from verifications v where v.action_id = a.id and (
                                    v.verdict <> 'insufficient'                  -- settled
                                    or v.checked_at > %s - interval '6 hours'    -- retried at most every 6 h ...
                                    or v.window_end < %s - interval '3 days'))   -- ... for 3 days, while the feed backfills""",
                        (ward_id, list(VERIFY_ACTIONS), effect.WINDOW_H, now.to_pydatetime(), now.to_pydatetime(),
                         now.to_pydatetime())).fetchall()
    counts = {"checked": 0, "drop": 0, "no_drop": 0, "insufficient": 0}
    if not todo:
        return counts
    monitors = conn.execute("""select id, name, lat, lon, 'station' from stations where ward_id=%s and source <> 'seed'
                                union all
                                select id, name, lat, lon, 'node' from nodes where ward_id=%s and active""",
                            (ward_id, ward_id)).fetchall()
    for aid, cid, site_id, action, at, lat, lon in todo:
        start = pd.Timestamp(at).floor("h")
        end = start + pd.Timedelta(hours=effect.WINDOW_H)
        wd = db.read_frame(conn, """select ts, wind_dir from weather_hourly where ward_id=%s and ts > %s and ts <= %s
                                     order by ts""", (ward_id, (start - pd.Timedelta(days=effect.LOOKBACK_DAYS + 1)).to_pydatetime(),
                                                      end.to_pydatetime()))
        wd["ts"] = pd.to_datetime(wd["ts"], utc=True)
        wind = wd.set_index("ts")["wind_dir"].astype(float)
        w_now = effect.window_wind(wind, start, end)
        site = (float(lat), float(lon))
        near = sorted((effect.km(site, (float(s[2]), float(s[3]))), s) for s in monitors)
        downwind = [s for d, s in near if d <= effect.REACH_KM and len(w_now)
                    and effect.downwind(site, (float(s[2]), float(s[3])), effect._mean_dir(w_now))]
        pick, res = None, {"verdict": "insufficient", "during": None, "baseline": None, "change_pct": None, "days": 0,
                           "note": "no real station or node downwind within 4 km in the window"}
        for mon in downwind:  # nearest first; a monitor without the data for a verdict yields to the next
            series = ("select ts, pm10 from node_hourly where node_id=%s and ts > %s and ts < %s" if mon[4] == "node" else
                      "select ts, pm10 from readings where station_id=%s and not synthetic and ts > %s and ts < %s")
            pm = db.read_frame(conn, series, (mon[0], (start - pd.Timedelta(days=effect.LOOKBACK_DAYS + 1)).to_pydatetime(),
                                              end.to_pydatetime()))
            pm["ts"] = pd.to_datetime(pm["ts"], utc=True)
            r = effect.assess(pm.set_index("ts")["pm10"].astype(float), wind, (start, end))
            r["note"] = f"{mon[1]}: {r['note']}"
            if pick is None or r["verdict"] != "insufficient":
                pick, res = mon, r
            if r["verdict"] != "insufficient":
                break
        conn.execute("""insert into verifications (action_id, case_id, site_id, action, station_id, node_id, window_start,
                        window_end, during, baseline, change_pct, days, verdict, note, checked_at, cause)
                        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                                (select hypotheses->0->>0 from cases where id = %s))
                        on conflict (action_id) do update set station_id=excluded.station_id, node_id=excluded.node_id,
                        during=excluded.during,
                        baseline=excluded.baseline, change_pct=excluded.change_pct, days=excluded.days,
                        verdict=excluded.verdict, note=excluded.note, checked_at=excluded.checked_at, cause=excluded.cause""",
                     (aid, cid, site_id, action, pick[0] if pick and pick[4] == "station" else None,
                      pick[0] if pick and pick[4] == "node" else None, start.to_pydatetime(), end.to_pydatetime(),
                      res["during"], res["baseline"], res["change_pct"], res["days"], res["verdict"], res["note"],
                      now.to_pydatetime(), cid))
        if res["verdict"] == "drop":
            why = (f"Verified: PM10 at {pick[1]} was {abs(res['change_pct']):.0f}% below comparable days "
                   f"after {action.replace('_', ' ').lower()}.")
            if conn.execute("""update cases set state='DONE', closed_at=now(), updated_at=now(), stop_reason=%s
                               where id=%s and closed_at is null""", (why, cid)).rowcount:
                db.write_actions(conn, cid, "final", [agent.verified_close(why)])
                db.record_state(conn, cid, "DONE", why, None)
        counts["checked"] += 1
        counts[res["verdict"]] += 1
    conn.commit()
    return counts


def cams_helps(conn, ward_id: str) -> bool:
    """Issue #65: CAMS stays on only while the ward's latest real-data comparison (`backtest --compare-cams`)
    finds it does not make the back-test worse, by the same rule as the other inputs (`backtest.change`).
    Sep 7-Oct 7 it cut K-East's 1-24 h error from 10.30 to 9.67 µg/m³; Oct 7-Dec 6 it raised it from 17.42 to
    18.39. With no real-data comparison yet, it stays on."""
    ev = conn.execute("""select metrics from backtests where ward_id=%s and kind='cams_feature' and data_mode='live'
                          order by created_at desc limit 1""", (ward_id,)).fetchone()
    if not ev or not ev[0] or "with_cams" not in ev[0]:
        return True
    return bt.change(ev[0]["without"], {}, ev[0]["with_cams"], {})["on"]


def cams_features(conn, ward_id: str, station_ids: list[str]) -> pd.DataFrame | None:
    """CAMS PM10 at the run's stations for the forecast's CAMS features (issue #32), or None when off or
    missing: when the ward's latest real-data comparison says CAMS hurts (`cams_helps`), or with
    DUSTTRACE_CAMS_FEATURES=0."""
    if os.environ.get("DUSTTRACE_CAMS_FEATURES", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    if not cams_helps(conn, ward_id):
        return None
    cm = db.read_frame(conn, """select c.station_id, c.ts, c.pm10 from cams_hourly c
                                 where c.station_id = any(%s) and c.pm10 is not null""", (station_ids,))
    if len(cm) < 24 * 30:  # under a month of overlap the features only add noise
        return None
    cm["ts"] = pd.to_datetime(cm["ts"], utc=True)
    cm["pm10"] = cm["pm10"].astype(float)
    return cm


def upwind_tables(conn, station_ids: list[str]) -> dict | None:
    """Mapped construction upwind of each station (forecast.upwind_site_area), from the active real sites (OSM or
    satellite-confirmed, never the demo ones) of every pilot ward. The site list has no history: it says where
    construction is mapped now, not when each site was active, so on past hours this input only tells the model
    which wind directions carry today's mapped sites towards a station. Sites outside both wards are not listed.
    None when no site is within reach of any station: the input would be zero everywhere and say nothing."""
    sites = db.read_frame(conn, "select lat, lon, area_m2 from sites where active and not demo")
    if sites.empty:
        return None
    st = db.read_frame(conn, "select id, lat, lon from stations where id = any(%s)", (station_ids,))
    tables = forecast.upwind_site_area(st, sites)
    return tables if any(t.any() for t in tables.values()) else None


def forecast_inputs(conn, ward_id: str, station_ids: list[str]) -> tuple[dict, dict]:
    """The forecast's optional inputs (keyword arguments for forecast.train) and a record of which are on.
    CAMS: when stored (issue #32). The festival calendar and upwind sites (issue #55): only when the ward's
    latest real-data comparison (`backtest --compare-inputs`) found the input does not make the back-test worse."""
    cm = cams_features(conn, ward_id, station_ids)
    ev = conn.execute("""select id, metrics->'change' from backtests where ward_id=%s and kind='inputs' and data_mode='live'
                          order by created_at desc limit 1""", (ward_id,)).fetchone()
    change = (ev[1] or {}) if ev else {}
    festival = bool(change.get("festival", {}).get("on"))
    up = upwind_tables(conn, station_ids) if change.get("upwind_sites", {}).get("on") else None
    return ({"cams": cm, "festival": festival, "upwind": up},
            {"cams": cm is not None, "festival": festival, "upwind_sites": up is not None, "evidence": ev[0] if ev else None})


def station_signatures(conn, ward_id: str, rd: pd.DataFrame, t0: pd.Timestamp) -> dict:
    """PM10/PM2.5 signature (F10) per real station, with its name and position for matching sites."""
    sigs = signature.station_signatures(rd, t0)
    if not sigs:
        return {}
    st = db.read_frame(conn, "select id, name, lat, lon from stations where ward_id=%s and id = any(%s)",
                       (ward_id, list(sigs)))
    for r in st.itertuples():
        sigs[r.id].update({"name": r.name, "lat": float(r.lat), "lon": float(r.lon)})
    return {k: v for k, v in sigs.items() if "lat" in v}


def fill_from_cams(conn, ward_id: str, rd: pd.DataFrame, now: pd.Timestamp) -> tuple[pd.DataFrame, dict]:
    """Corrected CAMS rows for real stations whose feed is stale (issue #28). Never written to readings."""
    info = {"stations": 0, "hours": 0, "corrections": {}}
    real = rd[~rd["synthetic"].astype(bool) & rd["pm10"].notna()]
    if real.empty:
        return pd.DataFrame(columns=rd.columns), info
    cm = db.read_frame(conn, """select c.station_id, c.ts, c.pm10 from cams_hourly c join stations s on s.id = c.station_id
                                 where s.ward_id=%s and c.pm10 is not null order by c.ts""", (ward_id,))
    if cm.empty:
        return pd.DataFrame(columns=rd.columns), info
    cm["ts"] = pd.to_datetime(cm["ts"], utc=True)
    cm["pm10"] = cm["pm10"].astype(float)
    rows = []
    for sid, obs in real.groupby("station_id"):
        last = obs["ts"].max()
        if now - last <= pd.Timedelta(hours=FRESH_HOURS) or now - last > FILL_MAX_STALE:
            continue
        model = cm[cm["station_id"] == sid].set_index("ts")["pm10"]
        o = obs.set_index("ts")["pm10"]
        k = fill.fit(o, model)
        if k.method == "none":
            continue
        g = fill.gap(o, model, k, now)
        if g.empty:
            continue
        info["corrections"][sid] = {"slope": k.slope, "intercept": k.intercept, "hours": k.hours, "mae": k.mae,
                                    "method": k.method, "last_real": last.isoformat(),
                                    "latest": {"ts": g.index[-1].isoformat(), "pm10": round(float(g.iloc[-1]), 1)}}
        rows.append(pd.DataFrame({"station_id": sid, "ts": g.index, "pm10": g.to_numpy(), "synthetic": False, "filled": True}))
    return (pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=rd.columns)), info


def _backtest_inputs(conn, settings: Settings):
    """Weather, and the station readings a back-test uses: real ones when there are any (60+ days each)."""
    wx = db.read_frame(conn, "select ts, wind_speed, wind_dir, blh, temp, rh, precip, synthetic from weather_hourly where ward_id=%s order by ts", (settings.ward_id,))
    rd = db.read_frame(conn, """select r.station_id, r.ts, r.pm10, r.synthetic from readings r
                                join stations s on s.id = r.station_id where s.ward_id=%s and r.pm10 is not null
                                order by r.ts""", (settings.ward_id,))
    for c in ["wind_speed", "wind_dir", "blh", "temp", "rh", "precip"]:
        wx[c] = wx[c].astype(float)
    wx["ts"] = pd.to_datetime(wx["ts"], utc=True)
    rd["ts"] = pd.to_datetime(rd["ts"], utc=True)
    rd["pm10"] = rd["pm10"].astype(float)
    real = rd[~rd["synthetic"].astype(bool)]
    is_real = not real.empty
    use = real if is_real else rd
    # Stations with enough history to learn from (at least 60 days of hours).
    counts = use.groupby("station_id")["pm10"].count()
    use = use[use["station_id"].isin(counts[counts >= 24 * 60].index)]
    return wx, use, is_real


def compare_cams(conn, settings: Settings, days: int = 30) -> dict:
    """Issue #32: back-test the same window with and without the CAMS features; store both."""
    wx, use, is_real = _backtest_inputs(conn, settings)
    cm = db.read_frame(conn, """select c.station_id, c.ts, c.pm10 from cams_hourly c join stations s on s.id = c.station_id
                                 where s.ward_id=%s and c.pm10 is not null""", (settings.ward_id,))
    cm["ts"] = pd.to_datetime(cm["ts"], utc=True)
    cm["pm10"] = cm["pm10"].astype(float)
    end = use["ts"].max().floor("D")
    start = end - pd.Timedelta(days=days)
    runs = {name: bt.run(use[["station_id", "ts", "pm10"]], wx, start, end, settings.horizon_hours, 24,
                         settings.exceed_threshold, cams=c) for name, c in (("without", None), ("with_cams", cm))}
    metrics = {k: r.metrics for k, r in runs.items()}
    change = bt.change(metrics["without"], {}, metrics["with_cams"], {})
    wx_used = wx[(wx["ts"] >= use["ts"].min()) & (wx["ts"] <= end)]
    mode = ("live" if not wx_used["synthetic"].any() else "mixed") if is_real else "synthetic"
    r0 = runs["without"]
    note = (f"CAMS archive {cm['ts'].min():%Y-%m-%d} to {cm['ts'].max():%Y-%m-%d}; earlier training rows have no CAMS value. "
            "The archive is CAMS's own forecast run, close to what a live forecast would see.") if len(cm) else "No CAMS data."
    row = conn.execute(
        """insert into backtests (ward_id, kind, data_mode, stations, train_end, test_end, origins, metrics, note)
           values (%s,'cams_feature',%s,%s,%s,%s,%s,%s,%s) returning id""",
        (settings.ward_id, mode, r0.stations, r0.train_end.to_pydatetime(), r0.test_end.to_pydatetime(), r0.origins,
         json.dumps({**metrics, "change": change}), note)).fetchone()
    conn.commit()
    return {"id": row[0], "data_mode": mode, "origins": r0.origins, "metrics": metrics, "change": change}


def compare_inputs(conn, settings: Settings, days: int = 60) -> dict:
    """Issue #55: back-test the same window with the inputs runs use, then adding the festival calendar, then
    adding upwind construction sites; store each variant and its change. Runs follow the latest real-data one."""
    wx, use, is_real = _backtest_inputs(conn, settings)
    stations = sorted(use["station_id"].unique())
    cm = cams_features(conn, settings.ward_id, stations)
    up = upwind_tables(conn, stations)
    end = use["ts"].max().floor("D")
    start = end - pd.Timedelta(days=days)
    variants = {"without": {}, "festival": {"festival": True}, **({"upwind_sites": {"upwind": up}} if up is not None else {})}
    runs = {name: bt.run(use[["station_id", "ts", "pm10"]], wx, start, end, settings.forecast_hours, 24,
                         settings.exceed_threshold, cams=cm, **kw) for name, kw in variants.items()}
    base = runs["without"]
    change = {k: bt.change(base.metrics, base.daily, r.metrics, r.daily) for k, r in runs.items() if k != "without"}
    wx_used = wx[(wx["ts"] >= use["ts"].min()) & (wx["ts"] <= end)]
    mode = ("live" if not wx_used["synthetic"].any() else "mixed") if is_real else "synthetic"
    note = (f"Same window and model, CAMS {'on' if cm is not None else 'off'} as in runs, adding one input at a time. "
            "An input stays on only if the hourly error does not rise and neither exceedance F1 falls. "
            + ("Upwind sites: today's mapped sites, applied to every past hour, since the site list has no dates. "
               if up is not None else "No real construction site is mapped within 3 km of a station, so upwind sites were not tried. ")
            + base.note)
    row = conn.execute(
        """insert into backtests (ward_id, kind, data_mode, stations, train_end, test_end, origins, metrics, daily, note)
           values (%s,'inputs',%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
        (settings.ward_id, mode, base.stations, base.train_end.to_pydatetime(), base.test_end.to_pydatetime(), base.origins,
         json.dumps({**{k: r.metrics for k, r in runs.items()}, "change": change}),
         json.dumps({k: r.daily for k, r in runs.items()}), note)).fetchone()
    conn.commit()
    return {"id": row[0], "data_mode": mode, "origins": base.origins, "change": change,
            "metrics": {k: r.metrics for k, r in runs.items()}, "daily": {k: r.daily for k, r in runs.items()}}


def backtest(conn, settings: Settings, days: int = 60) -> dict:
    """Back-test the forecast over the last `days` days of data (F3), with the inputs runs use. Uses only real
    station readings when there are any, so the report's numbers are real; otherwise synthetic, and labelled so."""
    wx, use, is_real = _backtest_inputs(conn, settings)
    end = use["ts"].max().floor("D")
    start = end - pd.Timedelta(days=days)
    inputs, used = forecast_inputs(conn, settings.ward_id, sorted(use["station_id"].unique()))
    res = bt.run(use[["station_id", "ts", "pm10"]], wx, start, end, settings.forecast_hours, 24, settings.exceed_threshold,
                 **inputs)
    wx_used = wx[(wx["ts"] >= use["ts"].min()) & (wx["ts"] <= end)]
    mode = ("live" if not wx_used["synthetic"].any() else "mixed") if is_real else "synthetic"
    on = [label for k, label in (("cams", "CAMS"), ("festival", "festival calendar"), ("upwind_sites", "upwind sites")) if used[k]]
    note = f"{res.note} Inputs as in runs: {', '.join(on) if on else 'station history and weather only'}."
    if used["cams"]:
        note += (" CAMS at the target hour comes from Open-Meteo's archive, which keeps CAMS forecasts made near that hour,"
                 " so it is later than the issue time too.")
    row = conn.execute(
        """insert into backtests (ward_id, data_mode, stations, train_end, test_end, origins, metrics, spike_day, daily, replays,
                                  note)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
        (settings.ward_id, mode, res.stations, res.train_end.to_pydatetime(), res.test_end.to_pydatetime(), res.origins,
         json.dumps(res.metrics), json.dumps(res.spike_day) if res.spike_day else None, json.dumps(res.daily),
         json.dumps(res.replays), note)).fetchone()
    conn.commit()
    return {"id": row[0], "data_mode": mode, "stations": res.stations, "origins": res.origins, "inputs": used,
            "metrics": res.metrics, "daily": res.daily, "spike_day": res.spike_day,
            "replayed": [{k: d[k] for k in ("day", "measured_mean", "issued_at", "forecast_mean", "p_exceed_max", "flagged")}
                         for d in res.replays["days"]],
            "without_forecast": res.replays["without_forecast"]}


def discover_sites(conn, settings: Settings, months_back: int = 12) -> dict:
    """Sentinel-2 change over the ward (F2): the clearest dry-season scene this year against the same
    months a year earlier. Stores the candidates (matched ones count as a signal for the agent) and how the
    candidates inside the ward score against the reference: OSM construction areas and officers' verdicts."""
    from . import discover

    seed = load_seed(settings.ward_id)
    ward = seed["ward"]
    rows = db.read_frame(conn, "select id, lat, lon, source, demo, active from sites where ward_id=%s", (settings.ward_id,))
    sites = [{"id": r.id, "lat": float(r.lat), "lon": float(r.lon)} for r in rows.itertuples()]
    real = [{"id": r.id, "lat": float(r.lat), "lon": float(r.lon), "source": r.source} for r in rows.itertuples()
            if r.active and not r.demo and geo.in_ward(float(r.lat), float(r.lon), ward)]
    osm = [s for s in real if s["source"] == "osm"]
    confirmed = [s for s in real if s["source"] in ("satellite", "citizen")]
    rejected = [{"lat": float(r.lat), "lon": float(r.lon)} for r in db.read_frame(
        conn, "select lat, lon from site_candidates where ward_id=%s and status='rejected'", (settings.ward_id,)).itertuples()]
    now = pd.Timestamp.now(tz="UTC")
    year = now.year if now.month >= 6 else now.year - 1  # the latest finished dry season (Jan-May)
    after = (f"{year}-01-01T00:00:00Z", f"{year}-05-31T00:00:00Z")
    before = (f"{year - months_back // 12}-01-01T00:00:00Z", f"{year - months_back // 12}-05-31T00:00:00Z") \
        if months_back >= 12 else after
    res = discover.discover(ward["bbox"], sites, after, before)
    inside = [c for c in res["candidates"] if geo.in_ward(c["lat"], c["lon"], ward)]
    score = discover.evaluate(inside, osm, confirmed, rejected)
    reference = (f"{len(osm)} construction areas mapped in OpenStreetMap inside the ward (the osm-sites pull: Overpass, "
                 f"), {len(confirmed)} sites officers confirmed from satellite "
                 f"candidates or residents' reports, and {len(rejected)} candidates officers rejected. A candidate within "
                 f"300 m of a mapped area or a confirmed site counts as found.")
    n = db.write_candidates(conn, settings.ward_id, res["before"], res["after"], res["candidates"])
    db.write_discovery_run(conn, settings.ward_id, res["before"], res["after"], reference, score)
    return {"before": res["before"], "after": res["after"], "candidates": n,
            "matched": sorted({c["site_id"] for c in res["candidates"] if c["site_id"]}), "score": score,
            "reference": reference}


def replay_outage(conn, settings: Settings, days: int = 30, outage_h: int = 96) -> dict:
    """Verify the CAMS fill on real history (issue #28) and store the result as a back-test."""
    rd = db.read_frame(conn, """select r.station_id, r.ts, r.pm10 from readings r join stations s on s.id = r.station_id
                                where s.ward_id=%s and not r.synthetic and r.pm10 is not null order by r.ts""", (settings.ward_id,))
    cm = db.read_frame(conn, """select c.station_id, c.ts, c.pm10 from cams_hourly c join stations s on s.id = c.station_id
                                where s.ward_id=%s and c.pm10 is not null""", (settings.ward_id,))
    wx = db.read_frame(conn, "select ts, wind_speed, wind_dir, blh, temp, rh, precip, synthetic from weather_hourly where ward_id=%s order by ts", (settings.ward_id,))
    if rd.empty or cm.empty:
        raise RuntimeError("Needs real readings and CAMS: run `dusttrace ingest` online first.")
    for c in ["wind_speed", "wind_dir", "blh", "temp", "rh", "precip"]:
        wx[c] = wx[c].astype(float)
    wx["ts"] = pd.to_datetime(wx["ts"], utc=True)
    for f in (rd, cm):
        f["ts"] = pd.to_datetime(f["ts"], utc=True)
        f["pm10"] = f["pm10"].astype(float)
    counts = rd.groupby("station_id")["pm10"].count()
    rd = rd[rd["station_id"].isin(counts[counts >= 24 * 60].index)]
    end = rd["ts"].max().floor("D")
    start = end - pd.Timedelta(days=days)
    res = bt.outage_replay(rd, cm, wx, start, end, outage_h, settings.horizon_hours, 24, settings.exceed_threshold)
    note = (f"Outage replay: the last {outage_h} h before each forecast hidden and filled from corrected CAMS. "
            "Weather at the target hour is observed weather.")
    mode = "live" if not wx[(wx["ts"] >= rd["ts"].min()) & (wx["ts"] <= end)]["synthetic"].any() else "mixed"
    row = conn.execute(
        """insert into backtests (ward_id, kind, data_mode, stations, train_end, test_end, origins, metrics, note)
           values (%s,'outage_replay',%s,%s,%s,%s,%s,%s,%s) returning id""",
        (settings.ward_id, mode, res["stations"], start.to_pydatetime(), end.to_pydatetime(), res["origins"],
         json.dumps(res["metrics"]), note)).fetchone()
    conn.commit()
    return {"id": row[0], "data_mode": mode, **{k: res[k] for k in ("origins", "outage_hours", "stations", "metrics")}}


def plume_hour(ts) -> float:
    return (ts.hour + ts.minute / 60 + 5.5) % 24


def _unique(names) -> list[str]:
    """Sorted names with case-insensitive duplicates removed (OSM often maps a place twice)."""
    seen = {}
    for n in names:
        seen.setdefault(n.casefold(), n)
    return sorted(seen.values())


def _unique_pairs(pairs) -> list:
    seen = {}
    for ts, n in pairs:
        seen.setdefault((ts, n.casefold()), (ts, n))
    return sorted(seen.values())


def anchor(rd: pd.DataFrame, now: pd.Timestamp) -> tuple[pd.Timestamp, pd.Index]:
    """Forecast origin t0 and the stations to use: stations with 6+ readings in the 24 h before t0.

    Real stations win while their newest reading is under FRESH_HOURS old. Otherwise the synthetic
    samples anchor the run, so a stalled feed can't push the 48 h forecast into the past.
    """
    ok = rd.dropna(subset=["pm10"])
    is_syn = ok["synthetic"].astype(bool)
    real, syn = ok[~is_syn], ok[is_syn]
    fresh = not real.empty and now - real["ts"].max() <= pd.Timedelta(hours=FRESH_HOURS)
    t0, active = ok["ts"].max().floor("h"), pd.Index([])
    for pool in ([real] if fresh else []) + [syn, ok]:
        if pool.empty:
            continue
        t0 = pool["ts"].max().floor("h")
        recent = pool[pool["ts"] > t0 - pd.Timedelta(hours=24)].groupby("station_id")["pm10"].count()
        active = recent[recent >= 6].index
        if len(active):
            break
    return t0, active


def stations_left_out(rd: pd.DataFrame, ids: list[str], t0: pd.Timestamp) -> list[dict]:
    """Active stations the run has no forecast for, each with its newest PM10 hour and why: a forecast starts from the
    station's reading at the issue hour, so without one there is none; with one, the weather forecast was missing."""
    ok = rd[rd["station_id"].isin(ids)].dropna(subset=["pm10"])
    newest = ok.groupby("station_id")["ts"].max()
    return [{"station_id": sid, "newest": newest[sid].isoformat() if sid in newest else None,
             "reason": "no_weather_forecast" if sid in newest and newest[sid] >= t0 else "no_reading_at_issue_hour"}
            for sid in sorted(ids)]


def _mode(wx_any, wx_all, rd_any, rd_all) -> str:
    if not wx_any and not rd_any:
        return "live"
    if wx_all and rd_all:
        return "synthetic"
    return "mixed"


def _expand(bbox, d):
    return [bbox[0] - d, bbox[1] - d, bbox[2] + d, bbox[3] + d]
