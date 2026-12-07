import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

import numpy as np
import pandas as pd
import pytest

from dusttrace import forecast, pipeline, plume, windows
from dusttrace.config import Settings
from dusttrace.sources import http, openaq, openmeteo, overpass, synthetic

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ---------- sources ----------

def test_openmeteo_parse():
    df = openmeteo.parse_hourly(load("openmeteo.json"))
    assert list(df.columns[:3]) == ["ts", "temp", "rh"]
    assert len(df) == 3
    assert str(df["ts"].dt.tz) == "UTC"
    assert df["blh"].tolist() == [210, 180, 150]


def test_openaq_parse_locations_keeps_pm_sensors_only():
    locs = openaq.parse_locations(load("openaq_locations.json"))
    assert len(locs) == 1
    assert locs[0]["id"] == "openaq-3409360"
    assert locs[0]["sensors"] == {"pm10": 11111, "pm25": 11112}


def test_openaq_picks_the_replacement_sensor():
    loc = {"id": 6956, "name": "Powai", "coordinates": {"latitude": 19.1375, "longitude": 72.9151},
           "sensors": [{"id": 12235895, "parameter": {"name": "pm10"}}, {"id": 20010, "parameter": {"name": "pm10"}},
                       {"id": 20079, "parameter": {"name": "pm25"}}, {"id": 12235896, "parameter": {"name": "pm25"}}]}
    assert openaq.parse_locations({"results": [loc]})[0]["sensors"] == {"pm10": 12235895, "pm25": 12235896}


def test_openaq_parse_hours_drops_bad_values():
    df = openaq.parse_hours(load("openaq_hours.json"))
    assert df["value"].tolist() == [142.5, 120.0]


def test_overpass_parse():
    recs = overpass.parse(load("overpass.json"))
    assert [r["kind"] for r in recs] == ["school", "hospital"]
    assert recs[1]["lat"] == 19.12


def _osm(type_, id_, name, amenity, lat=19.11, lon=72.86, **tags):
    el = {"type": type_, "id": id_, "tags": {"amenity": amenity, **({"name": name} if name else {}), **tags}}
    if type_ == "node":
        el.update(lat=lat, lon=lon)
    else:
        el["center"] = {"lat": lat, "lon": lon}
    return el


def test_overpass_keeps_inpatient_places_and_drops_clinics():
    els = [_osm("node", 1, "Nanavati Hospital", "hospital"),
           _osm("node", 2, "Mukund Maternity and Surgical Nursing Home", "hospital", lat=19.12),
           _osm("node", 3, "Vatsal Nicu and Childrens Hospital", "hospital", lat=19.13),
           _osm("node", 4, "Powai Dental Clinic", "hospital", lat=19.10),
           _osm("node", 5, "Dr Manveen Gill", "hospital", lat=19.10, lon=72.87),
           _osm("node", 6, "Nutan Mammography and Sonography Centre", "hospital", lat=19.10, lon=72.88),
           _osm("node", 7, None, "hospital", lat=19.10, lon=72.89)]
    names = [r["name"] for r in overpass.parse({"elements": els})]
    assert names == ["Nanavati Hospital", "Mukund Maternity and Surgical Nursing Home",
                     "Vatsal Nicu and Childrens Hospital"]


def test_overpass_reads_relations_and_kindergartens():
    els = [_osm("relation", 9, "Holy Family High School", "school"),
           _osm("node", 10, "Little Feet Kindergarten", "kindergarten", lat=19.12)]
    recs = overpass.parse({"elements": els})
    assert [(r["id"], r["kind"]) for r in recs] == [("osm-relation-9", "school"), ("osm-node-10", "school")]


def test_overpass_merges_a_school_mapped_twice():
    els = [_osm("way", 20, "Shivaji School", "school", lat=19.1100, lon=72.8600),
           _osm("node", 21, "Shivaji School", "school", lat=19.1103, lon=72.8602),
           _osm("node", 23, "shivaji school", "school", lat=19.1101, lon=72.8601),
           _osm("node", 22, "Shivaji School", "school", lat=19.1300, lon=72.8800)]  # same name, 2.8 km away
    assert [r["id"] for r in overpass.parse({"elements": els})] == ["osm-way-20", "osm-node-22"]


