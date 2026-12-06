import json

import numpy as np
import pandas as pd
import pytest

from dusttrace import backtest, forecast
from dusttrace.sources import synthetic

START = pd.Timestamp("2026-01-01 00:00", tz="UTC")


@pytest.fixture(scope="module")
def data():
    wx = synthetic.weather(START - pd.Timedelta(days=150), START + pd.Timedelta(days=12))
    rd = synthetic.readings(wx, ["s1", "s2"])
    return rd, wx


def test_forecast_at_an_origin_ignores_later_readings(data):
    rd, wx = data
    past = rd[rd["ts"] < START]
    model = forecast.train(past, wx, horizon=24)
    origin = START + pd.Timedelta(days=3)
    clean = rd[rd["ts"] <= origin]
    poisoned = rd.copy()
    poisoned.loc[poisoned["ts"] > origin, "pm10"] = 9999.0  # what happened later must not matter
    a = forecast.predict(model, clean, wx, origin, 24)
    b = forecast.predict(model, poisoned, wx, origin, 24)
    pd.testing.assert_frame_equal(a.reset_index(drop=True), b.reset_index(drop=True))


def test_backtest_trains_only_on_the_past_and_reports_by_horizon(data):
    rd, wx = data
    res = backtest.run(rd, wx, START, START + pd.Timedelta(days=8), horizon=48, step_h=24)
    assert res.train_end == START and res.origins == 7  # daily, Jan 1 to Jan 7: the last leaves 48 h to score
    assert set(res.metrics) == {"1-24", "25-48"}
    for m in res.metrics.values():
        assert m["n"] > 0 and m["mae_model"] >= 0 and 0 <= m["coverage_10_90"] <= 1
    assert res.spike_day is not None and "p_exceed_max" in res.spike_day


def test_metrics_on_a_toy_series():
    rows = pd.DataFrame({
        "h": [1, 2, 30, 31],
        "pred": [100.0, 110.0, 50.0, 60.0], "lo": [90.0, 100.0, 40.0, 70.0], "hi": [120.0, 130.0, 60.0, 80.0],
        "p": [0.9, 0.2, 0.1, 0.1], "actual": [105.0, 120.0, 55.0, 50.0], "persist": [95.0, 95.0, 45.0, 45.0],
    })
    m = backtest.metrics(rows, threshold=100.0)
    assert m["1-24"]["mae_model"] == 7.5 and m["1-24"]["mae_persistence"] == 17.5
    assert m["1-24"]["f1_exceed_model"] == pytest.approx(2 / 3, abs=1e-3)   # caught 1 of 2 exceedances, no false alarm
    assert m["1-24"]["f1_exceed_persistence"] == 0
    assert m["25-48"]["coverage_10_90"] == 0.5
    assert m["25-48"]["n"] == 2


def test_outage_replay_scores_the_fill_against_real_data(data):
    rd, wx = data
    rd = rd.dropna(subset=["pm10"])
    model_pm = rd.groupby("ts")["pm10"].mean() * 0.6  # a model that reads 40% low
    cams_df = pd.concat([pd.DataFrame({"station_id": s, "ts": model_pm.index, "pm10": model_pm.to_numpy()})
                         for s in rd["station_id"].unique()])
    res = backtest.outage_replay(rd, cams_df, wx, START, START + pd.Timedelta(days=6), outage_h=96)
    assert set(res["metrics"]) == {"real", "filled", "cams_direct", "last_value"}
    for m in res["metrics"].values():
        assert set(m) == {"1-24", "25-48"} and m["1-24"]["n"] > 0
    assert res["outage_hours"] == 96 and res["origins"] == 5


# Spike-day replay (issue #71): each day measured above 100 µg/m³ against the forecast issued 24-48 h before it began.
IST = pd.Timedelta(hours=5.5)


def _issued(origins, hot_from):
    """72 h ward forecasts issued at each origin: 80 µg/m³, or 170 from `hot_from` on; band ±20; P(>100) 0.3."""
    out = {}
    for t0 in origins:
        ts = pd.date_range(t0 + pd.Timedelta(hours=1), periods=72, freq="h", tz="UTC")
        pm = np.where(ts >= hot_from, 170.0, 80.0)
        out[t0] = pd.DataFrame({"pm10": pm, "pm10_lo": pm - 20, "pm10_hi": pm + 20, "p_exceed": 0.3}, index=ts)
    return out


