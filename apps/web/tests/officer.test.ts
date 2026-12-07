import { describe, expect, it } from "vitest";
import { canSend, dueForVisit, dueStops, offlineStop, routeOrder, parseOutcome } from "../lib/officer";

describe("route order", () => {
  it("visits the nearest site first, then the nearest from there", () => {
    const start = { lat: 19.11, lon: 72.86 };
    const sites = [
      { id: "far", lat: 19.14, lon: 72.9 },
      { id: "near", lat: 19.111, lon: 72.861 },
      { id: "mid", lat: 19.12, lon: 72.87 },
    ];
    expect(routeOrder(start, sites).map((s) => s.id)).toEqual(["near", "mid", "far"]);
  });

  it("handles an empty list", () => {
    expect(routeOrder({ lat: 0, lon: 0 }, [])).toEqual([]);
  });
});

describe("today's visits", () => {
  const row = (site_id: string, score: number, incentive: "top" | "fewer_visits" | null = null) => ({ site_id, score, incentive });

  it("visits sites with 5 or more priority points, or an officer action open", () => {
    const due = dueForVisit([row("busy", 30), row("quiet", 2), row("asked", 0)], ["asked"]);
    expect(due.map((r) => r.site_id)).toEqual(["busy", "asked"]);
  });

  it("always visits a site whose Dust Score is below 40", () => {
    expect(dueForVisit([row("poor", 0, "top")], []).map((r) => r.site_id)).toEqual(["poor"]);
  });

  it("drops routine visits to a site at 80 or above unless an officer action is open", () => {
    expect(dueForVisit([row("good", 30, "fewer_visits")], [])).toEqual([]);
    expect(dueForVisit([row("good", 30, "fewer_visits")], ["good"]).map((r) => r.site_id)).toEqual(["good"]);
  });
});

describe("today's stops", () => {
  const start = { lat: 19.11, lon: 72.86 };
  const site = (site_id: string, score: number, lat: number, lon: number, incentive: "top" | "fewer_visits" | null = null) =>
    ({ site_id, score, lat, lon, incentive });

  it("keeps sites scoring 5 points or more and those an open case asks the officer to see, in route order", () => {
    const ranking = [site("high-far", 40, 19.14, 72.9), site("low", 2, 19.111, 72.861), site("asked", 1, 19.12, 72.87), site("edge", 5, 19.13, 72.88)];
    const stops = dueStops(start, ranking, [{ site_id: "asked" }]);
    expect(stops.map((s) => s.site_id)).toEqual(["asked", "edge", "high-far"]);
  });

  it("applies the Dust Score rule before the route: under 40 always goes, 80 or more only when asked", () => {
    const ranking = [site("poor", 0, 19.12, 72.87, "top"), site("good", 30, 19.111, 72.861, "fewer_visits"),
      site("good-asked", 30, 19.13, 72.88, "fewer_visits"), site("busy", 12, 19.14, 72.9)];
    expect(dueStops(start, ranking, [{ site_id: "good-asked" }]).map((s) => s.site_id)).toEqual(["poor", "good-asked", "busy"]);
  });

  it("is empty when nothing scores and nothing is asked for", () => {
    expect(dueStops(start, [site("low", 4.9, 19.12, 72.87)], [])).toEqual([]);
  });
});

