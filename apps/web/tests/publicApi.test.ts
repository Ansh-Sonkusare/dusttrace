import { describe, expect, it } from "vitest";
import { API_LIMIT, apiRateLimit, publicForecast, publicHours, publicScores, publicWindows } from "../lib/publicApi";
import { isPublicPath } from "../lib/auth";

const run = { id: 11, issued_at: "2026-10-12T08:00:00.000Z", created_at: "2026-10-12T08:20:00.000Z", data_mode: "filled" as const,
  model: "lightgbm-direct-v1", metrics: { mae_model: 9, stations: ["openaq-1"], newest_real_reading: "2026-10-07T13:00:00+00:00",
  filled: { stations: 11, hours: 115 }, audit: { n: 50, precision: 1, recall: 0.9 } } };

describe("public API", () => {
  it("forecast carries the data mode and sources, not internal metrics", () => {
    const f = publicForecast(run, [{ ts: "2026-10-12T09:00:00.000Z", pm10: 80.123, pm10_lo: 60, pm10_hi: 110, p_exceed: 0.21 }], "K-East");
    expect(f.ward).toBe("K-East");
    expect(f.data_mode).toBe("filled");
    expect(f.newest_real_reading).toBe("2026-10-07T13:00:00+00:00");
    expect(f.hours[0]).toEqual({ ts: "2026-10-12T09:00:00.000Z", pm10: 80.1, pm10_lo: 60, pm10_hi: 110, p_exceed_100: 0.21 });
    expect(JSON.stringify(f)).not.toContain("audit");
    expect(f.units).toBe("µg/m³");
  });

  it("forecast adds the ward's daily 24 h mean exceedance, keeping the hourly shape", () => {
    const hour = { ts: "2026-10-13T08:00:00.000Z", pm10: 80, pm10_lo: 60, pm10_hi: 110, p_exceed: 0.21 }; // the last hour of day 1
    const day = { station_id: "ward", day: 1, starts_at: "2026-10-12T09:00:00.000Z", ends_at: "2026-10-13T08:00:00.000Z", p_exceed: 0.4567 };
    const f = publicForecast(run, [hour], "K-East", [day, { ...day, station_id: "openaq-1", p_exceed: 0.9 }]);
    expect(f.hours[0]).toEqual({ ts: hour.ts, pm10: 80, pm10_lo: 60, pm10_hi: 110, p_exceed_100: 0.21 });
    expect(f.daily_24h_mean).toEqual([{ day: 1, from: day.starts_at, to: day.ends_at, p_exceed_100: 0.46 }]);
    expect(publicForecast(run, [hour], "K-East").daily_24h_mean).toEqual([]);
  });

  it("forecast says where persistence beat the model, and no day runs past the last hour", () => {
    const hour = { ts: "2026-11-26T23:00:00.000Z", pm10: 80, pm10_lo: 60, pm10_hi: 110, p_exceed: 0.21 };
    const day3 = { station_id: "ward", day: 3, starts_at: "2026-11-26T01:00:00.000Z", ends_at: "2026-11-27T00:00:00.000Z", p_exceed: 0.99 };
    const bt = { train_end: "2026-09-24T00:00:00.000Z", test_end: "2026-11-23T00:00:00.000Z", origins: 53, data_mode: "live",
      metrics: { "1-24": { mae_model: 20.87, mae_persistence: 20.5, f1_exceed_model: 0.663, f1_exceed_persistence: 0.646 } },
      daily: { stations: { "1": { f1_model: 0.764, f1_persistence: 0.803 } } } };
    const f = publicForecast(run, [hour], "P-North", [day3], bt);
    expect(f.daily_24h_mean[0].to).toBe("2026-11-26T23:00:00.000Z");
    expect(f.backtest).toEqual({ from: bt.train_end, to: bt.test_end, forecasts: 53, data_mode: "live", persistence_better: [
      { scope: "hours 1–24", measure: "mean error, µg/m³", model: 20.9, persistence: 20.5 },
      { scope: "stations, day 1", measure: "F1, 24 h mean above 100", model: 0.76, persistence: 0.8 },
    ] });
    expect(publicForecast(run, [hour], "P-North", [day3]).backtest).toBeNull();
  });

  it("forecast says where it stops when the weather forecast runs out", () => {
    const short = { ...run, metrics: { ...run.metrics, forecast_hours: 72, weather_hours: 60 } };
    const f = publicForecast(short, [], "K-East");
    expect(f.weather_hours).toBe(60);
    expect(f.note).toBe("The forecast stops at hour 60 because the weather forecast does. Day 3 has under 18 hours of weather, so it has no daily chance.");
    expect(publicForecast(run, [], "K-East").note).toBeNull();
  });

  it("forecast says how many stations it covers, and which were left out and why", () => {
    const left = [{ station_id: "openaq-2", newest: "2026-10-12T05:00:00+00:00", reason: "no_reading_at_issue_hour" as const }];
    const f = publicForecast({ ...run, metrics: { ...run.metrics, stations_left_out: left } }, [], "K-East");
    expect(f.stations).toBe(1);
    expect(f.stations_left_out).toEqual(left);
    expect(f.stations_note).toBe(
      "1 more station had no PM10 reading at the issue hour (newest 3 hours earlier), so it has no forecast and the ward average leaves it out.");
    const old = publicForecast(run, [], "K-East");  // before the list was kept, a run's stations could include unforecast ones
    expect([old.stations, old.stations_left_out, old.stations_note]).toEqual([null, null, null]);
  });

  it("windows are per site and hour, without receptor names or people counts", () => {
    const w = publicWindows([{ site_id: "osm-way-1", ts: "2026-10-12T09:00:00.000Z", status: "avoid", exposed_people: 900, sensitive_hit: true,
      reason: "Plume reaches Marol Maternity Home" }], [{ id: "osm-way-1", name: "Metro Casting Yard", demo: false, source: "osm", lat: 19.1, lon: 72.8 }]);
    expect(w).toEqual([{ site_id: "osm-way-1", name: "Metro Casting Yard", source: "osm", demo: false, lat: 19.1, lon: 72.8,
      hours: [{ ts: "2026-10-12T09:00:00.000Z", status: "avoid" }] }]);
  });

  it("the public site page's window strip gets the hour and status only", () => {
    const rows = [{ site_id: "osm-way-1", ts: "2026-10-12T09:00:00.000Z", status: "avoid" as const, exposed_people: 900,
      sensitive_hit: true, reason: "Plume reaches Marol Maternity Home; homes for about 7,440 people" }];
    expect(publicHours(rows)).toEqual([{ ts: "2026-10-12T09:00:00.000Z", status: "avoid" }]);
  });

  it("dust scores keep the score, band and position only", () => {
    const s = publicScores([{ site_id: "A", name: "Metro", score: 71.4, band: "fair", parts: { trust: 20 }, notes: ["x"], demo: true,
      lat: 19.11, lon: 72.86 }]);
    expect(s).toEqual([{ site_id: "A", name: "Metro", score: 71, band: "fair", demo: true, lat: 19.11, lon: 72.86 }]);
  });

  it("the public map's sites carry nothing about receptors, people, notes or reports", () => {
    const row = { site_id: "osm-way-1", name: "Metro Casting Yard", score: 38.6, band: "poor", demo: false, lat: 19.1, lon: 72.8,
      notes: ["Its BMC monitor feed is not connected"], components: { reports: 5 }, reason: "Plume reaches Marol Maternity Home",
      exposed_people: 900, receptor: "Marol Maternity Home", reports: 3, note: "dry cutting", developer: "Acme" };
    const json = JSON.stringify(publicScores([row]));
    for (const leak of ["Marol", "900", "dry cutting", "notes", "components", "reports", "exposed", "note", "Acme"]) {
      expect(json).not.toContain(leak);
    }
    expect(JSON.parse(json)).toEqual([{ site_id: "osm-way-1", name: "Metro Casting Yard", score: 39, band: "poor", demo: false, lat: 19.1, lon: 72.8 }]);
  });

  it("is rate-limited per hour and is public", () => {
    expect(apiRateLimit(API_LIMIT - 1)).toBe("ok");
    expect(apiRateLimit(API_LIMIT)).toBe("too_many");
    expect(isPublicPath("/api/public/v1/forecast")).toBe(true);
    expect(isPublicPath("/map")).toBe(true);
    expect(isPublicPath("/s/A/board")).toBe(true);
    expect(isPublicPath("/mapx")).toBe(false);
    expect(isPublicPath("/api/run")).toBe(false);
  });
});