def test_overpass_falls_back_to_a_mirror():
    seen = []

    def reply(req):
        seen.append(req.url.host)
        if req.url.host == "overpass-api.de":
            raise httpx.ConnectError("reset")
        return httpx.Response(200, json={"elements": [_osm("node", 1, "Test School", "school")]})

    client = httpx.Client(transport=httpx.MockTransport(reply))
    recs = overpass.fetch([72.8, 19.0, 72.9, 19.1], client=client, sleep=lambda s: None)
    assert recs[0]["name"] == "Test School"
    assert seen[0] == "overpass-api.de" and seen[-1] != "overpass-api.de"


def test_receptor_search_area_extends_past_the_ward():
    min_lon, min_lat, max_lon, max_lat = pipeline.receptor_bbox([72.835, 19.09, 72.91, 19.14])
    assert min_lon < 72.835 and min_lat < 19.09 and max_lon > 72.91 and max_lat > 19.14


def test_http_get_retries_server_errors_and_rate_limits():
    replies = iter([httpx.Response(500), httpx.Response(429, headers={"x-ratelimit-reset": "7"}),
                    httpx.Response(200, json={"ok": True})])
    client = httpx.Client(transport=httpx.MockTransport(lambda req: next(replies)))
    waits = []
    r = http.get(client, "https://example.test/x", sleep=waits.append)
    assert r.json() == {"ok": True}
    assert waits == [2.0, 8]  # backoff, then the rate-limit reset + 1


def test_http_get_gives_up_after_its_tries():
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500)))
    with pytest.raises(httpx.HTTPStatusError):
        http.get(client, "https://example.test/x", tries=2, sleep=lambda s: None)


def test_openaq_history_is_fetched_in_short_windows():
    seen = []

    def reply(req):
        seen.append((datetime.fromisoformat(req.url.params["datetime_from"]),
                     datetime.fromisoformat(req.url.params["datetime_to"])))
        return httpx.Response(200, json={"results": []})

    end = datetime(2026, 10, 11, tzinfo=timezone.utc)
    client = httpx.Client(transport=httpx.MockTransport(reply))
    openaq.fetch_sensor_hours("key", 1, end - timedelta(days=420), end, client=client)
    assert len(seen) == 14
    assert seen[0][0] == end - timedelta(days=420) and seen[-1][1] == end
    assert all(hi - lo <= openaq.WINDOW for lo, hi in seen)


def _readings(station, end, hours, synthetic):
    ts = pd.date_range(end=end, periods=hours, freq="h", tz="UTC")
    return pd.DataFrame({"station_id": station, "ts": ts, "pm10": 80.0, "synthetic": synthetic})


def test_fresh_real_stations_anchor_the_forecast():
    now = pd.Timestamp("2026-10-11 21:00", tz="UTC")
    rd = pd.concat([_readings("real", now - pd.Timedelta(hours=2), 48, False),
                    _readings("seed", now, 48, True)])
    t0, active = pipeline.anchor(rd, now)
    assert t0 == now - pd.Timedelta(hours=2) and list(active) == ["real"]


def test_stale_real_stations_hand_over_to_synthetic():
    now = pd.Timestamp("2026-10-11 21:00", tz="UTC")
    rd = pd.concat([_readings("real", now - pd.Timedelta(days=4), 48, False),
                    _readings("seed", now, 48, True)])
    t0, active = pipeline.anchor(rd, now)
    assert t0 == now and list(active) == ["seed"]


# ---------- plume ----------

MET_NIGHT = plume.Met(wind_speed=1.2, wind_dir=90, blh=200, hour_ist=6.0)   # calm, from the east
MET_DAY = plume.Met(wind_speed=4.0, wind_dir=270, blh=1200, hour_ist=14.0)  # breezy, from the west