describe("an outcome sent from the phone", () => {
  const id = "3f2b8c1e-9d4a-4b6e-8f10-2c3d4e5f6a7b";
  const now = new Date("2026-12-06T08:00:00Z");
  const form = (o: Record<string, string>) => {
    const f = new FormData();
    Object.entries({ client_id: id, at: "2026-12-06T07:00:00.000Z", ...o }).forEach(([k, v]) => { if (v !== "-") f.set(k, v); });
    return f;
  };

  it("accepts a valid outcome, trims the note and keeps the phone's id and the time of the tap", () => {
    const r = parseOutcome(form({ site_id: "C", outcome: "violation", note: "  dry excavation, no mist  ", at: "2026-12-06T05:30:00.000Z" }), now);
    expect(r).toEqual({ ok: true, value: { client_id: id, site_id: "C", outcome: "violation", note: "dry excavation, no mist", at: "2026-12-06T05:30:00.000Z" } });
  });

  it("rejects unknown outcomes, missing sites and a missing or malformed id", () => {
    expect(parseOutcome(form({ site_id: "C", outcome: "bribed" }), now).ok).toBe(false);
    expect(parseOutcome(form({ outcome: "compliant" }), now).ok).toBe(false);
    expect(parseOutcome(form({ site_id: "C", outcome: "compliant", client_id: "" }), now).ok).toBe(false);
    expect(parseOutcome(form({ site_id: "C", outcome: "compliant", client_id: "1; drop table inspections" }), now).ok).toBe(false);
  });

  it("keeps the phone's tap time from 30 days ago to 5 minutes ahead", () => {
    const at = (t: string) => {
      const r = parseOutcome(form({ site_id: "C", outcome: "compliant", at: t }), now);
      return r.ok ? r.value.at : r.error;
    };
    expect(at("2026-11-07T08:00:01Z")).toBe("2026-11-07T08:00:01.000Z");   // 29 days 23 h 59 m ago, logged with no signal
    expect(at("2026-12-06T08:04:00Z")).toBe("2026-12-06T08:04:00.000Z");   // a phone a few minutes fast
  });

  it("refuses an outcome with no time, or one dated outside that window, and says why in plain words", () => {
    const refused = (o: Record<string, string>) => {
      const r = parseOutcome(form({ site_id: "C", outcome: "compliant", ...o }), now);
      return r.ok ? null : r.error;
    };
    expect(refused({ at: "-" })).toMatch(/no time/i);   // not sent at all
    expect(refused({ at: "yesterday-ish" })).toMatch(/no time/i);
    expect(refused({ at: "2020-01-01T00:00:00Z" })).toBe(
      "This outcome is dated 1 Jan 2020, 05:30 IST, more than 30 days ago. Check the phone's date and time, then log it again.");
    expect(refused({ at: "2026-11-06T07:59:00Z" })).toMatch(/more than 30 days ago/);
    expect(refused({ at: "2031-01-01T00:00:00Z" })).toBe(
      "This outcome is dated 1 Jan 2031, 05:30 IST, later than now. Check the phone's date and time, then log it again.");
    expect(refused({ at: "2026-12-06T08:06:00Z" })).toMatch(/later than now/);
  });

  it("caps very long notes", () => {
    const r = parseOutcome(form({ site_id: "C", outcome: "compliant", note: "x".repeat(5000) }), now);
    expect(r.ok && r.value.note.length).toBe(1000);
  });
});

describe("the copy of today's stops kept on the phone for no signal", () => {
  it("carries only what is public about a site: its number in the list, public name and position", () => {
    const stop = { site_id: "C", label: "C · Redevelopment, Marol", lat: 19.119, lon: 72.883, demo: true,
      detail: { rank: 1, score: 24, reasons: ["Its dust monitor scores 20/100."], open: ["Add to inspection list (D5)"] } };
    expect(offlineStop(stop)).toEqual({ site_id: "C", label: "C · Redevelopment, Marol", lat: 19.119, lon: 72.883, demo: true, detail: null });
  });
});

describe("when the phone tries to send", () => {
  it("follows the browser's online flag on the real site", () => {
    expect(canSend(true, "dusttrace.example.org")).toBe(true);
    expect(canSend(false, "dusttrace.example.org")).toBe(false);
  });

  it("always tries a console on this machine: with no network the browser says offline, yet localhost answers", () => {
    for (const host of ["localhost", "127.0.0.1", "[::1]"]) expect(canSend(false, host)).toBe(true);
  });
});