def test_replay_takes_each_day_measured_above_100_and_the_forecast_issued_24_to_48_h_before_it():
    start, end = pd.Timestamp("2026-01-01", tz="UTC"), pd.Timestamp("2026-01-08", tz="UTC")
    idx = pd.date_range(start - pd.Timedelta(days=2), end + pd.Timedelta(days=1), freq="h", tz="UTC")
    actual = pd.Series(80.0, index=idx)
    begins = pd.Timestamp("2026-01-05", tz="UTC") - IST          # IST midnight, 18:30 UTC the day before
    day = idx[(idx >= begins) & (idx < begins + pd.Timedelta(hours=24))]
    actual[day[10:]] = 150.0                                     # day mean 120.8
    early = idx[(idx >= pd.Timestamp("2026-01-02", tz="UTC") - IST) & (idx < pd.Timestamp("2026-01-03", tz="UTC") - IST)]
    actual[early] = 150.0                                        # 2 Jan: no forecast was issued 24-48 h before it
    thin = idx[(idx >= pd.Timestamp("2026-01-07", tz="UTC") - IST) & (idx < pd.Timestamp("2026-01-08", tz="UTC") - IST)]
    actual[thin] = 150.0
    actual = actual.drop(thin[:7])                               # 7 Jan: 17 measured hours are not a day
    issued = _issued(pd.date_range(start, end - pd.Timedelta(hours=72), freq="24h", tz="UTC"), hot_from=day[12])
    issued[pd.Timestamp("2026-01-02", tz="UTC")]["p_exceed"] = 0.7  # its day 2, 4 Jan, stayed at 80: a false alarm

    out = backtest.replay_days(actual, issued, start, end)

    assert [d["day"] for d in out["days"]] == ["2026-01-05"] and out["without_forecast"] == ["2026-01-02"]
    assert out["quiet"] == {"days": 3, "flagged": 1}  # 3, 4 and 6 Jan: at or below 100, with a forecast 24-48 h before
    assert json.loads(json.dumps(out)) == out  # stored as it is (backtests.replays)
    d = out["days"][0]
    assert pd.Timestamp(d["starts_at"]) == begins
    assert pd.Timestamp(d["issued_at"]) == pd.Timestamp("2026-01-03 00:00", tz="UTC") and d["lead_hours"] == 42.5
    assert d["measured_mean"] == pytest.approx(120.8, abs=0.05)
    assert [pd.Timestamp(h["ts"]) for h in d["hours"]] == list(day)
    assert [h["measured"] for h in d["hours"]] == [80.0] * 10 + [150.0] * 14
    assert [(h["pm10"], h["lo"], h["hi"], h["p"]) for h in d["hours"][:2]] == [(80.0, 60.0, 100.0, 0.3)] * 2
    # the 24 h mean of what was measured passed 100 with its 7th hot hour; the forecast's own with its 6th
    assert pd.Timestamp(d["crossed_at"]) == day[16] and not d["above_at_start"]
    assert pd.Timestamp(d["forecast_crossed_at"]) == day[17]
    assert d["forecast_mean"] == pytest.approx(125.0) and d["p_exceed_max"] == 0.3 and not d["flagged"]


@pytest.fixture(scope="module")
def winter():
    """Six weeks of history, a little dustier than the generator, so the test window has days above 100."""
    wx = synthetic.weather(START - pd.Timedelta(days=40), START + pd.Timedelta(days=12))
    rd = synthetic.readings(wx, ["s1", "s2"])
    rd["pm10"] *= 1.2
    return rd, wx


def test_a_replayed_day_was_forecast_before_it_began_and_nothing_later_changes_it(winter):
    rd, wx = winter
    end = START + pd.Timedelta(days=9)
    res = backtest.run(rd, wx, START, end, horizon=72)
    ward = rd.dropna(subset=["pm10"]).groupby("ts")["pm10"].mean()
    days = ward.groupby((ward.index + IST).date).agg(["mean", "count"])
    measured_above = {str(k) for k, r in days.iterrows() if r["mean"] > 100 and r["count"] >= 18
                      and pd.Timestamp(k).tz_localize("UTC") - IST >= START
                      and pd.Timestamp(k).tz_localize("UTC") - IST + pd.Timedelta(hours=24) <= end}
    replayed = res.replays["days"]
    assert replayed and {d["day"] for d in replayed} | set(res.replays["without_forecast"]) == measured_above
    for d in replayed:
        assert pd.Timestamp(d["issued_at"]) <= pd.Timestamp(d["starts_at"]) - pd.Timedelta(hours=24)

    first = replayed[0]
    poisoned = rd.copy()
    poisoned.loc[poisoned["ts"] > pd.Timestamp(first["issued_at"]), "pm10"] = 999.0  # all that came after
    again = next(d for d in backtest.run(poisoned, wx, START, end, horizon=72).replays["days"] if d["day"] == first["day"])
    forecast_of = lambda d: [(h["ts"], h["pm10"], h["lo"], h["hi"], h["p"]) for h in d["hours"]]
    assert again["issued_at"] == first["issued_at"] and forecast_of(again) == forecast_of(first)
    assert {h["measured"] for h in again["hours"] if h["measured"] is not None} == {999.0}