def test_concentration_falls_with_distance_and_off_axis():
    q = plume.emission_g_s(6000, "demolition")
    near = plume.concentration(np.array([200.0]), np.array([0.0]), q, MET_NIGHT, 77)[0]
    far = plume.concentration(np.array([1000.0]), np.array([0.0]), q, MET_NIGHT, 77)[0]
    side = plume.concentration(np.array([200.0]), np.array([300.0]), q, MET_NIGHT, 77)[0]
    upwind = plume.concentration(np.array([-200.0]), np.array([0.0]), q, MET_NIGHT, 77)[0]
    assert near > far > 0
    assert side < near
    assert upwind == 0


def test_calm_shallow_hours_are_worse_than_breezy_afternoons():
    q = plume.emission_g_s(6000, "demolition")
    x, y = np.array([500.0]), np.array([0.0])
    assert plume.concentration(x, y, q, MET_NIGHT, 77)[0] > 5 * plume.concentration(x, y, q, MET_DAY, 77)[0]


def test_plume_frame_round_trip_and_direction():
    lat0, lon0 = 19.11, 72.86
    # Wind from the east carries dust west: a point due west should be downwind (x > 0).
    x, y = plume.to_plume_frame(lat0, lon0, lat0, lon0 - 0.005, MET_NIGHT)
    assert x > 0 and abs(y) < 1
    lat, lon = plume.from_plume_frame(lat0, lon0, 300, 50, MET_NIGHT)
    x2, y2 = plume.to_plume_frame(lat0, lon0, lat, lon, MET_NIGHT)
    assert x2 == pytest.approx(300, abs=0.5) and y2 == pytest.approx(50, abs=0.5)


def test_footprint_polygon_is_closed_and_points_downwind():
    fp = plume.footprint(19.11, 72.86, plume.emission_g_s(6000, "demolition"), MET_NIGHT, 77, threshold=25)
    assert fp.ring[0] == fp.ring[-1]
    assert fp.length_m > 200
    lons = [p[0] for p in fp.ring]
    assert min(lons) < 72.86 - 0.002  # extends west


# ---------- Safe-Work Windows ----------

def _settings():
    return Settings(database_url="", openaq_api_key=None, ward_id="K-East")


def test_school_downwind_triggers_avoid_and_clear_afternoon_is_go():
    sites = pd.DataFrame([{"id": "A", "name": "A", "activity": "demolition", "lat": 19.11, "lon": 72.86, "area_m2": 6000}])
    recs = pd.DataFrame([{"id": "s", "name": "West School", "kind": "school", "lat": 19.11, "lon": 72.855, "population": 1000}])
    wx = pd.DataFrame({
        "ts": pd.to_datetime(["2026-10-12T00:30Z", "2026-10-12T09:00Z"]),  # 06:00 and 14:30 IST
        "wind_speed": [1.2, 4.0], "wind_dir": [90, 270], "blh": [200, 1200],
    })
    hours = windows.evaluate(sites, recs, wx, pd.Series(dtype=float), _settings())
    assert [h.status for h in hours] == ["avoid", "go"]
    assert "West School" in hours[0].reason
    assert hours[0].exposed_people == 1000
    (rid, conc), = hours[0].exposures
    assert hours[0].person_exposure_15 == pytest.approx(1000 * conc)  # people x µg/m³ over the exposures rows
    assert hours[0].person_exposure == pytest.approx(1000 * conc)     # one receptor: nothing fainter to add
    assert hours[1].person_exposure_15 == 0
    assert hours[0].person_exposure_ward == hours[0].person_exposure  # no boundary given: everyone is in the ward


