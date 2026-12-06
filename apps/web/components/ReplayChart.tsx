import type { ReplayDay } from "@/lib/replay";
import { dayHour, dayShort, hhmm, istHour } from "@/lib/format";

const W = 1000, H = 320, L = 52, R = 24, T = 18, B = 40;
const AMBER = "#C27F26", OBS = "#8E8E94", GRID = "#25252A", INK = "#F2F2F2", MUTED = "#8E8E94";

type Pt = { ts: string; v: number | null };

// One past day: what the ward's stations measured (grey) against the forecast issued 24-48 h before it began (amber,
// with its 10-90% band), and the hour the measured 24 h mean passed the standard.
export default function ReplayChart({ day, threshold = 100 }: { day: ReplayDay; threshold?: number }) {
  const hrs = day.hours;
  const t0 = new Date(hrs[0].ts).getTime(), t1 = new Date(hrs[hrs.length - 1].ts).getTime();
  const vals = hrs.flatMap((h) => [h.measured, h.hi, h.pm10]).filter((v): v is number => v != null);
  const ymax = Math.max(threshold * 1.4, ...vals) * 1.08;
  const x = (ts: string) => L + ((new Date(ts).getTime() - t0) / (t1 - t0 || 1)) * (W - L - R);
  const y = (v: number) => T + (H - T - B) * (1 - v / ymax);
  const step = ymax > 300 ? 100 : 50;
  const ticks = Array.from({ length: Math.floor(ymax / step) + 1 }, (_, k) => k * step);
  // A gap in the data breaks the line rather than bridging it.
  const line = (pts: Pt[]) => pts.map((p, k) => p.v == null ? "" : `${k && pts[k - 1].v != null ? "L" : "M"}${x(p.ts).toFixed(1)} ${y(p.v).toFixed(1)}`).join(" ");
  const banded = hrs.filter((h) => h.lo != null && h.hi != null);
  const band = banded.length ? `M${banded.map((h) => `${x(h.ts).toFixed(1)} ${y(h.hi!).toFixed(1)}`).join(" L")} L${[...banded].reverse().map((h) => `${x(h.ts).toFixed(1)} ${y(h.lo!).toFixed(1)}`).join(" L")}Z` : "";
  const measured = hrs.filter((h) => h.measured != null);
  const peak = measured.reduce((a, b) => (b.measured! > a.measured! ? b : a), measured[0]);
  const cross = day.crossed_at && hrs.some((h) => h.ts === day.crossed_at) ? day.crossed_at : null;
  const crossLabel = day.above_at_start ? "24 h mean already above 100" : `24 h mean passed 100, ${cross ? hhmm(cross) : ""}`;

  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "auto", display: "block" }} role="img"
        aria-label={`Measured ward PM10 on ${day.day} against the forecast issued ${dayHour(day.issued_at)} IST; ${crossLabel}`}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke={GRID} />
            <text x={L - 10} y={y(t) + 4} textAnchor="end" fontSize="12" fill={MUTED}>{t}</text>
          </g>
        ))}
        {hrs.filter((h) => istHour(h.ts) % 6 === 0).map((h) => (
          <text key={h.ts} x={x(h.ts)} y={H - 14} textAnchor="middle" fontSize="12" fill={MUTED}>{hhmm(h.ts)}</text>
        ))}
        {band && <path d={band} fill={AMBER} opacity=".14" />}
        <line x1={L} x2={W - R} y1={y(threshold)} y2={y(threshold)} stroke={INK} strokeOpacity=".5" strokeWidth="1.5" />
        <text x={L + 8} y={y(threshold) - 6} fontSize="12" fill={INK} opacity=".85">National 24-h standard, {threshold}</text>
        {cross && (
          <g>
            <line x1={x(cross)} x2={x(cross)} y1={T} y2={H - B} stroke={INK} strokeOpacity=".45" strokeDasharray="4 3" />
            <text x={x(cross) + (x(cross) > W * 0.7 ? -8 : 8)} y={H - B - 8} textAnchor={x(cross) > W * 0.7 ? "end" : "start"} fontSize="12.5" fontWeight="600" fill={INK}>{crossLabel}</text>
          </g>
        )}
        <path d={line(hrs.map((h) => ({ ts: h.ts, v: h.measured })))} fill="none" stroke={OBS} strokeWidth="2" strokeLinejoin="round" />
        <path d={line(hrs.map((h) => ({ ts: h.ts, v: h.pm10 })))} fill="none" stroke={AMBER} strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" />
        {peak && (
          <g>
            <circle cx={x(peak.ts)} cy={y(peak.measured!)} r="4.5" fill={OBS} stroke="#141416" strokeWidth="2" />
            <text x={x(peak.ts) + (x(peak.ts) > W * 0.7 ? -10 : 10)} y={y(peak.measured!) - 8} textAnchor={x(peak.ts) > W * 0.7 ? "end" : "start"} fontSize="13" fontWeight="600" fill={INK}>
              Measured peak {Math.round(peak.measured!)} µg/m³, {hhmm(peak.ts)}
            </text>
          </g>
        )}
      </svg>
      <div style={{ display: "flex", gap: 18, flexWrap: "wrap", fontSize: 12.5, color: "var(--text-2)", padding: "4px 4px 0" }}>
        <span><i style={{ display: "inline-block", width: 18, height: 3, background: OBS, verticalAlign: 3, marginRight: 6 }} />Measured, station average</span>
        <span><i style={{ display: "inline-block", width: 18, height: 3, background: AMBER, verticalAlign: 3, marginRight: 6 }} />Forecast issued {dayShort(day.issued_at)}, {hhmm(day.issued_at)} IST</span>
        <span><i style={{ display: "inline-block", width: 18, height: 10, background: AMBER, opacity: 0.25, verticalAlign: 0, marginRight: 6 }} />Likely range (10th–90th percentile)</span>
        <span><i style={{ display: "inline-block", width: 0, height: 12, borderLeft: `1.5px dashed ${INK}`, opacity: 0.6, verticalAlign: -1, marginRight: 6 }} />Measured 24 h mean passes 100</span>
      </div>
    </div>
  );
}
