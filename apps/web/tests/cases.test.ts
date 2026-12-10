import { describe, expect, it } from "vitest";
import { canAnswerPhoto, caseSite, fixTable, parsePhotoReply } from "../lib/cases";
import { explanationParts } from "../lib/cases";

const form = (o: Record<string, string>) => {
  const f = new FormData();
  Object.entries(o).forEach(([k, v]) => f.set(k, v));
  return f;
};

describe("answering a photo request", () => {
  it("takes received with what the photo shows, or not received", () => {
    expect(parsePhotoReply(form({ id: "42", reply: "problem" }))).toEqual({ ok: true, value: { id: 42, reply: "problem" } });
    expect(parsePhotoReply(form({ id: "42", reply: "in_order" }))).toEqual({ ok: true, value: { id: 42, reply: "in_order" } });
    expect(parsePhotoReply(form({ id: "7", reply: "not_received" }))).toEqual({ ok: true, value: { id: 7, reply: "not_received" } });
  });

  it("refuses anything else", () => {
    expect(parsePhotoReply(form({ id: "42", reply: "received" })).ok).toBe(false);
    expect(parsePhotoReply(form({ id: "4.2", reply: "problem" })).ok).toBe(false);
    expect(parsePhotoReply(form({ id: "1; drop table cases", reply: "problem" })).ok).toBe(false);
    expect(parsePhotoReply(form({ reply: "problem" })).ok).toBe(false);
  });
});

describe("which request a photo reply may answer", () => {
  const waiting = { action: "REQUEST_SITE_PHOTO", phase: "final", status: "requested", replied: false };

  it("answers only a final-phase photo request that is still waiting, once", () => {
    expect(canAnswerPhoto(waiting)).toBeNull();
    expect(canAnswerPhoto(undefined)).not.toBeNull();
    expect(canAnswerPhoto({ ...waiting, phase: "initial" })).not.toBeNull();     // what the agent first planned
    expect(canAnswerPhoto({ ...waiting, action: "REQUEST_SPOT_CHECK" })).not.toBeNull();
    expect(canAnswerPhoto({ ...waiting, action: "ISSUE_NOTICE", status: "proposed" })).not.toBeNull();
    expect(canAnswerPhoto({ ...waiting, status: "expired" })).not.toBeNull();
    expect(canAnswerPhoto({ ...waiting, replied: true })).not.toBeNull();
  });
});

describe("did the fixes work, per cause", () => {
  const rows = [
    { action: "SCHEDULE_MIST", cause: "dry_excavation", verdict: "drop", change_pct: -30 },
    { action: "SCHEDULE_MIST", cause: "dry_excavation", verdict: "no_drop", change_pct: -5 },
    { action: "SCHEDULE_MIST", cause: "dry_excavation", verdict: "insufficient", change_pct: null },
    { action: "SCHEDULE_MIST", cause: "truck_trackout", verdict: null, change_pct: null },
    { action: "ORDER_WHEEL_WASH", cause: "truck_trackout", verdict: "no_drop", change_pct: 4 },
    { action: "ORDER_WHEEL_WASH", cause: "truck_trackout", verdict: "insufficient", change_pct: null },
    { action: "ORDER_WHEEL_WASH", cause: "truck_trackout", verdict: null, change_pct: null },
  ] as const;
  const t = fixTable([...rows]);

  it("averages only the checks with a verdict, and counts them", () => {
    const mist = t.rows.find((r) => r.action === "SCHEDULE_MIST")!;
    expect(mist.byCause.dry_excavation).toEqual({ n: 2, mean: -17.5, unmeasured: 1, sent: 3 });
    expect(mist.all).toEqual({ n: 2, mean: -17.5, unmeasured: 1, sent: 4 });
    expect(t.rows.find((r) => r.action === "ORDER_WHEEL_WASH")!.all).toEqual({ n: 1, mean: 4, unmeasured: 1, sent: 3 });
  });

  it("has no number where no check has a verdict", () => {
    const mist = t.rows.find((r) => r.action === "SCHEDULE_MIST")!;
    expect(mist.byCause.truck_trackout).toEqual({ n: 0, mean: null, unmeasured: 0, sent: 1 });
    expect(t.rows.find((r) => r.action === "ORDER_WHEEL_WASH")!.byCause.dry_excavation).toEqual({ n: 0, mean: null, unmeasured: 0, sent: 0 });
  });

  it("lists causes by how many fixes went to them, and actions in the playbook's order", () => {
    expect(t.causes).toEqual(["truck_trackout", "dry_excavation"]);
    expect(t.rows.map((r) => r.action)).toEqual(["SCHEDULE_MIST", "ORDER_WHEEL_WASH"]);
    expect(fixTable([])).toEqual({ causes: [], rows: [] });
  });
});

