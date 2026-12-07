import { describe, expect, it } from "vitest";
import { labelName, MIN_MARKS, parseMark, PHOTO_LABELS, precisionByLabel, precisionText, sure } from "../lib/photoLabel";
import { REPORT_KINDS } from "../lib/report";

const form = (o: Record<string, string>) => {
  const f = new FormData();
  Object.entries(o).forEach(([k, v]) => f.set(k, v));
  return f;
};

describe("photo labels", () => {
  it("names the PRD's four problems, plus unclear, with the report form's keys", () => {
    expect(Object.keys(PHOTO_LABELS)).toEqual(["uncovered_debris", "no_barricade", "dry_excavation", "uncovered_truck", "unclear"]);
    expect(Object.keys(PHOTO_LABELS).filter((k) => k in REPORT_KINDS)).toHaveLength(4);
    expect(labelName("uncovered_debris")).toBe("Uncovered debris");
    expect(labelName("unclear")).toBe("Unclear or not construction");
    expect(labelName("something new")).toBe("something new");
  });

  it("shows the confidence as a whole percentage", () => {
    expect(sure(0.8649)).toBe("86%");
    expect(sure(1)).toBe("100%");
    expect(sure(0)).toBe("0%");
    expect(sure(0.29)).toBe("29%");
    expect(sure(0.6999)).toBe("69%");
  });
});

describe("precision from officers' marks", () => {
  it("gives every label a row, in order, with no number below the minimum", () => {
    const rows = precisionByLabel([{ label: "unclear", marks: 3, right: 3 }]);
    expect(rows.map((r) => r.label)).toEqual(Object.keys(PHOTO_LABELS));
    expect(rows.find((r) => r.label === "unclear")).toMatchObject({ marks: 3, right: 3, precision: null });
    expect(rows.find((r) => r.label === "uncovered_truck")).toMatchObject({ marks: 0, right: 0, precision: null });
  });

  it("counts right marks over all marks once there are enough", () => {
    const [debris] = precisionByLabel([{ label: "uncovered_debris", marks: MIN_MARKS, right: 7 }]);
    expect(debris).toMatchObject({ marks: MIN_MARKS, right: 7, precision: 0.7 });
    expect(precisionText(debris)).toBe(`Officers marked this label right 7 of ${MIN_MARKS} times (70%)`);
  });

  it("says plainly when there are not enough marks", () => {
    const [none, few] = precisionByLabel([{ label: "no_barricade", marks: 4, right: 1 }]).filter((r) => r.label !== "unclear");
    expect(precisionText(none)).toBe("Unevaluated: not enough marks on this label yet (0 so far)");
    expect(precisionText(few)).toBe("Unevaluated: not enough marks on this label yet (4 so far)");
    expect(MIN_MARKS).toBe(10);
  });
});

describe("an officer's mark on a label", () => {
  it("is optional", () => {
    expect(parseMark(form({ id: "7", label: "unclear" }))).toEqual({ ok: true, value: null });
    expect(parseMark(form({ id: "7", label: "unclear", label_mark: "" }))).toEqual({ ok: true, value: null });
  });

  it("records right or wrong against the label the officer saw", () => {
    expect(parseMark(form({ id: "7", label: "uncovered_debris", label_mark: "right" })))
      .toEqual({ ok: true, value: { id: 7, label: "uncovered_debris", correct: true } });
    expect(parseMark(form({ id: "7", label: "uncovered_truck", label_mark: "wrong" })))
      .toEqual({ ok: true, value: { id: 7, label: "uncovered_truck", correct: false } });
  });

  it("refuses anything else", () => {
    expect(parseMark(form({ id: "7", label: "uncovered_debris", label_mark: "maybe" })).ok).toBe(false);
    expect(parseMark(form({ id: "7", label: "rubbish", label_mark: "right" })).ok).toBe(false);
    expect(parseMark(form({ id: "7.5", label: "unclear", label_mark: "right" })).ok).toBe(false);
    expect(parseMark(form({ label: "unclear", label_mark: "right" })).ok).toBe(false);
  });
});
