// Site-manager plan (PRD F7): a signed per-site link and the misting schedule. Pure, unit-tested.
import { createHmac, timingSafeEqual } from "node:crypto";
import type { Parsed } from "./officer";

export function signSite(siteId: string, secret: string): string {
  return createHmac("sha256", secret).update(`plan:${siteId}`).digest("base64url").slice(0, 32);
}

export function verifySite(siteId: string, token: string, secret: string): boolean {
  const want = Buffer.from(signSite(siteId, secret));
  const got = Buffer.from(token ?? "");
  return got.length === want.length && timingSafeEqual(got, want);
}

const HOUR = 3600_000;
const LEAD = 90 * 60_000;

// Misting runs from 90 minutes before each Avoid block to its end (D2). Blocks whose misting would
// overlap or touch become one run, so the cannon isn't switched off for a few minutes in between.
export function mistSchedule(rows: { ts: string; status: string }[]): { from: string; to: string }[] {
  const avoid = rows.filter((r) => r.status === "avoid").map((r) => new Date(r.ts).getTime()).sort((a, b) => a - b);
  const out: { from: number; to: number }[] = [];
  for (const t of avoid) {
    const from = t - LEAD, to = t + HOUR;
    const last = out[out.length - 1];
    if (last && from <= last.to) last.to = Math.max(last.to, to);
    else out.push({ from, to });
  }
  return out.map((s) => ({ from: new Date(s.from).toISOString(), to: new Date(s.to).toISOString() }));
}

// The signing secret. Production needs PLAN_SECRET; without it, plan links are off.
export function planSecret(): string | null {
  return process.env.PLAN_SECRET ?? (process.env.NODE_ENV === "production" ? null : "dev-only-plan-secret");
}

const DATA_NOTICE: Record<string, string> = {
  filled: "The station feed is behind, so this forecast starts from real CPCB stations whose latest hours are filled from Copernicus CAMS. "
    + "Filled hours are less accurate than measured ones.",
  mixed: "This forecast uses partly synthetic station data or weather, so treat the plan as a demonstration.",
  synthetic: "This forecast uses synthetic station data and weather, so treat the plan as a demonstration.",
};

// The plan's honesty notices: "demo" only for a demo site (sites.demo), and the run's data, when it isn't live, on its own.
export function planNotices(site: { demo: boolean }, dataMode: string): string[] {
  return [...(site.demo ? ["Demo site for the DustTrace prototype, at an approximate position."] : []),
          ...(DATA_NOTICE[dataMode] ? [DATA_NOTICE[dataMode]] : [])];
}

// What the agent asked of the site (issue #101): the final actions on the site's open case that are the site
// manager's to do. Waiting ones first, soonest due first (no time last); the ones the site marked done after.
export interface SiteAsk { id: number; action: string; rule: string; reason: string; route: string; phase: string; at: string | null; done_at: string | null }
export function askedOfSite<T extends SiteAsk>(actions: T[]): T[] {
  const mine = actions.filter((a) => a.route === "site" && a.phase === "final");
  const due = (a: T) => (a.at ? Date.parse(a.at) : Infinity);
  return [...mine.filter((a) => !a.done_at).sort((a, b) => due(a) - due(b) || a.id - b.id),
          ...mine.filter((a) => a.done_at).sort((a, b) => a.id - b.id)];
}

export function parseSiteDone(form: FormData): Parsed<{ siteId: string; token: string; actionId: number }> {
  const siteId = String(form.get("site_id") ?? "");
  const token = String(form.get("t") ?? "");
  const raw = String(form.get("action_id") ?? "");
  const actionId = Number(raw);
  if (!siteId || !token || !/^\d{1,15}$/.test(raw) || !Number.isSafeInteger(actionId)) return { ok: false, error: "Unknown request." };
  return { ok: true, value: { siteId, token, actionId } };
}
