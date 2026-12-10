// Cases (PRD F12): the officer's answer to a photo request, and which fix works for which cause. Pure, unit-tested.
import type { Parsed } from "./officer";
import { siteLabel } from "./sites";
import { ACTION_LABEL, CAUSE_LABEL, caseId, ROUTE_LABEL, STATE_LABEL, STATUS_WORD } from "./format";

export const PHOTO_REPLY = {
  problem: "Received: shows a dust problem",
  in_order: "Received: site in order",
  not_received: "Not received",
} as const;
export type PhotoReply = keyof typeof PHOTO_REPLY;

export function parsePhotoReply(form: FormData): Parsed<{ id: number; reply: PhotoReply }> {
  const raw = String(form.get("id") ?? "");
  const id = Number(raw);
  const reply = String(form.get("reply") ?? "");
  if (!/^\d{1,15}$/.test(raw) || !Number.isSafeInteger(id)) return { ok: false, error: "Unknown request." };
  if (!(reply in PHOTO_REPLY)) return { ok: false, error: "Say whether the photo came, and what it shows." };
  return { ok: true, value: { id, reply: reply as PhotoReply } };
}

// A reply answers only a photo request the agent made in its final actions that is still waiting, and only once.
// Returns why not, or null.
export function canAnswerPhoto(a: { action: string; phase: string; status: string; replied: boolean } | undefined): string | null {
  if (!a || a.action !== "REQUEST_SITE_PHOTO" || a.phase !== "final") return "That is not a photo request.";
  if (a.status !== "requested" || a.replied) return "This request was already answered, or it has expired.";
  return null;
}

// The dust-cutting actions the agent checks (engine: pipeline.VERIFY_ACTIONS), in the playbook's order.
export const FIX_ACTIONS = ["ISSUE_SAFE_WORK_WINDOW", "SCHEDULE_MIST", "PRE_WET_SITE", "TRIGGER_MIST_NOW", "PAUSE_DUSTY_TASK",
  "ORDER_COVER_DEBRIS", "ORDER_WHEEL_WASH"];

// One fix the agent sent, the top cause of its case (when checked, else now) and its check's verdict, if any.
export interface FixRow { action: string; cause: string | null; verdict: "drop" | "no_drop" | "insufficient" | null; change_pct: number | null }
// sent: fixes sent; n: checks with a verdict, behind `mean` (average change in PM10, %); unmeasured: checks without
// enough readings for a verdict, left out of the average.
export interface FixCell { n: number; mean: number | null; unmeasured: number; sent: number }
export interface FixTable { causes: string[]; rows: { action: string; all: FixCell; byCause: Record<string, FixCell> }[] }

function cell(rows: FixRow[]): FixCell {
  const settled = rows.filter((r) => (r.verdict === "drop" || r.verdict === "no_drop") && r.change_pct !== null);
  const mean = settled.length ? Math.round((settled.reduce((s, r) => s + r.change_pct!, 0) / settled.length) * 10) / 10 : null;
  return { n: settled.length, mean, unmeasured: rows.filter((r) => r.verdict === "insufficient").length, sent: rows.length };
}

export function fixTable(rows: FixRow[]): FixTable {
  const causeOf = (r: FixRow) => r.cause ?? "unknown";
  const count = new Map<string, number>();
  rows.forEach((r) => count.set(causeOf(r), (count.get(causeOf(r)) ?? 0) + 1));
  const causes = [...count.keys()].sort((a, b) => count.get(b)! - count.get(a)! || a.localeCompare(b));
  const actions = FIX_ACTIONS.filter((a) => rows.some((r) => r.action === a));
  return {
    causes,
    rows: actions.map((action) => {
      const mine = rows.filter((r) => r.action === action);
      return { action, all: cell(mine), byCause: Object.fromEntries(causes.map((c) => [c, cell(mine.filter((r) => causeOf(r) === c))])) };
    }),
  };
}

