import { describe, expect, it } from "vitest";
import { dueStops, routeOrder, parseOutcome } from "../lib/officer";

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

describe("today's stops", () => {
  const start = { lat: 19.11, lon: 72.86 };
  const site = (site_id: string, score: number, lat: number, lon: number) => ({ site_id, score, lat, lon });

  it("keeps sites scoring 5 points or more and those an open case asks the officer to see, in route order", () => {
    const ranking = [site("high-far", 40, 19.14, 72.9), site("low", 2, 19.111, 72.861), site("asked", 1, 19.12, 72.87), site("edge", 5, 19.13, 72.88)];
    const stops = dueStops(start, ranking, [{ site_id: "asked" }]);
    expect(stops.map((s) => s.site_id)).toEqual(["asked", "edge", "high-far"]);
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
    Object.entries({ client_id: id, ...o }).forEach(([k, v]) => f.set(k, v));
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

  it("uses the server's time when the phone's is missing, in the future or more than 7 days old", () => {
    const at = (t?: string) => {
      const r = parseOutcome(form({ site_id: "C", outcome: "compliant", ...(t === undefined ? {} : { at: t }) }), now);
      return r.ok ? r.value.at : null;
    };
    expect(at()).toBe(now.toISOString());
    expect(at("yesterday-ish")).toBe(now.toISOString());
    expect(at("2026-12-06T09:00:00Z")).toBe(now.toISOString());
    expect(at("2026-11-28T08:00:00Z")).toBe(now.toISOString());
    expect(at("2026-11-30T08:00:00Z")).toBe("2026-11-30T08:00:00.000Z");
    expect(at("2026-12-06T08:03:00Z")).toBe(now.toISOString()); // a phone a few minutes fast is not trusted past now
  });

  it("caps very long notes", () => {
    const r = parseOutcome(form({ site_id: "C", outcome: "compliant", note: "x".repeat(5000) }), now);
    expect(r.ok && r.value.note.length).toBe(1000);
  });
});
