import { describe, expect, it } from "vitest";
import { RECENT_HOURS, stationPm } from "../lib/stationPm";

const now = new Date("2026-11-23T08:30:00Z");
const hoursAgo = (h: number) => new Date(now.getTime() - h * 3600_000).toISOString();
const station = (name: string, metres: number, o: Partial<Record<"measured_ts" | "filled_ts", string | null> & Record<"measured_pm10" | "filled_pm10", number | null>> = {}) => ({
  station: name, metres, measured_ts: null, measured_pm10: null, filled_ts: null, filled_pm10: null, ...o,
});

describe("PM10 from the nearest real station", () => {
  it("shows the nearest station's measured value with its distance and time", () => {
    const p = stationPm([station("Chakala", 1437, { measured_ts: hoursAgo(1), measured_pm10: 61.6 })], now);
    expect(p).toEqual({ station: "Chakala", km: 1.4, nearest: true, recent: true, ts: hoursAgo(1), pm10: 62, kind: "measured" });
  });

  it("says when the value is model-filled because the feed is down", () => {
    const p = stationPm([station("Chakala", 900, { measured_ts: hoursAgo(80), measured_pm10: 88, filled_ts: hoursAgo(1), filled_pm10: 74.2 })], now);
    expect(p).toMatchObject({ station: "Chakala", recent: true, ts: hoursAgo(1), pm10: 74, kind: "filled" });
  });

  it("prefers a measured value over a filled one for the same hour", () => {
    const p = stationPm([station("Powai", 2000, { measured_ts: hoursAgo(2), measured_pm10: 50, filled_ts: hoursAgo(2), filled_pm10: 70 })], now);
    expect(p).toMatchObject({ kind: "measured", pm10: 50 });
  });

  it("skips a nearer station with nothing recent for the nearest one that has a value", () => {
    const p = stationPm([
      station("Near but silent", 500, { measured_ts: hoursAgo(24 * 40), measured_pm10: 90 }),
      station("Further", 3100, { measured_ts: hoursAgo(2), measured_pm10: 40 }),
    ], now);
    expect(p).toMatchObject({ station: "Further", km: 3.1, nearest: false, recent: true, pm10: 40 });
  });

  it(`says so when no station has a value from the last ${RECENT_HOURS} hours, with the nearest one's last reading`, () => {
    const p = stationPm([
      station("Chakala", 1437, { measured_ts: hoursAgo(RECENT_HOURS + 1), measured_pm10: 88.4, filled_ts: hoursAgo(RECENT_HOURS + 1), filled_pm10: 70 }),
      station("Powai", 4000, { measured_ts: hoursAgo(50), measured_pm10: 30 }),
    ], now);
    expect(p).toEqual({ station: "Chakala", km: 1.4, nearest: true, recent: false, last_ts: hoursAgo(RECENT_HOURS + 1), last_pm10: 88 });
  });

  it("has nothing to show without a real station", () => {
    expect(stationPm([], now)).toBeNull();
  });
});
