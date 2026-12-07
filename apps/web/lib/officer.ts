// Officer app helpers: visiting order and the outcome form. Pure, so they're unit-tested.

import { hhmm } from "./format";

export interface Point { lat: number; lon: number }

export const metres = (a: Point, b: Point) => {
  const dy = (a.lat - b.lat) * 111_320;
  const dx = (a.lon - b.lon) * 111_320 * Math.cos((a.lat * Math.PI) / 180);
  return Math.hypot(dx, dy);
};

// Nearest-neighbour route from the ward office: good enough for a handful of sites a day.
export function routeOrder<T extends Point>(start: Point, sites: T[]): T[] {
  const left = [...sites];
  const out: T[] = [];
  let at = start;
  while (left.length) {
    let best = 0;
    for (let i = 1; i < left.length; i++) if (metres(at, left[i]) < metres(at, left[best])) best = i;
    at = left[best];
    out.push(...left.splice(best, 1));
  }
  return out;
}

// Today's visits: sites with something to look at. A Dust Score below 40 always earns a visit; one at 80
// or above drops routine visits, so only an officer action the agent opened brings an officer there.
export function dueForVisit<T extends { site_id: string; score: number; incentive: "top" | "fewer_visits" | null }>(
  ranking: T[], openActionSites: string[]): T[] {
  return ranking.filter((r) => openActionSites.includes(r.site_id) || r.incentive === "top"
    || (r.incentive !== "fewer_visits" && r.score >= 5));
}

// Today's stops: the sites due for a visit, in route order from the start.
export function dueStops<T extends Point & { site_id: string; score: number; incentive: "top" | "fewer_visits" | null }>(
  start: Point, ranking: T[], asked: { site_id: string }[]): T[] {
  return routeOrder(start, dueForVisit(ranking, asked.map((t) => t.site_id)));
}

// A stop on the officer's day. `detail` is ward-office data (rank, points, reasons, open asks): it is never kept on
// the phone for use with no signal.
export interface StopDetail { rank: number; score: number; reasons: string[]; open: string[] }
export interface Stop extends Point { site_id: string; label: string; demo: boolean; detail: StopDetail | null }

// What the phone keeps for no signal, where anyone holding it can open it without the password (HTTP Basic has no
// logout): only what is public about each stop, its name and position (as on /s and the public API), in route order.
export const offlineStop = (s: Stop): Stop => ({ site_id: s.site_id, label: s.label, lat: s.lat, lon: s.lon, demo: s.demo, detail: null });

// Whether to try sending what waits on the phone. The browser's online flag says whether the device has a network,
// and on a phone with no signal it saves a request bound to fail. A console served from this machine (the offline
// demo: a laptop with Wi-Fi off, where the flag reads false) answers all the same.
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);
export const canSend = (online: boolean, hostname: string) => online || LOOPBACK.has(hostname);

export const OUTCOMES = {
  violation: "Violation confirmed",
  compliant: "Compliant",
  closed: "Site closed or no work",
  no_access: "Could not get in",
} as const;
export type Outcome = keyof typeof OUTCOMES;

export type Parsed<T> = { ok: true; value: T } | { ok: false; error: string };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const LATE_DAYS = 30;          // outcomes older than this no longer count toward priority anyway
const AHEAD_MS = 5 * 60_000;          // a phone clock a few minutes fast
const day = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" });

// An outcome as the phone sends it, maybe days after the tap. Its id was made on the phone, so a resend is stored
// once. It keeps the time of the tap from 30 days ago to 5 minutes ahead; outside that the phone's clock is wrong,
// and the outcome is refused with the reason rather than filed at another time.
export function parseOutcome(form: FormData, now = new Date()): Parsed<{ client_id: string; site_id: string; outcome: Outcome; note: string; at: string }> {
  const client_id = String(form.get("client_id") ?? "").trim().toLowerCase();
  const site_id = String(form.get("site_id") ?? "").trim();
  const outcome = String(form.get("outcome") ?? "");
  const note = String(form.get("note") ?? "").trim().slice(0, 1000);
  if (!UUID.test(client_id)) return { ok: false, error: "This outcome has no id. Reload the page and log it again." };
  if (!/^[A-Za-z0-9_-]{1,40}$/.test(site_id)) return { ok: false, error: "Pick a site." };
  if (!(outcome in OUTCOMES)) return { ok: false, error: "Pick an outcome." };
  const tapped = Date.parse(String(form.get("at") ?? ""));
  if (!Number.isFinite(tapped)) return { ok: false, error: "This outcome has no time. Log it again." };
  const dated = `This outcome is dated ${day.format(tapped)}, ${hhmm(new Date(tapped).toISOString())} IST`;
  const fix = "Check the phone's date and time, then log it again.";
  if (tapped < now.getTime() - LATE_DAYS * 86_400_000) return { ok: false, error: `${dated}, more than ${LATE_DAYS} days ago. ${fix}` };
  if (tapped > now.getTime() + AHEAD_MS) return { ok: false, error: `${dated}, later than now. ${fix}` };
  return { ok: true, value: { client_id, site_id, outcome: outcome as Outcome, note, at: new Date(tapped).toISOString() } };
}
