// PM10 shown beside a site's Dust Score (PRD F8): the air at the nearest real monitoring station, never
// the site's own reading. Measured when the station reported; model-filled (CAMS corrected to the
// station, issue #28) when its feed is down and the latest run filled it. Pure, so it's unit-tested.

export const RECENT_HOURS = 6; // the engine's rule for a fresh station (pipeline.FRESH_HOURS)

export interface StationPmRow {
  station: string; metres: number;
  measured_ts: string | null; measured_pm10: number | null;
  filled_ts: string | null; filled_pm10: number | null;
}

// `nearest`: false when nearer real stations had nothing recent and were passed over.
export type StationPm =
  | { station: string; km: number; nearest: boolean; recent: true; ts: string; pm10: number; kind: "measured" | "filled" }
  | { station: string; km: number; nearest: true; recent: false; last_ts: string | null; last_pm10: number | null };

const km = (metres: number) => Math.round(metres / 100) / 10;

function latest(r: StationPmRow) {
  const m = r.measured_ts && r.measured_pm10 != null ? { ts: r.measured_ts, pm10: r.measured_pm10, kind: "measured" as const } : null;
  const f = r.filled_ts && r.filled_pm10 != null ? { ts: r.filled_ts, pm10: r.filled_pm10, kind: "filled" as const } : null;
  return m && (!f || Date.parse(m.ts) >= Date.parse(f.ts)) ? m : f;
}

// `rows`: real stations nearest first. The nearest one with a value from the last RECENT_HOURS hours;
// otherwise the nearest station, with its last measured value.
export function stationPm(rows: StationPmRow[], now: Date): StationPm | null {
  for (const [i, r] of rows.entries()) {
    const v = latest(r);
    if (v && now.getTime() - Date.parse(v.ts) <= RECENT_HOURS * 3600_000) {
      return { station: r.station, km: km(r.metres), nearest: i === 0, recent: true, ts: v.ts, pm10: Math.round(v.pm10), kind: v.kind };
    }
  }
  const r = rows[0];
  if (!r) return null;
  return { station: r.station, km: km(r.metres), nearest: true, recent: false, last_ts: r.measured_ts,
           last_pm10: r.measured_pm10 == null ? null : Math.round(r.measured_pm10) };
}
