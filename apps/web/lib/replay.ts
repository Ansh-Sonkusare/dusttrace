// Spike-day replay (F3 evidence, issue #71): a day the ward measured above 100 µg/m³, against the forecast issued
// 24 to 48 h before it began. The engine stores the days with each back-test (backtests.replays). Pure, so it's unit-tested.

import { dayShort, hhmm } from "./format";

export interface ReplayHour { ts: string; measured: number | null; pm10: number | null; lo: number | null; hi: number | null; p: number | null }
export interface ReplayDay {
  day: string; starts_at: string; issued_at: string; lead_hours: number; measured_mean: number; measured_hours: number;
  crossed_at: string | null; above_at_start: boolean; forecast_mean: number | null; p_exceed_max: number | null; flagged: boolean;
  forecast_crossed_at: string | null; hours: ReplayHour[];
}
// `quiet`: days at or below 100 with a forecast 24-48 h before them, and how many it flagged (not in older back-tests).
export interface Replays { days: ReplayDay[]; without_forecast: string[]; quiet?: { days: number; flagged: number } }

// The day asked for (?day=YYYY-MM-DD) when it was replayed, else the worst measured.
export function pickReplay(r: Replays | null | undefined, day?: string): ReplayDay | null {
  if (!r?.days.length) return null;
  return r.days.find((d) => d.day === day) ?? r.days.reduce((a, b) => (b.measured_mean > a.measured_mean ? b : a));
}

export const dayLabel = (day: string) => dayShort(`${day}T12:00:00+05:30`);

export function replayText(d: ReplayDay): { measured: string; forecast: string; verdict: string } {
  const crossed = d.above_at_start ? "The 24 h mean was already above 100 µg/m³ when the day began."
    : d.crossed_at ? `The 24 h mean passed 100 µg/m³ at ${hhmm(d.crossed_at)}.` : "";
  const own = !d.forecast_crossed_at ? "Its own 24 h mean stayed at or below 100 all day."
    : d.forecast_crossed_at === d.hours[0]?.ts ? "Its own 24 h mean was already above 100 as the day began."
    : `Its own 24 h mean passed 100 at ${hhmm(d.forecast_crossed_at)}.`;
  const expected = d.forecast_mean == null ? "" : `expected a mean of ${Math.round(d.forecast_mean)} µg/m³ and `;
  return {
    measured: `The ward's stations measured a mean of ${Math.round(d.measured_mean)} µg/m³ over the day (${d.measured_hours} of 24 hours). ${crossed}`.trim(),
    forecast: `The forecast issued ${dayShort(d.issued_at)}, ${hhmm(d.issued_at)} IST, ${d.lead_hours} hours before the day began, `
      + `${expected}up to a ${Math.round((d.p_exceed_max ?? 0) * 100)}% chance of an hour above 100. ${own}`,
    verdict: d.flagged ? "Flagged: at least one hour had a 50% chance or more of going above 100 µg/m³."
      : "Not flagged: no hour reached a 50% chance of going above 100 µg/m³.",
  };
}

// Days measured above 100 that the back-test can't replay: the latest forecast 24-48 h before them is missing.
export function withoutText(days: string[]): string | null {
  if (!days.length) return null;
  const names = days.map(dayLabel);
  const list = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `${list} ${days.length === 1 ? "was" : "were"} above 100 too, but the back-test has no forecast issued 24 to 48 hours before ${days.length === 1 ? "it" : "them"}: `
    + "it issues none at an hour no station measured, nor before its window starts.";
}

export function quietText(q?: { days: number; flagged: number }): string | null {
  if (!q?.days) return null;
  return `For comparison, the same flag fired on ${q.flagged} of the ${q.days} days in the window that stayed at or below 100 µg/m³.`;
}
