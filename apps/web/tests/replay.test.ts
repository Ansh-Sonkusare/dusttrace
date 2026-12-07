import { describe, expect, it } from "vitest";
import { pickReplay, quietText, replayText, withoutText, type ReplayDay } from "../lib/replay";

const ist = (day: number, h: number) => new Date(Date.UTC(2026, 10, day) + (h - 5.5) * 3600_000).toISOString();

function replayDay(day: number, mean: number, over: Partial<ReplayDay> = {}): ReplayDay {
  return {
    day: `2026-11-${String(day).padStart(2, "0")}`, starts_at: ist(day, 0), issued_at: ist(day - 2, 5.5), lead_hours: 42.5,
    measured_mean: mean, measured_hours: 24, crossed_at: ist(day, 14.5), above_at_start: false, forecast_mean: 112.4,
    p_exceed_max: 0.781, flagged: true, forecast_crossed_at: ist(day, 16.5),
    hours: Array.from({ length: 24 }, (_, k) => ({ ts: ist(day, k + 0.5), measured: mean, pm10: 110, lo: 80, hi: 140, p: 0.6 })),
    ...over,
  };
}

describe("picking the day to replay", () => {
  const replays = { days: [replayDay(12, 118), replayDay(19, 164.2), replayDay(20, 131)], without_forecast: ["2026-11-02"] };

  it("starts on the worst day measured", () => {
    expect(pickReplay(replays)?.day).toBe("2026-11-19");
  });

  it("shows the day asked for, and the worst one when that day was not replayed", () => {
    expect(pickReplay(replays, "2026-11-12")?.day).toBe("2026-11-12");
    expect(pickReplay(replays, "2026-11-02")?.day).toBe("2026-11-19");
    expect(pickReplay(replays, "nonsense")?.day).toBe("2026-11-19");
  });

  it("has nothing to show without replayed days", () => {
    expect(pickReplay({ days: [], without_forecast: ["2026-11-02"] })).toBeNull();
    expect(pickReplay(null)).toBeNull();
  });
});

describe("what the replay says", () => {
  it("names when the forecast was issued, what it expected and when the 24 h mean passed 100", () => {
    const t = replayText(replayDay(19, 164.2));
    expect(t.measured).toBe("The ward's stations measured a mean of 164 µg/m³ over the day (24 of 24 hours). The 24 h mean passed 100 µg/m³ at 14:30.");
    expect(t.forecast).toBe("The forecast issued Tue 17 Nov, 05:30 IST, 42.5 hours before the day began, expected a mean of 112 µg/m³ and up to a 78% chance of an hour above 100. Its own 24 h mean passed 100 at 16:30.");
    expect(t.verdict).toBe("Flagged: at least one hour had a 50% chance or more of going above 100 µg/m³.");
  });

  it("says when the mean was already above 100 as the day began, and when the forecast never got there", () => {
    const t = replayText(replayDay(19, 140, { crossed_at: ist(19, 0.5), above_at_start: true, forecast_crossed_at: null, flagged: false, p_exceed_max: 0.31 }));
    expect(t.measured).toContain("The 24 h mean was already above 100 µg/m³ when the day began.");
    expect(t.forecast).toContain("Its own 24 h mean stayed at or below 100 all day.");
    expect(t.verdict).toBe("Not flagged: no hour reached a 50% chance of going above 100 µg/m³.");
    expect(replayText(replayDay(19, 140, { forecast_crossed_at: ist(19, 0.5) })).forecast).toContain("Its own 24 h mean was already above 100 as the day began.");
  });
});

describe("days above 100 that can't be replayed", () => {
  it("names them and says why", () => {
    expect(withoutText(["2026-10-28", "2026-11-06"])).toBe("Wed 28 Oct and Fri 6 Nov were above 100 too, but the back-test has no forecast issued 24 to 48 hours before them: it issues none at an hour no station measured, nor before its window starts.");
    expect(withoutText(["2026-10-28"])).toContain("Wed 28 Oct was above 100 too");
    expect(withoutText([])).toBeNull();
  });
});

describe("how often the flag fires on days that stayed below 100", () => {
  it("puts the flag next to its false alarms", () => {
    expect(quietText({ days: 17, flagged: 15 })).toBe("For comparison, the same flag fired on 15 of the 17 days in the window that stayed at or below 100 µg/m³.");
    expect(quietText({ days: 0, flagged: 0 })).toBeNull();
    expect(quietText(undefined)).toBeNull();
  });
});
