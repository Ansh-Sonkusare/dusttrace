import type { PlumeRow, TrajectoryRow, WindowRow, WxRow } from "./queries";
import type { MapHour } from "@/components/DustMap";

const SPIKE_P = 0.4; // the engine's attribution.SPIKE_P: an hour under it counts toward no site's "upwind of"

/** Group plumes, windows, weather and the stations' back-trajectories by forecast hour for the map's time slider.
 *  A site is ringed in an hour when a line passes it then: the hours the ranking's "upwind of <station>" counts. */
export function buildMapHours(windows: WindowRow[], plumes: PlumeRow[], wx: WxRow[], lines: TrajectoryRow[] = []): MapHour[] {
  const byTs = new Map<string, MapHour>();
  for (const w of windows) {
    let h = byTs.get(w.ts);
    if (!h) { h = { ts: w.ts, wind: null, plumes: [], status: {}, paths: [], upwind: [], p: null }; byTs.set(w.ts, h); }
    h.status[w.site_id] = w.status;
  }
  for (const p of plumes) {
    const h = byTs.get(p.ts);
    if (h && p.geojson) h.plumes.push({ site_id: p.site_id, geometry: JSON.parse(p.geojson), max_conc: p.max_conc });
  }
  for (const x of wx) {
    const h = byTs.get(x.ts);
    if (h) h.wind = { speed: x.wind_speed, dir: x.wind_dir, blh: x.blh };
  }
  for (const l of lines) {
    const h = byTs.get(l.ts);
    if (!h) continue;
    h.p = l.p_exceed;
    h.paths.push({ station_id: l.station_id, geometry: JSON.parse(l.geojson), counted: l.p_exceed >= SPIKE_P });
    for (const s of l.sites) if (!h.upwind.includes(s.site_id)) h.upwind.push(s.site_id);
  }
  return [...byTs.values()].sort((a, b) => a.ts.localeCompare(b.ts));
}

/** "Chakala-Andheri East, Mumbai - IITM" -> "Chakala-Andheri East" for a map label. */
export const stationShort = (name: string) => name.split(", Mumbai")[0];

/** Collapse consecutive hours with the same status into spans. */
export function spans(rows: WindowRow[]) {
  const out: { status: WindowRow["status"]; from: string; to: string; rows: WindowRow[] }[] = [];
  for (const r of rows) {
    const last = out[out.length - 1];
    if (last && last.status === r.status && new Date(r.ts).getTime() - new Date(last.to).getTime() <= 3600_000) {
      last.to = r.ts; last.rows.push(r);
    } else out.push({ status: r.status, from: r.ts, to: r.ts, rows: [r] });
  }
  return out;
}