// How the Cases page names a case's site, in its heading and its fix checks: the demo sites A–F carry the "Demo" tag
// that Sites and Inspect today show.
export const caseSite = (c: { site_id: string; site_name: string; demo: boolean }) =>
  ({ label: siteLabel(c.site_id, c.site_name), tag: c.demo ? "Demo" : null });

// Claude's note on a case (issue #93), in reading order; the headline is shown on its own.
export interface Explanation { headline: string; what_happened: string; likely_cause: string; done_so_far: string; needs_you: string }
const PARTS: [keyof Explanation, string][] = [
  ["what_happened", "What happened"], ["likely_cause", "Likely cause"], ["done_so_far", "Done so far"], ["needs_you", "Needs you"],
];
export function explanationParts(e: Explanation | null): [string, string][] {
  if (!e) return [];
  return PARTS.filter(([k]) => e[k]?.trim()).map(([k, label]) => [label, e[k]]);
}

// Search on Cases (issue #98): one lower-case text per case, holding what the page shows about it, so a query finds
// a case by number (DT-KE-0176 or 176), site, Demo, state, trigger, rule, action, likely cause or the AI note.
export interface SearchableCase {
  id: number; site_id: string; site_name: string; demo: boolean; ward_id: string; state: string; triggers: string[];
  signals: string[]; hypotheses: [string, number][]; what_changed: string | null; stop_reason: string | null;
  actions: { action: string; rule: string; route: string; status: string }[];
  explanation: { text: Explanation } | null;
}
export function caseHaystack(c: SearchableCase): string {
  const words = (t: string) => t.replaceAll("_", " ");
  return [
    caseId(c.id, c.ward_id), String(c.id), c.site_id, c.site_name, siteLabel(c.site_id, c.site_name), c.demo ? "demo" : "",
    words(c.state), STATE_LABEL[c.state] ?? "", ...c.triggers.flatMap((t) => [words(t), triggerLabel(t)]), ...c.signals.map(words),
    ...c.hypotheses.flatMap(([k]) => [words(k), CAUSE_LABEL[k] ?? ""]),
    ...c.actions.flatMap((a) => [a.rule, words(a.action), ACTION_LABEL[a.action] ?? "",
      ROUTE_LABEL[a.route as keyof typeof ROUTE_LABEL] ?? "", STATUS_WORD[a.status] ?? a.status]),
    c.what_changed ?? "", c.stop_reason ?? "", ...(c.explanation ? Object.values(c.explanation.text) : []),
  ].join("\n").toLowerCase();
}
export const searchWords = (q: string) => q.toLowerCase().split(/\s+/).filter(Boolean);
// Every word must appear; no words matches every case.
export const matchesQuery = (haystack: string, words: string[]) => words.every((w) => haystack.includes(w));

// Triggers in plain words, for the pills on Cases and for search.
export const TRIGGER_LABEL: Record<string, string> = {
  forecast_spike: "Forecast spike", receptor_downwind: "School or hospital downwind", site_exceedance: "Site monitor high",
  sensor_audit: "Monitor under audit", unsensored_site: "No monitor", repeat_exceedance: "Repeat exceedances",
  citizen_report: "Resident report", node_at_school_or_hospital: "Node at a school or hospital",
  satellite_find: "Satellite: new bare ground", dry_windy: "Dry and windy", evidence_overdue: "Evidence overdue",
};
export const triggerLabel = (t: string) => TRIGGER_LABEL[t] ?? (t.charAt(0).toUpperCase() + t.slice(1)).replaceAll("_", " ");

// What waits on an officer (a decision, or a photo request to answer) comes first; the rest is the record.
export function splitActions<T extends { status: string }>(actions: T[]): { decide: T[]; done: T[] } {
  const waiting = (a: T) => a.status === "proposed" || a.status === "requested";
  return { decide: actions.filter(waiting), done: actions.filter((a) => !waiting(a)) };
}
