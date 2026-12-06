// Where a site came from and what DustTrace knows about its monitor. Pure, so it's unit-tested.

import type { Parsed } from "./officer";

const SOURCES: Record<string, string> = { osm: "OpenStreetMap", satellite: "Satellite, confirmed", citizen: "Residents, confirmed" };

export function sourceLabel(s: { demo: boolean; source?: string | null }): string | null {
  if (s.demo) return "Demo";
  return SOURCES[s.source ?? ""] ?? null;
}

const MONITOR: Record<string, string> = {
  not_connected: "Monitor feed not connected",
  none: "No monitor",
  trusted: "Monitor trusted",
  untrusted: "Monitor not trusted",
};

export const monitorLabel = (status: string) => MONITOR[status] ?? "Monitor status unknown";

export type Verdict = "confirmed" | "rejected";

// A satellite candidate, or a place residents reported (by one of its report ids), confirmed or rejected.
export function parseCandidateVerdict(form: FormData): Parsed<{ id: number; verdict: Verdict }> {
  const raw = String(form.get("id") ?? "");
  const id = Number(raw);
  const verdict = String(form.get("verdict") ?? "");
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(id)) return { ok: false, error: "Unknown candidate." };
  if (verdict !== "confirmed" && verdict !== "rejected") return { ok: false, error: "Confirm or reject." };
  return { ok: true, value: { id, verdict } };
}

// A confirmed patch of new bare ground becomes a real site. Most fresh clearings are excavation;
// an officer can correct the activity later.
export function candidateSite(c: { id: number; lat: number; lon: number; area_m2: number }) {
  return {
    id: `sat-${c.id}`,
    name: `Construction site (satellite, ${c.lat.toFixed(4)}, ${c.lon.toFixed(4)})`,
    activity: "excavation",
    lat: c.lat,
    lon: c.lon,
    area_m2: Math.round(c.area_m2),
  };
}

// A place residents reported, once an officer confirms it, becomes a real site at the middle of its
// reports. Its public name says what it is near (a mapped school or hospital), never where residents stood.
// Its size isn't known, so it keeps the default planning area; an officer can correct both.
// A site is public, so a place residents reported sits on a grid of about 200 m (0.002°) rather than at their
// average position, which for one report is where that resident stood.
const GRID_DEG = 0.002;
const snap = (v: number) => Math.round(Math.round(v / GRID_DEG) * GRID_DEG * 1e6) / 1e6;

export function placeSite(place: { ids: number[]; lat: number; lon: number }, near: string | null) {
  const first = Math.min(...place.ids);
  return {
    id: `rep-${first}`,
    name: near ? `Construction site reported by residents near ${near}` : `Construction site reported by residents (place ${first})`,
    activity: "excavation",
    lat: snap(place.lat),
    lon: snap(place.lon),
  };
}

// Demo sites have one-letter codes worth showing; real sites (osm-…, sat-…) go by their name.
export const siteLabel = (id: string, name: string) => (id.length <= 3 ? `${id} · ${name}` : name);
export const mapCode = (id: string) => (id.length <= 3 ? id : "");

// The honesty notice on a site's public page and board: a demo site is always labelled; a real site only when
// the run's stations were partly or wholly synthetic. Real stations with model-filled hours are labelled at the
// reading itself.
export function publicNotice(site: { demo: boolean }, dataMode: string | undefined): string | null {
  if (site.demo) return "Demo site for the DustTrace prototype. The score uses simulated monitor data and is not an official rating.";
  if (dataMode === "mixed" || dataMode === "synthetic") return "This run's forecast uses synthetic station data, so the score is not an official rating.";
  return null;
}
