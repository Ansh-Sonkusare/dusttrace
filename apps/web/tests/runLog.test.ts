import { describe, expect, it } from "vitest";
import { runSteps, type RunLogRow } from "../lib/runLog";

const run: RunLogRow = {
  id: 585, created_at: "2026-12-10T17:04:43Z", issued_at: "2026-12-10T14:00:00Z", data_mode: "live", stations: 9,
  newest_real: "2026-12-10T14:00:00Z", filled_hours: 0, weather_hours: 72, forecast_hours: 72, mae_model: 22.24,
  mae_persistence: 30.78, scores: 19, alerts: 20, opened: 0, reports_in: 1, checked: 1, drops: 0,
  changes: [{ case_id: 176, site_id: "D", site_name: "Debris yard", state: "VERIFYING", reason: "r" }],
  phones: [{ title: "Spike at B", channel: "telegram", ok: true }, { title: "Spike at C", channel: "ntfy:x", ok: false }],
  notes: [{ case_id: 176, headline: "h" }],
};
const step = (r: RunLogRow, key: string) => runSteps(r).find((s) => s.key === key)!;

describe("run log steps (issue #99)", () => {
  it("lists every step of the hourly run in order", () => {
    expect(runSteps(run).map((s) => s.key)).toEqual(["readings", "weather", "forecast", "scores", "reports", "cases", "alerts", "notes", "checks"]);
  });
  it("says how fresh the real readings were, and how much CAMS filled", () => {
    expect(step(run, "readings").detail).toBe("9 stations; newest real reading 19:30 IST, 3 h before the run");
    expect(step({ ...run, filled_hours: 4, stations: 1 }, "readings").detail).toContain("1 station;");
    expect(step({ ...run, filled_hours: 4 }, "readings").detail).toContain("4 h filled from CAMS");
    expect(step({ ...run, newest_real: null }, "readings").tone).toBe("warn");
  });
  it("compares the forecast's error with assuming tomorrow is like now", () => {
    expect(step(run, "forecast").detail).toBe("72 h ahead; typical error 22 µg/m³, against 31 for “same as now”");
  });
  it("counts resident reports picked up, case changes, alerts sent and failed, AI notes and fix checks", () => {
    expect(step(run, "reports")).toMatchObject({ detail: "1 new report picked up", tone: "done" });
    expect(step(run, "cases").detail).toBe("1 case changed state");
    expect(step(run, "alerts")).toMatchObject({ detail: "20 raised; 1 sent to phones, 1 failed (retried next run)", tone: "warn" });
    expect(step(run, "notes").detail).toBe("1 note written");
    expect(step(run, "checks").detail).toBe("1 fix checked; 0 showed a drop");
  });
  it("calls a quiet step quiet, not failed", () => {
    const q = { ...run, reports_in: 0, changes: [], opened: 0, phones: [], notes: [], checked: 0, drops: 0 };
    expect(step(q, "reports")).toMatchObject({ detail: "No new reports", tone: "quiet" });
    expect(step(q, "cases").detail).toBe("No case changed");
    expect(step(q, "alerts").detail).toBe("20 raised; none new for phones");
    expect(step(q, "notes").detail).toBe("None needed: no case's decision changed");
    expect(step(q, "checks").tone).toBe("quiet");
  });
});