describe("how the Cases page names a case's site", () => {
  it("marks the demo sites A–F as demo, as Sites and Inspect today do", () => {
    for (const id of ["A", "B", "C", "D", "E", "F"]) {
      expect(caseSite({ site_id: id, site_name: "Tower demolition, Chakala", demo: true })).toEqual(
        { label: `${id} · Tower demolition, Chakala`, tag: "Demo" });
    }
  });

  it("names a real site without a demo tag", () => {
    expect(caseSite({ site_id: "osm-way-554967617", site_name: "Metro Casting Yard", demo: false })).toEqual(
      { label: "Metro Casting Yard", tag: null });
  });
});

describe("the plain-language note (issue #93)", () => {
  it("lists the parts in reading order with plain labels and skips empty ones", () => {
    expect(explanationParts({ headline: "h", what_happened: "w", likely_cause: "", done_so_far: "d", needs_you: "n" })).toEqual([
      ["What happened", "w"], ["Done so far", "d"], ["Needs you", "n"],
    ]);
  });
  it("gives nothing for a missing note", () => {
    expect(explanationParts(null)).toEqual([]);
  });
});

import { caseHaystack, matchesQuery, searchWords } from "../lib/cases";

describe("searching cases (issue #98)", () => {
  const c = {
    id: 176, site_id: "D", site_name: "Debris yard (unregistered)", demo: true, ward_id: "K-East", state: "APPROVAL_ROUTING",
    triggers: ["unsensored_site", "citizen_report"], signals: ["satellite"], hypotheses: [["debris", 0.6]] as [string, number][],
    what_changed: "A resident report came in.", stop_reason: null,
    actions: [{ action: "REQUEST_SITE_PHOTO", rule: "D1", route: "L1", status: "requested", phase: "final" }],
    explanation: { text: { headline: "Uncovered debris at an unregistered yard", what_happened: "", likely_cause: "", done_so_far: "", needs_you: "Approve the inspection" } },
  };
  const hay = caseHaystack(c);
  const hit = (q: string) => matchesQuery(hay, searchWords(q));

  it("splits a query into lower-case words and ignores extra spaces", () => {
    expect(searchWords("  Resident   REPORT ")).toEqual(["resident", "report"]);
    expect(searchWords("")).toEqual([]);
  });
  it("matches everything when the query is empty", () => expect(hit("")).toBe(true));
  it("finds a case by its number, with or without the prefix", () => {
    expect(hit("DT-KE-0176")).toBe(true);
    expect(hit("176")).toBe(true);
    expect(hit("177")).toBe(false);
  });
  it("finds a case by site, demo tag, trigger in words, rule, action, cause, state and the AI note", () => {
    for (const q of ["debris yard", "d", "demo", "resident report", "unsensored", "D1", "ask the site for a photo", "approval", "inspection"])
      expect(hit(q), q).toBe(true);
  });
  it("needs every word to match", () => {
    expect(hit("resident satellite")).toBe(true);
    expect(hit("resident dry")).toBe(false);
  });
  it("does not treat a real site as demo", () => {
    expect(matchesQuery(caseHaystack({ ...c, demo: false }), ["demo"])).toBe(false);
  });
});

import { splitActions, triggerLabel } from "../lib/cases";

describe("reading a case at a glance", () => {
  it("names every trigger in plain words, and falls back to the code in words", () => {
    expect(triggerLabel("citizen_report")).toBe("Resident report");
    expect(triggerLabel("satellite_find")).toBe("Satellite: new bare ground");
    expect(triggerLabel("something_new")).toBe("Something new");
  });
  it("puts the actions waiting on an officer first and folds the rest away", () => {
    const a = (id: number, status: string) => ({ id, status });
    const { decide, done } = splitActions([a(1, "done"), a(2, "proposed"), a(3, "sent"), a(4, "requested"), a(5, "proposed")]);
    expect(decide.map((x) => x.id)).toEqual([2, 4, 5]);
    expect(done.map((x) => x.id)).toEqual([1, 3]);
  });
});
