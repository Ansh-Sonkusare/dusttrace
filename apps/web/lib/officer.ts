// Officer app helpers: visiting order and the outcome form. Pure, so they're unit-tested.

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

export const VISIT_SCORE = 5;

// Today's stops: sites scoring 5 points or more, and any whose open case waits on the officer, in route order.
export function dueStops<T extends Point & { site_id: string; score: number }>(start: Point, ranking: T[], asked: { site_id: string }[]): T[] {
  return routeOrder(start, ranking.filter((r) => r.score >= VISIT_SCORE || asked.some((t) => t.site_id === r.site_id)));
}

export const OUTCOMES = {
  violation: "Violation confirmed",
  compliant: "Compliant",
  closed: "Site closed or no work",
  no_access: "Could not get in",
} as const;
export type Outcome = keyof typeof OUTCOMES;

export type Parsed<T> = { ok: true; value: T } | { ok: false; error: string };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const LATE_DAYS = 7;

// An outcome as the phone sends it, maybe hours after the tap. Its id was made on the phone, so a resend is
// stored once. The time of the tap is kept when it falls in the last 7 days; otherwise the server's time is used.
export function parseOutcome(form: FormData, now = new Date()): Parsed<{ client_id: string; site_id: string; outcome: Outcome; note: string; at: string }> {
  const client_id = String(form.get("client_id") ?? "").trim().toLowerCase();
  const site_id = String(form.get("site_id") ?? "").trim();
  const outcome = String(form.get("outcome") ?? "");
  const note = String(form.get("note") ?? "").trim().slice(0, 1000);
  if (!UUID.test(client_id)) return { ok: false, error: "This outcome has no id. Reload the page and log it again." };
  if (!/^[A-Za-z0-9_-]{1,40}$/.test(site_id)) return { ok: false, error: "Pick a site." };
  if (!(outcome in OUTCOMES)) return { ok: false, error: "Pick an outcome." };
  const tapped = Date.parse(String(form.get("at") ?? ""));
  const fresh = tapped <= now.getTime() && tapped > now.getTime() - LATE_DAYS * 86_400_000;
  return { ok: true, value: { client_id, site_id, outcome: outcome as Outcome, note, at: new Date(fresh ? tapped : now.getTime()).toISOString() } };
}
