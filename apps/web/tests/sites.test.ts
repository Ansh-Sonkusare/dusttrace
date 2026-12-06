import { describe, expect, it } from "vitest";
import { candidateSite, mapCode, parseCandidateVerdict, placeSite, publicNotice, siteLabel, sourceLabel, monitorLabel } from "../lib/sites";

const form = (o: Record<string, string>) => {
  const f = new FormData();
  Object.entries(o).forEach(([k, v]) => f.set(k, v));
  return f;
};

describe("where a site came from", () => {
  it("labels demo, OpenStreetMap and satellite sites", () => {
    expect(sourceLabel({ demo: true, source: "seed" })).toBe("Demo");
    expect(sourceLabel({ demo: false, source: "osm" })).toBe("OpenStreetMap");
    expect(sourceLabel({ demo: false, source: "satellite" })).toBe("Satellite, confirmed");
    expect(sourceLabel({ demo: false, source: "citizen" })).toBe("Residents, confirmed");
    expect(sourceLabel({ demo: false, source: "seed" })).toBeNull();
  });

  it("says an unconnected monitor feed is unknown, not missing", () => {
    expect(monitorLabel("not_connected")).toBe("Monitor feed not connected");
    expect(monitorLabel("none")).toBe("No monitor");
  });
});

describe("satellite candidate verdicts", () => {
  it("accepts confirm and reject with a whole-number id", () => {
    expect(parseCandidateVerdict(form({ id: "12", verdict: "confirmed" }))).toEqual({ ok: true, value: { id: 12, verdict: "confirmed" } });
    expect(parseCandidateVerdict(form({ id: "12", verdict: "rejected" })).ok).toBe(true);
  });

  it("refuses anything else", () => {
    expect(parseCandidateVerdict(form({ id: "1.5", verdict: "confirmed" })).ok).toBe(false);
    expect(parseCandidateVerdict(form({ id: "3", verdict: "maybe" })).ok).toBe(false);
    expect(parseCandidateVerdict(form({ verdict: "confirmed" })).ok).toBe(false);
  });

  it("turns a confirmed candidate into a real site", () => {
    const s = candidateSite({ id: 7, lat: 19.1123, lon: 72.8701, area_m2: 12345.6 });
    expect(s).toEqual({ id: "sat-7", name: "Construction site (satellite, 19.1123, 72.8701)", activity: "excavation",
      lat: 19.1123, lon: 72.8701, area_m2: 12346 });
  });
});

describe("places reported by residents", () => {
  const place = { ids: [12, 15], lat: 19.11230004, lon: 72.87010001 };

  it("turns a confirmed place into a real site near its middle", () => {
    expect(placeSite(place, "Holy Family Hospital")).toEqual({ id: "rep-12",
      name: "Construction site reported by residents near Holy Family Hospital", activity: "excavation", lat: 19.112, lon: 72.87 });
  });

  it("places the site on a grid of about 200 m, never where a resident stood", () => {
    const one = placeSite({ ids: [27], lat: 19.0995, lon: 72.85 }, null);
    expect([one.lat, one.lon]).toEqual([19.1, 72.85]);
    const s = placeSite({ ids: [3], lat: 19.110537, lon: 72.883712 }, null);
    expect([s.lat, s.lon]).toEqual([19.11, 72.884]);
  });

  it("never puts where residents stood into the public name", () => {
    const s = placeSite(place, null);
    expect(s.name).toBe("Construction site reported by residents (place 12)");
    expect(s.name).not.toMatch(/19\.|72\./);
  });
});

describe("site labels", () => {
  it("shows the code for demo sites and the name for real ones", () => {
    expect(siteLabel("A", "Metro Line 7A excavation")).toBe("A · Metro Line 7A excavation");
    expect(siteLabel("osm-way-554967617", "Metro Casting Yard")).toBe("Metro Casting Yard");
    expect(mapCode("B")).toBe("B");
    expect(mapCode("osm-way-554967617")).toBe("");
    expect(mapCode("sat-12")).toBe("");
  });
});

describe("the notice on a site's public page and board", () => {
  it("calls a demo site a demo, whatever the run's data", () => {
    for (const mode of ["live", "filled", "mixed", "synthetic", undefined]) {
      expect(publicNotice({ demo: true }, mode)).toBe(
        "Demo site for the DustTrace prototype. The score uses simulated monitor data and is not an official rating.");
    }
  });

  it("says when a real site's score rests on synthetic station data", () => {
    for (const mode of ["mixed", "synthetic"]) {
      expect(publicNotice({ demo: false }, mode)).toBe(
        "This run's forecast uses synthetic station data, so the score is not an official rating.");
    }
  });

  it("never calls a real site a demo when the run used real stations, measured or model-filled", () => {
    expect(publicNotice({ demo: false }, "live")).toBeNull();
    expect(publicNotice({ demo: false }, "filled")).toBeNull();
    expect(publicNotice({ demo: false }, undefined)).toBeNull();
  });
});
