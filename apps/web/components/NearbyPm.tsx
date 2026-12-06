import { dayShort, hhmm } from "@/lib/format";
import { RECENT_HOURS, type StationPm } from "@/lib/stationPm";

const when = (ts: string) => `${hhmm(ts)} IST, ${dayShort(ts)}`;

/** PM10 at the nearest real monitoring station, shown beside the Dust Score. Never the site's own reading. */
export default function NearbyPm({ pm }: { pm: StationPm | null }) {
  if (!pm) return <div className="pm"><p className="small muted" style={{ margin: 0 }}>No monitoring station data for this area yet.</p></div>;
  if (!pm.recent) {
    return (
      <div className="pm">
        <p className="pm-none">No reading in the last {RECENT_HOURS} hours</p>
        <p className="small" style={{ margin: "6px 0 0" }}>From {pm.station}, the nearest monitoring station, {pm.km} km from this site.</p>
        {pm.last_ts && pm.last_pm10 != null && (
          <p className="small muted" style={{ margin: "4px 0 0" }}>Last measured: {pm.last_pm10} µg/m³ PM10 at {when(pm.last_ts)}.</p>
        )}
      </div>
    );
  }
  return (
    <div className="pm">
      <div className="score-v"><span className="tab">{pm.pm10}</span> <small>µg/m³</small></div>
      <p className="small" style={{ margin: "8px 0 0" }}>
        <span className={`pill${pm.kind === "filled" ? " dust" : ""}`}>{pm.kind === "measured" ? "Measured" : "Model-filled"}</span>{" "}
        at {when(pm.ts)}
      </p>
      <p className="small" style={{ margin: "6px 0 0" }}>At {pm.station}, the nearest monitoring station{pm.nearest ? "" : " with a recent reading"}, {pm.km} km from this site. It shows the air in the area, not a reading from this site.</p>
      {pm.kind === "filled" && (
        <p className="small muted" style={{ margin: "4px 0 0" }}>The station&apos;s feed is down, so this hour comes from the Copernicus CAMS air-quality model, corrected to the station&apos;s own past readings.</p>
      )}
    </div>
  );
}
