// The photo model's label on a resident's photo (PRD F2; issue #74), and officers' marks on it. The marks are
// the only ground truth, so a label's precision shows only once enough of them exist. Pure, unit-tested.
import type { Parsed } from "./report";

// The PRD's four problems, as the model was asked about them, and "unclear" for a photo showing none.
export const PHOTO_LABELS = {
  uncovered_debris: "Uncovered debris",
  no_barricade: "No barricade",
  dry_excavation: "Dry excavation",
  uncovered_truck: "Uncovered truck",
  unclear: "Unclear or not construction",
} as const;
export type PhotoLabel = keyof typeof PHOTO_LABELS;

// With fewer marks than this, each one is worth more than 10 points of a label's precision.
export const MIN_MARKS = 10;

export const labelName = (l: string) => PHOTO_LABELS[l as PhotoLabel] ?? l;
// Rounded down, so a label below the 70% the agent needs never reads as 70%.
export const sure = (confidence: number) => `${Math.floor(confidence * 100 + 1e-9)}%`;

export interface MarkCount { label: string; marks: number; right: number }
export interface Precision extends MarkCount { label: PhotoLabel; precision: number | null }

export function precisionByLabel(counts: MarkCount[]): Precision[] {
  return (Object.keys(PHOTO_LABELS) as PhotoLabel[]).map((label) => {
    const c = counts.find((x) => x.label === label);
    const marks = c?.marks ?? 0;
    const right = c?.right ?? 0;
    return { label, marks, right, precision: marks >= MIN_MARKS ? right / marks : null };
  });
}

// What a report's label line says about the label's record so far.
export function precisionText(p: Precision): string {
  return p.precision === null
    ? `Unevaluated: not enough marks on this label yet (${p.marks} so far)`
    : `Officers marked this label right ${p.right} of ${p.marks} times (${Math.round(p.precision * 100)}%)`;
}

// The officer's optional mark, sent with the label they were shown, so a mark never lands on another label.
export function parseMark(form: FormData): Parsed<{ id: number; label: PhotoLabel; correct: boolean } | null> {
  const mark = String(form.get("label_mark") ?? "");
  if (mark === "") return { ok: true, value: null };
  const raw = String(form.get("id") ?? "");
  const label = String(form.get("label") ?? "");
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(Number(raw))) return { ok: false, error: "Unknown report." };
  if (!(label in PHOTO_LABELS)) return { ok: false, error: "Unknown label." };
  if (mark !== "right" && mark !== "wrong") return { ok: false, error: "Right or wrong." };
  return { ok: true, value: { id: Number(raw), label: label as PhotoLabel, correct: mark === "right" } };
}