def test_person_exposure_counts_faint_dust_that_no_exposures_row_holds():
    sites = pd.DataFrame([{"id": "A", "name": "A", "activity": "demolition", "lat": 19.11, "lon": 72.86, "area_m2": 6000}])
    town = pd.DataFrame([
        {"id": "s", "name": "West School", "kind": "school", "lat": 19.11, "lon": 72.855, "population": 1000},
        {"id": "far", "name": "Homes far west", "kind": "housing", "lat": 19.11, "lon": 72.82, "population": 20000},
        {"id": "up", "name": "Homes upwind", "kind": "housing", "lat": 19.11, "lon": 72.87, "population": 20000},
    ]).assign(in_ward=[True, False, True])  # the far homes lie in the next ward
    met = plume.Met(1.2, 90, 200, 6.0)
    wx = pd.DataFrame([{"ts": pd.Timestamp("2026-10-12T00:30Z"), "wind_speed": 1.2, "wind_dir": 90, "blh": 200}])
    (h,) = windows.evaluate(sites, town, wx, pd.Series(dtype=float), _settings())
    x, y = plume.to_plume_frame(19.11, 72.86, 19.11, 72.82, met)
    far = plume.concentration(np.array([x]), np.array([y]), plume.emission_g_s(6000, "demolition"), met, 6000 ** 0.5)[0]
    assert 0 < far < _settings().caution_threshold
    assert [r for r, _ in h.exposures] == ["s"]
    assert h.person_exposure == pytest.approx(h.person_exposure_15 + 20000 * far)  # upwind homes add nothing
    assert h.person_exposure_ward == pytest.approx(h.person_exposure_15)            # the next ward's homes kept apart


# ---------- rain (AP-42 13.2.1, hour by hour) ----------

def test_rain_follows_ap42_hour_by_hour():
    ts = pd.date_range("2026-07-01T00:00Z", periods=22, freq="h")
    precip = [0.0, 0.3, 5.0, 0.0, 0.2, 0.0, 0.0] + [4.0] * 15
    fx = windows.rain_effect(pd.DataFrame({"ts": ts, "precip": precip})).set_index("ts")
    # Dry; two wet hours (0.254 mm or more) make no dust; then two hours of 20% credit (0.2 mm is dry).
    assert list(fx["dust_factor"][:7]) == [1.0, 0.0, 0.0, 0.8, 0.8, 1.0, 1.0]
    assert pd.isna(fx["rain_since"].iloc[0]) and list(fx["rain_since"][1:5]) == [0, 0, 1, 2]
    after_long_rain = windows.rain_effect(pd.DataFrame({
        "ts": pd.date_range("2026-07-01T00:00Z", periods=30, freq="h"), "precip": [4.0] * 15 + [0.0] * 15}))
    assert list(after_long_rain["dust_factor"][15:]) == [0.8] * 12 + [1.0] * 3   # credit stops at 12 h
    drizzle = windows.rain_effect(pd.DataFrame({"ts": ts[:3], "precip": [0.2, 0.2, None]}))
    assert list(drizzle["dust_factor"]) == [1.0, 1.0, 1.0]                        # each hour under 0.254 mm: dry


_SITE = pd.DataFrame([{"id": "A", "name": "A", "activity": "demolition", "lat": 19.11, "lon": 72.86, "area_m2": 6000}])
_SCHOOL = pd.DataFrame([{"id": "s", "name": "West School", "kind": "school", "lat": 19.11, "lon": 72.855, "population": 1000}])
_CALM = {"wind_speed": 1.2, "wind_dir": 90, "blh": 200}


def test_forecast_rain_lowers_the_increment_and_the_reason_names_it():
    wx = pd.DataFrame([
        {"ts": pd.Timestamp("2026-11-12T00:30Z"), **_CALM, "precip": 0.0, "dust_factor": 1.0, "rain_since": None},
        {"ts": pd.Timestamp("2026-11-13T00:30Z"), **_CALM, "precip": 0.0, "dust_factor": 0.8, "rain_since": 2},
    ])
    dry, drying = windows.evaluate(_SITE, _SCHOOL, wx, pd.Series(dtype=float), _settings())
    assert drying.exposures[0][1] == pytest.approx(dry.exposures[0][1] * 0.8)
    assert drying.person_exposure == pytest.approx(dry.person_exposure * 0.8)
    assert "rain" not in dry.reason
    assert "rain 2 h ago" in drying.reason and "20%" in drying.reason


