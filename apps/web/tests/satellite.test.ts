import { describe, expect, it } from "vitest";
import { scoreText, type DiscoveryScore } from "../lib/satellite";

const score = (over: Partial<DiscoveryScore> = {}): DiscoveryScore => ({
  ran_at: "2026-11-23T08:00:00.000Z", scene_before: "S2A_43QBV_20250205_0_L2A", scene_after: "S2B_43QBV_20260210_0_L2A",
  reference: "12 construction areas mapped in OpenStreetMap inside the ward …", candidates: 72, near_osm: 4, near_confirmed: 1,
  rejected: 1, unchecked: 66, osm_sites: 12, osm_found: 3, precision: 5 / 72, recall: 3 / 12, ...over,
});

describe("the satellite detection score", () => {
  it("gives precision and recall with the counts behind them", () => {
    const t = scoreText(score());
    expect(t.precision).toBe("7%");
    expect(t.precisionWhy).toBe("5 of 72 candidates inside the ward lie within 300 m of a real site: 4 mapped in OpenStreetMap, 1 confirmed by an officer. An officer rejected 1. Nobody has checked the other 66; they count as wrong.");
    expect(scoreText(score({ near_osm: 0, near_confirmed: 0, rejected: 0, unchecked: 37, candidates: 37, precision: 0 })).precisionWhy)
      .toBe("0 of 37 candidates inside the ward lie within 300 m of a real site. Nobody has checked the other 37; they count as wrong.");
    expect(t.recall).toBe("25%");
    expect(t.recallWhy).toBe("3 of the 12 construction areas mapped in OpenStreetMap had a candidate within 300 m.");
  });

  it("says the reference is weak while candidates go unchecked or few sites are mapped", () => {
    expect(scoreText(score()).weak).toBe(
      "The reference is weak. Precision is a floor: 66 of 72 candidates have not been checked, and some will be sites OpenStreetMap does not map. "
      + "Recall rests on 12 mapped areas, mapped at a different time from the scenes; a site whose ground was already bare in the earlier scene shows no change.");
    expect(scoreText(score({ unchecked: 0, rejected: 67, osm_sites: 40, osm_found: 10, recall: 0.25 })).weak).toBeNull();
    expect(scoreText(score({ unchecked: 0, rejected: 67, osm_sites: 1, osm_found: 0, recall: 0 })).weak)
      .toBe("The reference is weak. Recall rests on 1 mapped area, mapped at a different time from the scenes; a site whose ground was already bare in the earlier scene shows no change.");
  });

  it("gives no figure where there is nothing to measure", () => {
    const t = scoreText(score({ candidates: 0, near_osm: 0, near_confirmed: 0, rejected: 0, unchecked: 0, precision: null, osm_sites: 0, osm_found: 0, recall: null }));
    expect([t.precision, t.recall]).toEqual(["–", "–"]);
    expect(t.precisionWhy).toBe("No candidates inside the ward.");
    expect(t.recallWhy).toBe("No construction area is mapped in OpenStreetMap inside the ward.");
  });
});
