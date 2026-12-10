// Run log (issue #99): what each hourly run did, step by step, from what the run left in the database. Pure, unit-tested.
import { hhmm } from "./format";

export interface RunLogRow {
  id: number; created_at: string; issued_at: string; data_mode: string;
  stations: number; newest_real: string | null; filled_hours: number; weather_hours: number; forecast_hours: number;
  mae_model: number | null; mae_persistence: number | null; scores: number; alerts: number; opened: number;
  reports_in: number; checked: number; drops: number;
  changes: { case_id: number; site_id: string; site_name: string; state: string; reason: string | null }[];
  phones: { title: string; channel: string; ok: boolean }[];
  notes: { case_id: number; headline: string }[];
}
// done: the step did something; quiet: nothing to do this hour; warn: something to look at.
export type Tone = "done" | "quiet" | "warn";
export interface Step { key: string; label: string; detail: string; tone: Tone }

const n = (k: number, one: string, many = `${one}s`) => `${k} ${k === 1 ? one : many}`;

export function runSteps(r: RunLogRow): Step[] {
  const lagH = r.newest_real ? Math.round((Date.parse(r.created_at) - Date.parse(r.newest_real)) / 3600_000) : null;
  const readings = r.newest_real
    ? `${n(r.stations, "station")}; newest real reading ${hhmm(r.newest_real)} IST, ${lagH} h before the run`
      + (r.filled_hours ? `; ${r.filled_hours} h filled from CAMS` : "")
    : `${n(r.stations, "station")}; no real reading yet`;
  const failed = r.phones.filter((p) => !p.ok).length;
  const sent = r.phones.length - failed;
  const mae = r.mae_model !== null && r.mae_persistence !== null
    ? `; typical error ${Math.round(r.mae_model)} µg/m³, against ${Math.round(r.mae_persistence)} for “same as now”` : "";
  const changed = r.changes.length;
  return [
    { key: "readings", label: "Air readings in", detail: readings, tone: r.newest_real && (lagH ?? 99) <= 12 ? "done" : "warn" },
    { key: "weather", label: "Weather in", detail: `${r.weather_hours} h of wind, rain and humidity`, tone: r.weather_hours ? "done" : "warn" },
    { key: "forecast", label: "Forecast and plumes", detail: `${r.forecast_hours} h ahead${mae}`, tone: r.forecast_hours ? "done" : "warn" },
    { key: "scores", label: "Dust Scores", detail: `${n(r.scores, "site")} scored`, tone: r.scores ? "done" : "quiet" },
    { key: "reports", label: "Resident reports", detail: r.reports_in ? `${n(r.reports_in, "new report")} picked up` : "No new reports", tone: r.reports_in ? "done" : "quiet" },
    { key: "cases", label: "Cases", detail: r.opened || changed
        ? [r.opened ? `${r.opened} opened` : "", changed ? `${n(changed, "case")} changed state` : ""].filter(Boolean).join("; ")
        : "No case changed", tone: r.opened || changed ? "done" : "quiet" },
    { key: "alerts", label: "Alerts", detail: `${r.alerts} raised; ` + (r.phones.length
        ? `${sent} sent to phones${failed ? `, ${failed} failed (retried next run)` : ""}` : "none new for phones"),
      tone: failed ? "warn" : r.phones.length ? "done" : "quiet" },
    { key: "notes", label: "AI case notes", detail: r.notes.length ? `${n(r.notes.length, "note")} written` : "None needed: no case's decision changed", tone: r.notes.length ? "done" : "quiet" },
    { key: "checks", label: "Did the fixes work?", detail: r.checked ? `${n(r.checked, "fix", "fixes")} checked; ${r.drops} showed a drop` : "Nothing due for a check", tone: r.checked ? "done" : "quiet" },
  ];
}