def test_no_dust_while_it_rains_and_the_reason_says_so():
    wx = pd.DataFrame([{"ts": pd.Timestamp("2026-11-13T00:30Z"), **_CALM, "precip": 3.2, "dust_factor": 0.0,
                        "rain_since": 0}])
    (h,) = windows.evaluate(_SITE, _SCHOOL, wx, pd.Series(dtype=float), _settings())
    assert h.status == "go" and h.exposures == [] and h.person_exposure == 0 and h.max_conc == 0
    assert "rain (3.2 mm) keeps the dust down" in h.reason


# ---------- forecast ----------

def test_forecast_beats_persistence_on_synthetic_year():
    end = pd.Timestamp("2026-10-01T00:00Z")
    wx = synthetic.weather(end - pd.Timedelta(days=400), end + pd.Timedelta(hours=72))
    rd = synthetic.readings(wx[wx["ts"] <= end], ["s1", "s2"])
    model = forecast.train(rd, wx, horizon=24)
    m = model.metrics
    assert m["mae_model"] < m["mae_persistence"]
    fc = forecast.predict(model, rd, wx, end, horizon=24)
    ward = fc[fc["station_id"] == "ward"]
    assert len(ward) == 24
    assert (ward["pm10_lo"] <= ward["pm10"]).all() and (ward["pm10"] <= ward["pm10_hi"]).all()
    assert ward["p_exceed"].between(0, 1).all()


def test_cams_features_are_optional_and_used_when_given():
    end = pd.Timestamp("2026-10-01T00:00Z")
    wx = synthetic.weather(end - pd.Timedelta(days=120), end + pd.Timedelta(hours=72))
    rd = synthetic.readings(wx[wx["ts"] <= end], ["s1"])
    # A CAMS series that knows something the lags don't: the station's own value, noisy, at the target hour.
    rng = np.random.default_rng(0)
    cams = rd.assign(pm10=rd["pm10"] * 0.6 + rng.normal(0, 3, len(rd)))
    with_c = forecast.train(rd, wx, horizon=24, cams=cams)
    without = forecast.train(rd, wx, horizon=24)
    assert set(forecast.CAMS_FEATURES) <= set(with_c.features) and not set(forecast.CAMS_FEATURES) & set(without.features)
    assert with_c.metrics["mae_model"] < without.metrics["mae_model"]
    fc = forecast.predict(with_c, rd, wx, end - pd.Timedelta(hours=24), horizon=24, cams=cams)
    assert len(fc[fc["station_id"] == "ward"]) == 24
    # a model trained without CAMS ignores a CAMS frame it is handed
    assert len(forecast.predict(without, rd, wx, end, horizon=24, cams=cams)) > 0


def test_overpass_construction_sites():
    sites = overpass.parse_sites(load("overpass_construction.json"))
    by = {s["id"]: s for s in sites}
    assert set(by) == {"osm-way-101", "osm-way-102", "osm-relation-104"}  # too small and too large are dropped
    assert by["osm-way-101"]["activity"] == "excavation" and by["osm-way-101"]["name"].startswith("Metro Line 7A")
    assert by["osm-relation-104"]["activity"] == "demolition"
    assert by["osm-way-102"]["activity"] == "structure" and by["osm-way-102"]["name"].startswith("Construction site")
    assert 2000 < by["osm-way-101"]["area_m2"] < 40000
    assert all(s["source"] == "osm" and s["demo"] is False for s in sites)
    # `out tags bb` returns bounds only, so a site sits at the middle of them (where Overpass puts its centre)
    assert (by["osm-way-101"]["lat"], by["osm-way-101"]["lon"]) == pytest.approx((19.1172, 72.8561))


def _geometries(q):
    out = re.search(r"^out\b[^;]*;", q, re.M).group(0)
    return [t for t in re.findall(r"\w+", out) if t in ("geom", "bb", "center")]


