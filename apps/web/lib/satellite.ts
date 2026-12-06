// How well Sentinel-2 discovery (F2) finds sites, from the latest discovery run (discovery_runs, issue #71). Pure, so
// it's unit-tested. The engine's discover.evaluate defines the counts.

export interface DiscoveryScore {
  ran_at: string; scene_before: string; scene_after: string; reference: string;
  candidates: number; near_osm: number; near_confirmed: number; rejected: number; unchecked: number;
  osm_sites: number; osm_found: number; precision: number | null; recall: number | null;
}

const pct = (v: number | null) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const areas = (n: number) => `${n} mapped ${n === 1 ? "area" : "areas"}`;
// A reference this small, or with unchecked candidates, can't carry a firm number.
const FEW_AREAS = 20;

export function scoreText(s: DiscoveryScore) {
  const right = s.near_osm + s.near_confirmed;
  const weak = [
    s.unchecked > 0 && `Precision is a floor: ${s.unchecked} of ${s.candidates} candidates have not been checked, and some will be sites OpenStreetMap does not map.`,
    s.osm_sites > 0 && s.osm_sites < FEW_AREAS && `Recall rests on ${areas(s.osm_sites)}, mapped at a different time from the scenes; a site whose ground was already bare in the earlier scene shows no change.`,
  ].filter(Boolean);
  return {
    precision: pct(s.precision),
    precisionWhy: s.candidates === 0 ? "No candidates inside the ward."
      : [`${right} of ${s.candidates} candidates inside the ward lie within 300 m of a real site`
          + (right ? `: ${s.near_osm} mapped in OpenStreetMap, ${s.near_confirmed} confirmed by an officer.` : "."),
         s.rejected > 0 && `An officer rejected ${s.rejected}.`,
         s.unchecked > 0 && `Nobody has checked the other ${s.unchecked}; they count as wrong.`].filter(Boolean).join(" "),
    recall: pct(s.recall),
    recallWhy: s.osm_sites === 0 ? "No construction area is mapped in OpenStreetMap inside the ward."
      : `${s.osm_found} of the ${s.osm_sites} construction ${s.osm_sites === 1 ? "area" : "areas"} mapped in OpenStreetMap had a candidate within 300 m.`,
    weak: weak.length ? `The reference is weak. ${weak.join(" ")}` : null,
  };
}
