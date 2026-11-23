import pandas as pd

from dusttrace import attribution

T0 = pd.Timestamp("2026-01-20 00:00", tz="UTC")
STATION = {"id": "st", "name": "Chakala station", "lat": 19.11, "lon": 72.86}


def wx_from(deg, speed=2.0, hours=24, blh=400.0):
    ts = pd.date_range(T0 + pd.Timedelta(hours=1), periods=hours, freq="h", tz="UTC")
    return pd.DataFrame({"ts": ts, "wind_speed": speed, "wind_dir": float(deg), "blh": blh})


def p_high(wx, p=0.8):
    return pd.Series(p, index=pd.DatetimeIndex(wx["ts"]))


def site(id_, dlat=0.0, dlon=0.0, **kw):
    return {"id": id_, "name": f"Site {id_}", "lat": STATION["lat"] + dlat, "lon": STATION["lon"] + dlon, **kw}


def test_back_trajectory_runs_upwind():
    pts = attribution.back_trajectory(STATION["lat"], STATION["lon"], wx_from(90).iloc[:3])
    lons = [p[1] for p in pts]
    assert lons[0] == STATION["lon"] and all(b > a for a, b in zip(lons, lons[1:]))  # wind from the east: look east


def test_site_directly_upwind_outranks_one_off_axis():
    wx = wx_from(90)  # wind from the east
    sites = [site("up", dlon=0.01), site("side", dlat=0.01), site("down", dlon=-0.01)]
    exp = attribution.upwind_exposure(sites, [STATION], wx, p_high(wx))
    assert exp["up"] > 0.5 > exp["side"] and exp["down"] == 0


def test_no_spike_risk_means_no_upwind_exposure():
    wx = wx_from(90)
    exp = attribution.upwind_exposure([site("up", dlon=0.01)], [STATION], wx, p_high(wx, 0.1))
    assert exp["up"] == 0


def test_low_trust_raises_priority():
    ranked = attribution.rank([
        {"site_id": "A", "name": "A", "upwind": 0.5, "trust": 95, "has_sensor": True},
        {"site_id": "B", "name": "B", "upwind": 0.5, "trust": 30, "has_sensor": True},
    ])
    assert [r.site_id for r in ranked] == ["B", "A"]
    assert ranked[0].rank == 1 and ranked[0].score > ranked[1].score


def test_reasons_name_the_two_largest_components():
    ranked = attribution.rank([
        {"site_id": "D", "name": "Debris yard", "upwind": 0.9, "trust": None, "has_sensor": False,
         "reports": 0, "violations": 0, "upwind_station": "Chakala station", "upwind_hours": 7},
    ])
    r = ranked[0]
    assert len(r.reasons) == 2
    assert "upwind of Chakala station" in r.reasons[0] and "no dust monitor" in r.reasons[1]
    assert set(r.components) == {"upwind", "trust", "reports", "unsensored", "violations"}


def test_ranking_is_deterministic_on_ties():
    rows = [{"site_id": x, "name": x, "upwind": 0.2, "trust": 80, "has_sensor": True} for x in "CAB"]
    assert [r.site_id for r in attribution.rank(rows)] == ["A", "B", "C"]


def test_unknown_monitor_is_not_counted_as_missing():
    r = attribution.rank([{"site_id": "X", "name": "X", "upwind": 0, "trust": None, "has_sensor": False, "sensor_known": False}])[0]
    assert r.components["unsensored"] == 0 and r.score == 0


def three_sites(**scores):
    """High, mid and low priority sites, with an optional latest Dust Score each."""
    rows = [{"site_id": "hi", "name": "hi", "upwind": 0.9, "trust": 20, "has_sensor": True},
            {"site_id": "mid", "name": "mid", "upwind": 0.5, "trust": 60, "has_sensor": True},
            {"site_id": "lo", "name": "lo", "upwind": 0.0, "trust": 95, "has_sensor": True}]
    return [{**r, "dust_score": scores.get(r["site_id"])} for r in rows]


def test_a_poor_dust_score_goes_to_the_top_with_the_reason():
    ranked = attribution.rank(three_sites(lo=31.6, hi=55))
    assert [r.site_id for r in ranked] == ["lo", "hi", "mid"]
    top = ranked[0]
    assert top.rank == 1 and top.incentive == "top" and top.dust_score == 31.6
    assert top.reasons[0] == "Its latest Dust Score is 31.6/100: below 40 puts it at the top of the list."
    assert ranked[0].score < ranked[1].score  # the priority points themselves are unchanged
    assert ranked[1].incentive is None and ranked[1].dust_score == 55


def test_a_good_dust_score_earns_fewer_routine_visits_and_goes_below_the_rest():
    ranked = attribution.rank(three_sites(hi=86))
    assert [r.site_id for r in ranked] == ["mid", "lo", "hi"]
    good = ranked[-1]
    assert good.incentive == "fewer_visits" and good.rank == 3
    assert good.reasons[0] == ("Its latest Dust Score is 86/100: 80 or more earns fewer routine visits, "
                               "so it goes below the sites without a good score.")
    assert len(good.reasons) == 3  # its own top two reasons stay


def test_sites_in_the_same_band_keep_their_priority_order():
    ranked = attribution.rank(three_sites(hi=20, lo=10, mid=90))
    assert [r.site_id for r in ranked] == ["hi", "lo", "mid"]
    assert ranked[0].incentive == ranked[1].incentive == "top"


def test_without_dust_scores_the_ranking_is_unchanged():
    plain = attribution.rank([{k: v for k, v in r.items() if k != "dust_score"} for r in three_sites()])
    scored = attribution.rank(three_sites())
    assert [r.site_id for r in plain] == [r.site_id for r in scored] == ["hi", "mid", "lo"]
    assert [r.reasons for r in plain] == [r.reasons for r in scored]
    assert all(r.incentive is None and r.dust_score is None for r in scored)


def test_band_edges_follow_the_dust_score():
    ranked = {r.site_id: r for r in attribution.rank(three_sites(hi=40, mid=79.9, lo=80))}
    assert ranked["hi"].incentive is None and ranked["mid"].incentive is None
    assert ranked["lo"].incentive == "fewer_visits"