def test_each_overpass_query_asks_for_the_one_geometry_its_parser_reads():
    # Overpass keeps one geometry per `out` (the last of geom, bb, center): `out center tags bb` sent bounds only,
    # and every site was dropped for want of a centre. The ohsome fallback hid it until ohsome shut down (#86).
    assert _geometries(overpass.sites_query(BBOX)) == ["bb"]  # sites need their extent for the area filter
    assert _geometries(overpass.query(BBOX)) == ["center"]  # schools and hospitals need a point


def test_a_mirror_whose_elements_are_all_unusable_says_how_many_it_sent(caplog):
    shapes = {"overpass-api.de": [{"type": "way", "id": 1, "center": {"lat": 19.11, "lon": 72.86}, "tags": {}}] * 2}

    def reply(req):
        return httpx.Response(200, json={"elements": shapes.get(req.url.host, [])})
    with pytest.raises(overpass.Unavailable) as e:
        overpass.fetch_sites(BBOX, client=overpass.client(transport=httpx.MockTransport(reply)), sleep=lambda s: None)
    assert "overpass-api.de: 2 elements, none usable" in str(e.value)
    assert "overpass.kumi.systems: answered with nothing" in str(e.value)






def test_ohsome_area_by_cell_batches_and_parses():
    from dusttrace.sources import ohsome
    seen = []

    def handler(req):
        body = dict(httpx.QueryParams(req.content.decode()))
        ids = [b.split(":")[0] for b in body["bboxes"].split("|")]
        seen.append(len(ids))
        return httpx.Response(200, json={"groupByResult": [
            {"groupByObject": i, "result": [{"timestamp": "2026-07-27T09:00:00Z", "value": 100.0 * n}]} for n, i in enumerate(ids)]})
    cells = [{"id": f"c{n}", "bbox": [72.8, 19.1, 72.81, 19.11]} for n in range(5)]
    areas = ohsome.area_by_cell(cells, client=httpx.Client(transport=httpx.MockTransport(handler)), batch=2)
    assert seen == [2, 2, 1] and areas == {"c0": 0.0, "c1": 100.0, "c2": 0.0, "c3": 100.0, "c4": 0.0}


# Issue #86: ohsome v1 shut down on 30 Nov 2026; overpass-api.de refuses httpx's default client.
KUMI_DOWN = ('<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE html><html><head><title>OSM3S Response</title></head><body>'
             '<p>The data included in this document is from www.openstreetmap.org.</p><p><strong style="color:#FF0000">'
             'Error</strong>: runtime error: open64: 2 No such file or directory /opt/osm/db//osm3s_osm_base Unix_Socket::7 </p>'
             '</body></html>')
BBOX = [72.835, 19.09, 72.91, 19.14]


def test_overpass_names_the_project_in_its_user_agent():
    agents = []

    def reply(req):
        agents.append(req.headers.get("user-agent", ""))
        if b"construction" in req.content:
            return httpx.Response(200, json=load("overpass_construction.json"))
        return httpx.Response(200, json={"elements": [_osm("node", 1, "Test School", "school")]})
    overpass.fetch(BBOX, client=overpass.client(transport=httpx.MockTransport(reply)), sleep=lambda s: None)
    overpass.fetch_sites(BBOX, client=overpass.client(transport=httpx.MockTransport(reply)), sleep=lambda s: None)
    assert len(agents) == 2
    assert all(a.startswith("DustTrace/") and "github.com/Ansh-Sonkusare/dusttrace" in a for a in agents)


