import { describe, expect, it } from "vitest";
import { mistSchedule, planNotices, signSite, verifySite } from "../lib/plan";

describe("site-manager link", () => {
  it("verifies its own token and nothing else", () => {
    const t = signSite("A", "secret");
    expect(verifySite("A", t, "secret")).toBe(true);
    expect(verifySite("B", t, "secret")).toBe(false);
    expect(verifySite("A", t, "other-secret")).toBe(false);
    expect(verifySite("A", t.slice(0, -2) + "xx", "secret")).toBe(false);
    expect(verifySite("A", "", "secret")).toBe(false);
  });

  it("is URL-safe", () => {
    expect(signSite("A", "secret")).toMatch(/^[A-Za-z0-9_-]+$/);
  });
});

const h = (n: number) => new Date(Date.UTC(2026, 10, 12, n)).toISOString();
const row = (n: number, status: "go" | "caution" | "avoid") => ({ ts: h(n), status });

describe("misting schedule", () => {
  it("starts 90 minutes before each Avoid block and ends with it", () => {
    const s = mistSchedule([row(1, "go"), row(2, "avoid"), row(3, "avoid"), row(4, "go")]);
    expect(s).toEqual([{ from: new Date(Date.UTC(2026, 10, 12, 0, 30)).toISOString(), to: h(4) }]);
  });

  it("merges blocks whose misting would overlap", () => {
    const s = mistSchedule([row(2, "avoid"), row(3, "go"), row(4, "avoid"), row(8, "go"), row(9, "avoid")]);
    expect(s).toHaveLength(2);
    expect(s[0]).toEqual({ from: new Date(Date.UTC(2026, 10, 12, 0, 30)).toISOString(), to: h(5) });
    expect(s[1].to).toBe(h(10));
  });

  it("is empty when there is nothing to avoid", () => {
    expect(mistSchedule([row(1, "go"), row(2, "caution")])).toEqual([]);
  });
});

describe("the notices on the site manager's plan", () => {
  const DEMO = "Demo site for the DustTrace prototype, at an approximate position.";

  it("calls a real site a demo never, whatever the run's data", () => {
    for (const mode of ["live", "filled", "mixed", "synthetic"]) {
      expect(planNotices({ demo: false }, mode)).not.toContain(DEMO);
    }
    expect(planNotices({ demo: false }, "live")).toEqual([]);
  });

  it("calls a demo site a demo, even on live data", () => {
    expect(planNotices({ demo: true }, "live")).toEqual([DEMO]);
  });

  it("labels data that isn't live on its own, for real and demo sites alike", () => {
    expect(planNotices({ demo: false }, "filled")).toEqual([
      "The station feed is behind, so this forecast starts from real CPCB stations whose latest hours are filled from Copernicus CAMS. Filled hours are less accurate than measured ones."]);
    expect(planNotices({ demo: false }, "mixed")).toEqual([
      "This forecast uses partly synthetic station data or weather, so treat the plan as a demonstration."]);
    expect(planNotices({ demo: false }, "synthetic")).toEqual([
      "This forecast uses synthetic station data and weather, so treat the plan as a demonstration."]);
    expect(planNotices({ demo: true }, "mixed")).toEqual([DEMO,
      "This forecast uses partly synthetic station data or weather, so treat the plan as a demonstration."]);
  });
});
