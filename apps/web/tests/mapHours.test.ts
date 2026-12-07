import { describe, expect, it } from "vitest";
import { buildMapHours, stationShort } from "../lib/mapHours";
import type { TrajectoryRow, WindowRow } from "../lib/queries";

const ts = (h: number) => new Date(Date.UTC(2026, 10, 23, 13 + h)).toISOString();
const win = (site_id: string, h: number): WindowRow => ({ site_id, ts: ts(h), status: "go", exposed_people: 0, sensitive_hit: false, reason: "",
  person_exposure: 0, person_exposure_15: 0, move_to: null, avoided: 0, avoided_15: 0 });
const line = (station_id: string, h: number, p: number, sites: string[]): TrajectoryRow => ({
  station_id, ts: ts(h), p_exceed: p, geojson: JSON.stringify({ type: "LineString", coordinates: [[72.86, 19.11], [72.87, 19.11]] }),
  sites: sites.map((site_id) => ({ site_id, along_m: 900, cross_m: 40 })) });

describe("back-trajectories on the map", () => {
  it("draws each station's line in its hour and rings the sites the lines pass when a spike is likely", () => {
    const hours = buildMapHours([win("A", 1), win("B", 1), win("A", 2), win("A", 30)], [], [],
      [line("st-1", 1, 0.7, ["A"]), line("st-2", 1, 0.7, ["A", "B"]), line("st-1", 2, 0.2, [])]);
    expect(hours.map((h) => [h.paths.map((p) => p.station_id), h.upwind])).toEqual([
      [["st-1", "st-2"], ["A", "B"]], [["st-1"], []], [[], []]]);
    expect(hours[0].paths[0]).toMatchObject({ counted: true, geometry: { type: "LineString" } });
    expect(hours[1].paths[0].counted).toBe(false);
    expect(hours[0].p).toBe(0.7);
    expect(hours[2].p).toBeNull();
  });

  it("labels a station by its place, without the city and operator", () => {
    expect(stationShort("Chakala-Andheri East, Mumbai - IITM")).toBe("Chakala-Andheri East");
    expect(stationShort("Powai (approx.)")).toBe("Powai (approx.)");
  });
});