def test_a_mirror_that_answers_200_with_an_error_page_is_skipped_and_its_error_logged(caplog):
    def reply(req):
        if req.url.host == "overpass-api.de":
            return httpx.Response(406)
        if req.url.host == "overpass.kumi.systems":
            return httpx.Response(200, text=KUMI_DOWN, headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(200, json={"elements": [_osm("node", 1, "Test School", "school")]})
    with caplog.at_level("WARNING", logger="dusttrace"):
        recs = overpass.fetch(BBOX, client=overpass.client(transport=httpx.MockTransport(reply)), sleep=lambda s: None)
    assert [r["name"] for r in recs] == ["Test School"]
    assert "overpass-api.de: HTTP 406" in caplog.text
    assert "overpass.kumi.systems: runtime error: open64: 2 No such file or directory" in caplog.text


def test_when_every_mirror_fails_the_error_names_each_and_nothing_is_written(monkeypatch):
    def reply(req):
        if req.url.host == "overpass-api.de":
            return httpx.Response(406)
        if req.url.host == "overpass.kumi.systems":
            return httpx.Response(200, text=KUMI_DOWN)
        return httpx.Response(504)
    monkeypatch.setattr(overpass, "client", lambda **k: httpx.Client(transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    for fetch, kept in ((pipeline.fetch_osm_receptors, "schools and hospitals"), (pipeline.fetch_osm_sites, "construction sites")):
        with pytest.raises(RuntimeError) as e:
            fetch(BBOX)
        msg = str(e.value)
        assert "overpass-api.de: HTTP 406" in msg and "overpass.kumi.systems: runtime error" in msg
        assert "maps.mail.ru: HTTP 504" in msg and f"the stored {kept} stay" in msg


def test_an_empty_overpass_answer_is_refused(monkeypatch):
    # Seen on Oct 12: the mail.ru mirror answered 200 with no usable sites for a ward with ~22.
    monkeypatch.setattr(overpass, "fetch_sites", lambda bbox, **k: [])
    monkeypatch.setattr(overpass, "fetch", lambda bbox, **k: [])
    with pytest.raises(RuntimeError, match="no construction sites; the stored construction sites stay"):
        pipeline.fetch_osm_sites(BBOX)
    with pytest.raises(RuntimeError, match="no schools and hospitals; the stored schools and hospitals stay"):
        pipeline.fetch_osm_receptors(BBOX)


def test_housing_says_why_it_cannot_refresh_and_writes_nothing(monkeypatch):
    from dusttrace.sources import ohsome
    moved = httpx.Response(301, headers={"location": "https://docs.ohsome.org/ohsome-api/v2/migration_guide.html"},
                           request=httpx.Request("POST", ohsome.AREA_URL))

    def gone(cells, **k):
        moved.raise_for_status()
    monkeypatch.setattr(ohsome, "area_by_cell", gone)
    settings = Settings(database_url="postgresql://unused", openaq_api_key=None, ward_id="K-East")
    with pytest.raises(RuntimeError, match=r"shut down on 30 Nov 2026.*the stored housing receptors stay"):
        pipeline.load_housing_osm(None, settings)  # fails before it touches the database


def test_a_mirror_whose_query_failed_inside_a_200_is_skipped(caplog):
    # 7 Dec: overpass-api.de answered the site query 200 with nothing in it, so the pull stopped there.
    # Overpass reports a timed-out or out-of-memory query as a 200 with a remark and no elements.
    def reply(req):
        if req.url.host == "overpass-api.de":
            return httpx.Response(200, json={"version": 0.6, "elements": [],
                                             "remark": "runtime error: Query timed out in \"query\" at line 3 after 61 seconds."})
        if req.url.host == "overpass.kumi.systems":
            return httpx.Response(200, json={"version": 0.6, "elements": []})
        return httpx.Response(200, json=load("overpass_construction.json"))
    with caplog.at_level("WARNING", logger="dusttrace"):
        sites = overpass.fetch_sites(BBOX, client=overpass.client(transport=httpx.MockTransport(reply)), sleep=lambda s: None)
    assert len(sites) == 3
    assert "overpass-api.de: runtime error: Query timed out" in caplog.text
    assert "overpass.kumi.systems: answered with nothing" in caplog.text


def test_when_every_mirror_answers_with_nothing_the_stored_rows_stay(monkeypatch):
    monkeypatch.setattr(overpass, "client", lambda **k: httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"elements": []}))))
    with pytest.raises(RuntimeError) as e:
        pipeline.fetch_osm_sites(BBOX)
    assert "overpass-api.de: answered with nothing" in str(e.value) and "the stored construction sites stay" in str(e.value)

