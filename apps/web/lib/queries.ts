import { q, ward } from "./db";
import type { AuditBench } from "./audit";
import { nodeStatus } from "./node";
import { groupReports, PLACE_DAYS, type Place } from "./places";
import type { DayRow, InputChange, LeftOut } from "./forecastDays";
import type { StationPmRow } from "./stationPm";
import { FIX_ACTIONS, type FixRow } from "./cases";
import type { MarkCount } from "./photoLabel";
import type { Replays } from "./replay";
import type { DiscoveryScore } from "./satellite";

export type Status = "go" | "caution" | "avoid";

export interface Run {
  id: number;
  issued_at: string;
  created_at: string;
  data_mode: "live" | "synthetic" | "mixed" | "filled";
  model: string;
  metrics: {
    mae_model?: number;
    mae_persistence?: number;
    f1_exceed_model?: number;
    f1_exceed_persistence?: number;
    coverage_10_90?: number;
    holdout_rows?: number;
    train_rows?: number;
    stations?: string[];  // the stations the run forecast
    stations_left_out?: LeftOut[];
    audit?: AuditBench;
    newest_real_reading?: string | null;
    filled?: { stations: number; hours: number; corrections?: Record<string, { slope: number; intercept: number; mae: number; hours: number }> };
    inputs?: { hours: number; real: number; filled: number; synthetic: number };
    forecast_hours?: number;
    weather_hours?: number;
    forecast_inputs?: { cams: boolean; festival: boolean; upwind_sites: boolean; evidence: number | null };
  };
}

export interface Ward { id: string; name: string; center_lat: number; center_lon: number; bbox: number[]; boundary?: { type: "Polygon"; coordinates: number[][][] } | null }
export interface FcPoint { ts: string; pm10: number; pm10_lo: number; pm10_hi: number; p_exceed: number }
export interface ObsPoint { ts: string; pm10: number }
export interface Site { id: string; name: string; activity: string; developer: string | null; lat: number; lon: number; sensor_status: string; demo: boolean; area_m2: number; source: string; ward_id: string }
export interface Receptor { id: string; name: string; kind: "school" | "hospital" | "housing"; lat: number; lon: number; population: number; source: string }
export interface Station { id: string; name: string; source: string; lat: number; lon: number }
export type TrustBand = "trusted" | "check" | "untrusted";
export interface Audit {
  site_id: string; sensor_id: string; score: number; band: TrustBand; reasons: string[];
  vendor: string | null; has_relay: boolean; simulated: boolean; injected_fault: string | null;
  calibrated_on: string | null; station: string | null; imagery: string | null;
}
export interface WindowRow {
  site_id: string; ts: string; status: Status; exposed_people: number; sensitive_hit: boolean; reason: string;
  // person·µg/m³ this hour, all dust and at receptors given 15 µg/m³ or more; where an Avoid hour's work moves and
  // what that keeps off people
  person_exposure: number; person_exposure_15: number; move_to: string | null; avoided: number; avoided_15: number;
}
export interface PlumeRow { site_id: string; ts: string; geojson: string | null; max_conc: number }
export interface WxRow { ts: string; wind_speed: number; wind_dir: number; blh: number }
// A station's back-trajectory in one of the hours the inspection ranking reads (migration 0028): the sites it passes
// over or near in a likely-spike hour, how far up the line and how far off it.
export interface TrajectoryRow { station_id: string; ts: string; p_exceed: number; geojson: string; sites: { site_id: string; along_m: number; cross_m: number }[] }

const iso = (d: unknown) => new Date(d as string).toISOString();

export async function getWard(wardId?: string): Promise<Ward | null> {
  const r = await q<Ward>("select id, name, center_lat, center_lon, bbox, boundary from wards where id=$1", [wardId ?? await ward()]);
  return r[0] ?? null;
}

// Public site pages pass the site's own ward; console pages use the ward the viewer picked.
export async function getLatestRun(wardId?: string): Promise<Run | null> {
  const r = await q<Run>("select * from latest_run where ward_id=$1", [wardId ?? await ward()]);
  if (!r[0]) return null;
  return { ...r[0], id: Number(r[0].id), issued_at: iso(r[0].issued_at), created_at: iso(r[0].created_at) };
}

export async function getWardForecast(runId: number): Promise<FcPoint[]> {
  const r = await q<FcPoint>(
    "select ts, pm10, pm10_lo, pm10_hi, p_exceed from forecasts where run_id=$1 and station_id='ward' order by ts",
    [runId],
  );
  return r.map((p) => ({ ...p, ts: iso(p.ts) }));
}

// P(24 h mean PM10 > 100) for days 1-3 of the run, per station and for the ward (PRD F3).
export async function getForecastDays(runId: number): Promise<DayRow[]> {
  const r = await q<DayRow>(
    "select station_id, day, starts_at, ends_at, p_exceed from forecast_daily where run_id=$1 order by station_id, day", [runId]);
  return r.map((d) => ({ ...d, starts_at: iso(d.starts_at), ends_at: iso(d.ends_at) }));
}

export async function getStationPeaks(runId: number) {
  return q<{ station_id: string; name: string; peak: number; peak_ts: string; hours_over: number }>(
    `select f.station_id, coalesce(s.name, f.station_id) as name,
            max(f.pm10) as peak,
            (array_agg(f.ts order by f.pm10 desc))[1] as peak_ts,
            count(*) filter (where f.p_exceed >= 0.5)::int as hours_over
       from forecasts f left join stations s on s.id = f.station_id
      where f.run_id=$1 and f.station_id <> 'ward'
      group by f.station_id, s.name order by peak desc`,
    [runId],
  );
}

// `stationIds` are the stations the run used (run.metrics.stations), so the observed line matches the forecast.
export async function getObserved(issuedAt: string, stationIds: string[] | undefined, hours = 48): Promise<ObsPoint[]> {
  const r = await q<ObsPoint>(
    `select date_trunc('hour', r.ts) as ts, avg(r.pm10)::real as pm10
       from readings r join stations s on s.id = r.station_id
      where s.ward_id=$1 and r.ts > $2::timestamptz - make_interval(hours => $3) and r.ts <= $2::timestamptz
        and r.pm10 is not null and ($4::text[] is null or r.station_id = any($4))
      group by 1 order by 1`,
    [await ward(), issuedAt, hours, stationIds ?? null],
  );
  return r.map((p) => ({ ...p, ts: iso(p.ts) }));
}

export async function getSites(): Promise<Site[]> {
  return q<Site>("select id, name, activity, developer, lat, lon, sensor_status, demo, area_m2, source, ward_id from sites where ward_id=$1 and active order by demo, id", [await ward()]);
}

export async function getSite(id: string): Promise<Site | null> {
  const r = await q<Site>("select id, name, activity, developer, lat, lon, sensor_status, demo, area_m2, source, ward_id from sites where id=$1", [id]);
  return r[0] ?? null;
}

// Same rule as the engine (db.RECEPTORS_SQL): real OSM schools and hospitals replace the demo ones once loaded.
export async function getReceptors(): Promise<Receptor[]> {
  return q<Receptor>(
    `select id, name, kind, lat, lon, population, source from receptors r
      where ward_id=$1 and not (source = 'seed' and kind in ('school', 'hospital') and exists (
        select 1 from receptors o where o.ward_id = r.ward_id and o.source = 'osm'))`,
    [await ward()],
  );
}

export async function getStations(ids?: string[]): Promise<Station[]> {
  return q<Station>(
    "select id, name, source, lat, lon from stations where ward_id=$1 and ($2::text[] is null or id = any($2))",
    [await ward(), ids ?? null],
  );
}

export async function getWindows(runId: number, siteId?: string): Promise<WindowRow[]> {
  const r = await q<WindowRow>(
    `select site_id, ts, status, exposed_people, sensitive_hit, reason, person_exposure, person_exposure_15, move_to,
            avoided, avoided_15 from safe_windows
      where run_id=$1 and ($2::text is null or site_id=$2) order by site_id, ts`,
    [runId, siteId ?? null],
  );
  return r.map((w) => ({ ...w, ts: iso(w.ts), move_to: w.move_to ? iso(w.move_to) : null }));
}

export interface SiteExposure {
  site_id: string; name: string; demo: boolean; without_plan: number; with_plan: number; avoided: number; avoided_pct: number | null;
  without_15: number; avoided_15: number; avoided_15_pct: number | null; moved_hours: number; stuck_hours: number;
}

// Person-exposure avoided per site for a run (F7), the most avoidable first.
export async function getExposureAvoided(runId: number, siteId?: string): Promise<SiteExposure[]> {
  return q<SiteExposure>(
    `select e.site_id, s.name, s.demo, e.without_plan, e.with_plan, e.avoided, e.avoided_pct, e.without_15, e.avoided_15,
            e.avoided_15_pct, e.moved_hours, e.stuck_hours
       from exposure_avoided e join sites s on s.id = e.site_id
      where e.run_id=$1 and ($2::text is null or e.site_id=$2) order by e.avoided desc, e.site_id`,
    [runId, siteId ?? null],
  );
}

// Ward totals for a run's real sites, demo sites apart, and what plans accepted from it keep off people
// (view exposure_avoided_ward, migration 0024).
export interface WardExposure {
  sites: number; without_plan: number; with_plan: number; avoided: number; avoided_pct: number | null;
  without_15: number; avoided_15: number; avoided_15_pct: number | null; sites_with_avoid: number;
  moved_hours: number; stuck_hours: number; demo_sites: number; demo_avoided: number;
  accepted_plans: number; accepted_sites: number; accepted_avoided: number; accepted_avoided_15: number;
  without_ward: number; avoided_ward: number; avoided_ward_pct: number | null; // people inside the ward's boundary
}

export async function getWardExposure(runId: number): Promise<WardExposure | null> {
  const r = await q<WardExposure>("select * from exposure_avoided_ward where run_id=$1", [runId]);
  return r[0] ?? null;
}

// What the plans real sites accepted from runs issued in the last `days` days keep off people, if followed.
export async function getAcceptedAvoided(days = 7): Promise<{ avoided: number; avoided_15: number; plans: number }> {
  const r = await q<{ avoided: number; avoided_15: number; plans: number }>(
    `select coalesce(sum(accepted_avoided), 0)::float as avoided, coalesce(sum(accepted_avoided_15), 0)::float as avoided_15,
            coalesce(sum(accepted_plans), 0)::int as plans
       from exposure_avoided_ward where ward_id=$1 and issued_at > now() - make_interval(days => $2)`,
    [await ward(), days],
  );
  return r[0] ?? { avoided: 0, avoided_15: 0, plans: 0 };
}

// Person-exposure at real sites over the last `days` days, as forecast at the time: each site hour from the latest
// run issued before it that worked the metric out. Without the plans, and what following every plan would have
// kept off people.
type PastExposure = { without: number; avoided: number; without_15: number; avoided_15: number; hours: number };
export async function getPastExposure(days = 7): Promise<PastExposure> {
  const r = await q<PastExposure>(
    `with inforce as (
       select distinct on (w.site_id, w.ts) w.ts, w.person_exposure, w.avoided, w.person_exposure_15, w.avoided_15
         from safe_windows w join runs r on r.id = w.run_id join sites s on s.id = w.site_id
        where r.ward_id=$1 and not s.demo and exists (select 1 from exposure_avoided x where x.run_id = r.id)
          and r.issued_at > now() - make_interval(days => $2 + 2) and r.issued_at < w.ts
          and w.ts > now() - make_interval(days => $2) and w.ts <= now()
        order by w.site_id, w.ts, r.issued_at desc, r.id desc)
     select coalesce(sum(person_exposure) filter (where extract(epoch from (ts at time zone 'Asia/Kolkata')::time) / 3600 between 6 and 21), 0)::float as without,
            coalesce(sum(avoided), 0)::float as avoided,
            coalesce(sum(person_exposure_15) filter (where extract(epoch from (ts at time zone 'Asia/Kolkata')::time) / 3600 between 6 and 21), 0)::float as without_15,
            coalesce(sum(avoided_15), 0)::float as avoided_15, count(distinct ts)::int as hours from inforce`,
    [await ward(), days],
  );
  return r[0] ?? { without: 0, avoided: 0, without_15: 0, avoided_15: 0, hours: 0 };
}

export async function getPlumes(runId: number): Promise<PlumeRow[]> {
  const r = await q<PlumeRow>(
    "select site_id, ts, st_asgeojson(geom, 6) as geojson, max_conc from plumes where run_id=$1 order by ts",
    [runId],
  );
  return r.map((p) => ({ ...p, ts: iso(p.ts) }));
}

export async function getTrajectories(runId: number): Promise<TrajectoryRow[]> {
  const r = await q<TrajectoryRow>(
    "select station_id, ts, p_exceed, st_asgeojson(geom, 6) as geojson, sites from back_trajectories where run_id=$1 order by ts, station_id",
    [runId],
  );
  return r.map((t) => ({ ...t, ts: iso(t.ts) }));
}

export async function getWeather(fromTs: string, hours = 48): Promise<WxRow[]> {
  const r = await q<WxRow>(
    `select ts, wind_speed, wind_dir, blh from weather_hourly
      where ward_id=$1 and ts > $2::timestamptz and ts <= $2::timestamptz + make_interval(hours => $3) order by ts`,
    [await ward(), fromTs, hours],
  );
  return r.map((w) => ({ ...w, ts: iso(w.ts) }));
}

export async function getSiteExposures(runId: number, siteId: string) {
  return q<{ receptor_id: string; name: string; kind: string; hours: number; peak: number }>(
    `select e.receptor_id, r.name, r.kind, count(*)::int as hours, max(e.conc) as peak
       from exposures e join receptors r on r.id = e.receptor_id
      where e.run_id=$1 and e.site_id=$2 group by 1,2,3 order by peak desc`,
    [runId, siteId],
  );
}

// Sensor trust (F1) from the run's audit, one row per site that has a sensor.
export async function getAudits(runId: number, siteId?: string): Promise<Audit[]> {
  return q<Audit>(
    `select a.site_id, a.sensor_id, a.score, a.band, a.reasons, n.vendor, n.has_relay, n.simulated, n.injected_fault,
            a.checks->'calibration'->>'on' as calibrated_on, a.checks->'neighbour'->>'station' as station,
            to_char((a.checks->'work_signature'->>'imagery')::date, 'FMDD Mon YYYY') as imagery
       from sensor_audits a join site_sensors n on n.id = a.sensor_id
      where a.run_id=$1 and ($2::text is null or a.site_id=$2) order by a.site_id`,
    [runId, siteId ?? null],
  );
}

export interface RankRow {
  site_id: string; name: string; rank: number; score: number; reasons: string[];
  components: { upwind: number; trust: number; reports: number; unsensored: number; violations: number };
  demo: boolean; source: string; lat: number; lon: number;
  dust_score: number | null; incentive: "top" | "fewer_visits" | null;
}

// The ranked "Inspect today" list (F4) for a run, ordered with the Dust Score incentives (F8).
export async function getRanking(runId: number): Promise<RankRow[]> {
  return q<RankRow>(
    `select r.site_id, s.name, r.rank, r.score, r.reasons, r.components, s.demo, s.source, s.lat, s.lon,
            r.dust_score, r.incentive
       from inspection_rank r join sites s on s.id = r.site_id where r.run_id=$1 order by r.rank`,
    [runId],
  );
}

// A site's reply to a photo request, as the officer recorded it (migration 0027).
export interface PhotoReplyRow { received: boolean; finding: "problem" | "in_order" | null; answered_at: string; width: number | null; height: number | null }
export interface CaseAction {
  id: number; phase: "initial" | "final"; action: string; type: string; route: "auto" | "site" | "L1" | "L2";
  rule: string; reason: string; status: string; at: string | null; deadline: string | null; decided_by: string | null;
  reply: PhotoReplyRow | null;
  site_done_at: string | null; // the site manager marked it done on the plan link (issue #101)
}
export interface CaseRow {
  id: number; site_id: string; site_name: string; demo: boolean; ward_id: string; state: string; triggers: string[]; signals: string[];
  hypotheses: [string, number][]; what_changed: string | null; stop_reason: string | null;
  opened_at: string; updated_at: string; actions: CaseAction[]; history: { state: string; at: string }[];
  explanation: { text: import("./cases").Explanation; model: string; at: string } | null;
}

// Open cases (F12) with their actions, photo replies and state history, the ones waiting on an officer first.
export async function getOpenCases(): Promise<CaseRow[]> {
  const rows = await q<CaseRow>(
    `select c.id, c.site_id, s.name as site_name, s.demo, s.ward_id, c.state, c.triggers, c.signals, c.hypotheses, c.what_changed,
            c.stop_reason, c.opened_at, c.updated_at,
            coalesce((select json_agg(to_jsonb(a) || jsonb_build_object('site_done_at', (select d.at from site_action_done d where d.action_id = a.id), 'reply',
                       (select jsonb_build_object('received', r.received, 'finding', r.finding, 'answered_at', r.answered_at,
                                                  'width', r.width, 'height', r.height)
                          from evidence_replies r where r.action_id = a.id)) order by a.phase desc, a.id)
                        from case_actions a where a.case_id = c.id), '[]') as actions,
            coalesce((select json_agg(json_build_object('state', h.state, 'at', h.at) order by h.at, h.id)
                        from case_states h where h.case_id = c.id), '[]') as history,
            (select json_build_object('text', e.text, 'model', e.model, 'at', e.at)
               from case_explanations e where e.case_id = c.id) as explanation
       from cases c join sites s on s.id = c.site_id
      where c.closed_at is null and s.ward_id=$1
      order by (select count(*) from case_actions a where a.case_id = c.id and a.status='proposed') desc, c.site_id`,
    [await ward()],
  );
  return rows.map((r) => ({ ...r, opened_at: iso(r.opened_at), updated_at: iso(r.updated_at),
                            history: r.history.map((h) => ({ ...h, at: iso(h.at) })) }));
}

// The case file in the PRD's shape, built by Postgres (case_file(), migration 0027) like `dusttrace case-file`.
export async function getCaseFile(id: number): Promise<Record<string, unknown> | null> {
  const r = await q<{ doc: Record<string, unknown> | null }>("select case_file($1) as doc", [id]);
  return r[0]?.doc ?? null;
}

// The photo a site sent in reply to a photo request (behind the console password, like residents' photos).
export async function getSitePhoto(actionId: string): Promise<Buffer | null> {
  const r = await q<{ jpeg: Buffer }>("select jpeg from evidence_replies where action_id=$1 and received", [actionId]);
  return r[0]?.jpeg ?? null;
}

// An officer's inspection; `at` is when they tapped, `received_at` when the server got it (null before issue #70).
export interface Inspection {
  id: number; site_id: string; site_name: string; outcome: string; note: string | null; officer: string | null; at: string;
  received_at: string | null; photo: { width: number; height: number } | null;
}

const INSPECTION_SQL = `select i.id::int, i.site_id, s.name as site_name, i.outcome, i.note, i.officer, i.at, i.received_at,
            case when p.inspection_id is null then null else json_build_object('width', p.width, 'height', p.height) end as photo
       from inspections i join sites s on s.id = i.site_id left join inspection_photos p on p.inspection_id = i.id`;
const inspection = (x: Inspection): Inspection => ({ ...x, at: iso(x.at), received_at: x.received_at ? iso(x.received_at) : null });

export async function getRecentInspections(limit = 10): Promise<Inspection[]> {
  const r = await q<Inspection>(`${INSPECTION_SQL} where s.ward_id=$1 order by i.at desc, i.id desc limit $2`, [await ward(), limit]);
  return r.map(inspection);
}

export async function getSiteInspections(siteId: string, limit = 10): Promise<Inspection[]> {
  const r = await q<Inspection>(`${INSPECTION_SQL} where i.site_id=$1 order by i.at desc, i.id desc limit $2`, [siteId, limit]);
  return r.map(inspection);
}

// The latest outcome logged today (IST) at each of the ward's sites.
export async function getLoggedToday(): Promise<Record<string, { outcome: string; at: string }>> {
  const r = await q<{ site_id: string; outcome: string; at: string }>(
    `select distinct on (i.site_id) i.site_id, i.outcome, i.at
       from inspections i join sites s on s.id = i.site_id
      where s.ward_id=$1 and i.at >= (date_trunc('day', now() at time zone 'Asia/Kolkata') at time zone 'Asia/Kolkata')
      order by i.site_id, i.at desc, i.id desc`,
    [await ward()]);
  return Object.fromEntries(r.map((x) => [x.site_id, { outcome: x.outcome, at: iso(x.at) }]));
}

export async function getInspectionPhoto(inspectionId: string): Promise<Buffer | null> {
  const r = await q<{ jpeg: Buffer }>("select jpeg from inspection_photos where inspection_id=$1", [inspectionId]);
  return r[0]?.jpeg ?? null;
}

// Actions on each site's open case that wait on the ward officer (route L1).
export async function getOfficerActions(): Promise<{ site_id: string; action: string; rule: string; status: string }[]> {
  return q(
    `select c.site_id, a.action, a.rule, a.status from case_actions a join cases c on c.id = a.case_id
      where c.closed_at is null and a.phase='final' and a.route='L1' and a.status in ('proposed','approved','requested')
      order by c.site_id, a.id`,
  );
}

export interface DustScore {
  site_id: string; score: number; band: "good" | "fair" | "poor"; notes: string[];
  components: { trust: number; spikes: number; windows: number; reports: number; inspections: number };
}

export async function getDustScores(runId: number, siteId?: string): Promise<DustScore[]> {
  return q<DustScore>(
    `select site_id, score, band, components, notes from dust_scores where run_id=$1 and ($2::text is null or site_id=$2)
      order by site_id`,
    [runId, siteId ?? null],
  );
}

// Active sites with a Dust Score in the run: only what the public shape (publicScores) keeps is selected.
export async function getScoredSites(runId: number) {
  return q<{ site_id: string; name: string; score: number; band: string; demo: boolean; lat: number; lon: number }>(
    `select d.site_id, s.name, d.score, d.band, s.demo, s.lat, s.lon from dust_scores d join sites s on s.id = d.site_id
      where d.run_id=$1 and s.active order by s.demo, s.id`,
    [runId],
  );
}

// Real stations (not seed placeholders) that have measured PM10, nearest to the site first, each with its
// newest measured hour and the newest hour its ward's latest run filled from CAMS (issue #28).
export async function getStationPm(siteId: string): Promise<StationPmRow[]> {
  const rows = await q<StationPmRow>(
    `select st.name as station, st_distance(st.geom, s.geom)::float as metres, m.ts as measured_ts, m.pm10::float as measured_pm10,
            (lr.metrics #>> array['filled', 'corrections', st.id, 'latest', 'ts'])::timestamptz as filled_ts,
            (lr.metrics #>> array['filled', 'corrections', st.id, 'latest', 'pm10'])::float as filled_pm10
       from sites s
       join stations st on st.source <> 'seed'
       join lateral (select r.ts, r.pm10 from readings r where r.station_id = st.id and not r.synthetic and r.pm10 is not null
                      order by r.ts desc limit 1) m on true
       left join latest_run lr on lr.ward_id = st.ward_id
      where s.id = $1
      order by metres`,
    [siteId],
  );
  return rows.map((r) => ({ ...r, measured_ts: r.measured_ts && iso(r.measured_ts), filled_ts: r.filled_ts && iso(r.filled_ts) }));
}

// Reports from one device: in the last hour, and today for the same site (or for places with no site).
export async function countReports(ipHash: string, siteId: string | null): Promise<{ lastHour: number; sameSiteToday: number }> {
  const r = await q<{ last_hour: number; same_site: number }>(
    `select count(*) filter (where at > now() - interval '1 hour')::int as last_hour,
            count(*) filter (where site_id is not distinct from $2)::int as same_site
       from citizen_reports where ip_hash=$1 and at > now() - interval '1 day'`,
    [ipHash, siteId],
  );
  return { lastHour: r[0]?.last_hour ?? 0, sameSiteToday: r[0]?.same_site ?? 0 };
}

// The pilot ward a position falls in (its real boundary, else its box), or null outside them all.
export async function wardAt(lat: number, lon: number): Promise<string | null> {
  const r = await q<{ id: string }>(
    `select id from wards where case when boundary is not null
        then st_contains(st_setsrid(st_geomfromgeojson(boundary::text), 4326), st_setsrid(st_makepoint($2, $1), 4326))
        else $2 between bbox[1] and bbox[3] and $1 between bbox[2] and bbox[4] end
      order by id limit 1`, [lat, lon]);
  return r[0]?.id ?? null;
}

export interface CitizenReport {
  id: number; kind: string; note: string | null; status: "new" | "verified" | "rejected"; at: string; reviewed_at: string | null;
  site_id: string | null; site_name: string | null; lat: number | null; lon: number | null; accuracy_m: number | null;
  // label and confidence: the photo model's, once it has run (issue #74); tried: it ran, even if it could not read
  // the photo; correct: an officer's mark on the label
  photo: { width: number; height: number; label: string | null; confidence: number | null; tried: boolean; correct: boolean | null } | null;
}

// Residents' reports in the ward: the new ones waiting on an officer, or the latest decided ones.
export async function getReports(status: "new" | "reviewed", limit = 50): Promise<CitizenReport[]> {
  const r = await q<CitizenReport>(
    `select c.id::int, c.kind, c.note, c.status, c.at, c.reviewed_at, c.site_id, s.name as site_name, c.lat, c.lon, c.accuracy_m,
            case when p.report_id is null then null else json_build_object('width', p.width, 'height', p.height,
              'label', p.label, 'confidence', p.label_confidence, 'tried', p.labelled_at is not null,
              'correct', m.correct) end as photo
       from citizen_reports c left join sites s on s.id = c.site_id left join report_photos p on p.report_id = c.id
       left join photo_label_marks m on m.report_id = c.id
      where c.ward_id=$1 and (case when $2 = 'new' then c.status = 'new' else c.status <> 'new' end)
      order by coalesce(c.reviewed_at, c.at) desc, c.id desc limit $3`,
    [await ward(), status, limit]);
  return r.map((x) => ({ ...x, at: iso(x.at), reviewed_at: x.reviewed_at ? iso(x.reviewed_at) : null }));
}

// Officers' marks on the photo model's labels (issue #74), per label, for the model that labelled the latest
// photo. Marks from both wards count: it is one model.
export async function getLabelMarks(): Promise<{ model: string | null; counts: MarkCount[] }> {
  const [cur] = await q<{ model: string }>(
    "select label_model as model from report_photos where labelled_at is not null order by labelled_at desc limit 1");
  if (!cur) return { model: null, counts: [] };
  const counts = await q<MarkCount>(
    `select label, count(*)::int as marks, (count(*) filter (where correct))::int as "right"
       from photo_label_marks where label_model=$1 group by label`, [cur.model]);
  return { model: cur.model, counts };
}

// Places residents reported where no site is registered: not-rejected reports from the last 7 days, grouped.
export async function getReportedPlaces(wardId?: string): Promise<Place[]> {
  const r = await q<{ id: number; lat: number; lon: number; at: string; kind: string; photo: boolean }>(
    `select c.id::int, c.lat, c.lon, c.at, c.kind, exists (select 1 from report_photos p where p.report_id = c.id) as photo
       from citizen_reports c
      where c.ward_id=$1 and c.site_id is null and c.status <> 'rejected' and c.at > now() - make_interval(days => $2)`,
    [wardId ?? await ward(), PLACE_DAYS]);
  return groupReports(r.map((x) => ({ ...x, at: iso(x.at) })));
}

export async function getPhoto(reportId: string): Promise<Buffer | null> {
  const r = await q<{ jpeg: Buffer }>("select jpeg from report_photos where report_id=$1", [reportId]);
  return r[0]?.jpeg ?? null;
}

export async function getLastAcceptance(siteId: string): Promise<{ accepted_at: string; run_id: number | null } | null> {
  const r = await q<{ accepted_at: string; run_id: number | null }>(
    "select accepted_at, run_id from plan_acceptances where site_id=$1 order by accepted_at desc limit 1", [siteId]);
  return r[0] ? { ...r[0], accepted_at: iso(r[0].accepted_at) } : null;
}

export interface AlertRow { id: number; kind: "critical" | "action" | "node" | "receptor" | "sensor"; site_id: string | null; case_id: number | null; title: string; action: string; demo: boolean }

export async function getAlerts(runId: number): Promise<AlertRow[]> {
  return q<AlertRow>(
    `select a.id, a.kind, a.site_id, a.case_id, a.title, a.action, coalesce(s.demo, false) as demo
       from alerts a left join sites s on s.id = a.site_id where a.run_id=$1
      order by array_position(array['node','critical','action','receptor','sensor'], a.kind), a.site_id, a.node_id`,
    [runId],
  );
}

// Channels that sent this ward an alert in the last 24 h (issue #92).
export async function getAlertChannels(): Promise<string[]> {
  const r = await q<{ channel: string }>(
    "select distinct channel from alert_deliveries where ward_id=$1 and ok and at > now() - interval '24 hours' order by channel",
    [await ward()]);
  return r.map((x) => x.channel);
}

// Raw numbers behind the overview KPI tiles (F11).
export async function getKpis(run: Run): Promise<import("./kpi").KpiRaw> {
  const r = await q<{ spike: number | null; holding: number; untrusted: number; decisions: number; reports: number }>(
    `select
       (select max(p_exceed) from forecasts where run_id=$1 and station_id='ward'
          and (ts at time zone 'Asia/Kolkata')::date = ($2::timestamptz at time zone 'Asia/Kolkata')::date + 1) as spike,
       (select count(distinct site_id)::int from safe_windows where run_id=$1 and status='avoid'
          and ts <= $2::timestamptz + interval '24 hours'
          and extract(hour from ts at time zone 'Asia/Kolkata') between 6 and 21) as holding,
       (select count(*)::int from sensor_audits where run_id=$1 and band='untrusted') as untrusted,
       (select count(*)::int from case_actions a join cases c on c.id = a.case_id
          where c.closed_at is null and a.phase='final' and a.status='proposed') as decisions,
       (select count(*)::int from citizen_reports cr where cr.ward_id=$3 and cr.status='new') as reports`,
    [run.id, run.issued_at, await ward()],
  );
  const x = r[0];
  return { spike_p_tomorrow: x.spike == null ? null : Number(x.spike), sites_holding: x.holding, untrusted: x.untrusted,
           decisions: x.decisions, new_reports: x.reports };
}

// F1 is null when the window measured nothing above 100 and nothing was called.
type BtBucket = { n: number; mae_model: number; mae_persistence: number; f1_exceed_model: number | null; f1_exceed_persistence: number | null; coverage_10_90: number; exceed_rate: number };
export type BtDay = { n: number; exceed_days: number; hits: number; misses: number; false_alarms: number; f1_model: number | null; f1_persistence: number | null; brier: number };
export interface Backtest {
  id: number; created_at: string; data_mode: string; stations: string[]; train_end: string; test_end: string; origins: number;
  metrics: Record<string, BtBucket>;
  daily: { ward?: Record<string, BtDay>; stations?: Record<string, BtDay>;
           window?: { ward_days: number; ward_exceed_days: number; station_days: number; station_exceed_days: number } } | null;
  spike_day: { day: string; actual_mean: number; issued_at: string | null; lead_hours?: number; forecast_mean?: number; p_exceed_max?: number; flagged?: boolean } | null;
  replays: Replays | null; // null for back-tests stored before the replays (migration 0028)
  note: string | null;
}

export async function getLatestBacktest(kind: "standard" | "outage_replay" = "standard"): Promise<Backtest | null> {
  const r = await q<Backtest>(
    `select id, created_at, data_mode, stations, train_end, test_end, origins, metrics, spike_day, daily, replays, note
       from backtests where ward_id=$1 and kind=$2 order by created_at desc limit 1`, [await ward(), kind]);
  return r[0] ? { ...r[0], created_at: iso(r[0].created_at), train_end: iso(r[0].train_end), test_end: iso(r[0].test_end) } : null;
}

export interface InputTrial { id: number; created_at: string; data_mode: string; origins: number; train_end: string; test_end: string;
  change: Partial<Record<string, InputChange>>; note: string | null }

// The trial runs follow: the latest on real data (`backtest --compare-inputs`, issue #55), else the latest of any kind.
export async function getInputTrial(): Promise<InputTrial | null> {
  const r = await q<InputTrial>(
    `select id, created_at, data_mode, origins, train_end, test_end, coalesce(metrics->'change', '{}'::jsonb) as change, note
       from backtests where ward_id=$1 and kind='inputs' order by data_mode = 'live' desc, created_at desc limit 1`, [await ward()]);
  return r[0] ? { ...r[0], created_at: iso(r[0].created_at), train_end: iso(r[0].train_end), test_end: iso(r[0].test_end) } : null;
}

export interface Candidate { id: number; lat: number; lon: number; area_m2: number; site_id: string | null; scene_before: string; scene_after: string; found_at: string }

// Sentinel-2 change (F2): candidates not on the site list, largest first.
export async function getCandidates(limit = 8): Promise<{ unmatched: Candidate[]; matched: string[]; total: number }> {
  const rows = await q<Candidate>(
    `select id, lat, lon, area_m2, site_id, scene_before, scene_after, found_at from site_candidates
      where ward_id=$1 and status <> 'rejected' order by area_m2 desc`, [await ward()]);
  return {
    unmatched: rows.filter((r) => !r.site_id).slice(0, limit),
    matched: [...new Set(rows.filter((r) => r.site_id).map((r) => r.site_id as string))].sort(),
    total: rows.length,
  };
}

// How the latest Sentinel-2 discovery run scored against its reference (F2, migration 0028).
export async function getDiscoveryScore(): Promise<DiscoveryScore | null> {
  const r = await q<DiscoveryScore>(
    `select ran_at, scene_before, scene_after, reference, candidates, near_osm, near_confirmed, rejected, unchecked, osm_sites,
            osm_found, precision, recall
       from discovery_runs where ward_id=$1 order by ran_at desc, id desc limit 1`, [await ward()]);
  return r[0] ? { ...r[0], ran_at: iso(r[0].ran_at) } : null;
}

export interface DataCheck {
  id: number; run_id: number; checked_at: string; ok: boolean;
  shares: { hours: number; real: number; filled: number; synthetic: number };
  stations: { station_id: string; name?: string; newest: string | null; age_h: number | null; status: "fresh" | "stale" | "silent" }[];
  cams: Record<string, { hours: number; mae: number; bias: number; r: number | null; from?: string; to?: string }>;
  sources: { weather_live: number; receptors_osm: number; housing_osm?: number; sites_real: number; satellite_scene: string | null;
             satellite_found_at: string | null; run_issued_at: string; data_mode: string };
  problems: string[];
}

// The latest data check (issue #29), with station names joined in.
export async function getLatestDataCheck(): Promise<DataCheck | null> {
  const r = await q<DataCheck>(
    `select id, run_id, checked_at, ok, shares, stations, cams, sources, problems
       from data_checks where ward_id=$1 order by id desc limit 1`, [await ward()]);
  if (!r[0]) return null;
  const names = Object.fromEntries((await q<{ id: string; name: string }>(
    "select id, name from stations where ward_id=$1", [await ward()])).map((s) => [s.id, s.name]));
  const c = r[0];
  return { ...c, run_id: Number(c.run_id), checked_at: iso(c.checked_at),
           stations: c.stations.map((s) => ({ ...s, name: names[s.station_id] ?? s.station_id })) };
}

export interface Verification {
  id: number; site_id: string; site_name: string; demo: boolean; action: string; station: string | null; window_start: string;
  during: number | null; baseline: number | null; change_pct: number | null; days: number;
  verdict: "drop" | "no_drop" | "insufficient"; note: string | null;
}
// Verify (F12, issue #33): recent checks of whether PM10 fell after an action; and every dust-cutting fix the agent
// sent in the ward, with its case's top cause (as it stood when checked, else now) and its check, for fixes per cause.
export async function getVerifications(limit = 12): Promise<{ recent: Verification[]; fixes: FixRow[] }> {
  const recent = await q<Verification>(
    `select v.id, v.site_id, s.name as site_name, s.demo, v.action, st.name as station, v.window_start, v.during, v.baseline,
            v.change_pct, v.days, v.verdict, v.note
       from verifications v join sites s on s.id = v.site_id left join stations st on st.id = v.station_id
      where s.ward_id=$1 order by v.checked_at desc, v.id desc limit $2`, [await ward(), limit]);
  const fixes = await q<FixRow>(
    `select a.action, coalesce(v.cause, c.hypotheses->0->>0) as cause, v.verdict, v.change_pct::float as change_pct
       from case_actions a join cases c on c.id = a.case_id join sites s on s.id = c.site_id
       left join verifications v on v.action_id = a.id
      where s.ward_id=$1 and a.phase='final' and a.action = any($2) and a.status in ('done', 'sent', 'approved')`,
    [await ward(), FIX_ACTIONS]);
  return { recent: recent.map((r) => ({ ...r, window_start: iso(r.window_start) })), fixes };
}

export interface WeeklyData {
  forecast: { ts: string; p: number }[];
  observed: { ts: string; pm10: number }[];
  actions: { rule: string; action: string }[];
  inspections: { outcome: string }[];
  scores: { site_id: string; name: string; score: number; band: string; demo: boolean }[];
  checks: { verdict: string }[];
  real_hours: number; filled_or_synthetic_hours: number;
}

// Weekly ward report (F5, issue #37): the last 7 days. The forecast for each hour is the one issued
// at least 12 hours ahead (a day-ahead call); observed is the ward mean of measured station readings.
export async function getWeeklyData(): Promise<WeeklyData> {
  const [forecast, observed, actions, inspections, run, checks, mix] = await Promise.all([
    q<{ ts: string; p: number }>(
      `select distinct on (f.ts) f.ts, f.p_exceed as p from forecasts f join runs r on r.id = f.run_id
        where r.ward_id=$1 and f.station_id='ward' and f.ts > now() - interval '7 days' and f.ts <= now()
          and r.issued_at <= f.ts - interval '12 hours'
        order by f.ts, r.issued_at desc`, [await ward()]),
    q<{ ts: string; pm10: number }>(
      `select r.ts, avg(r.pm10)::float as pm10 from readings r join stations s on s.id = r.station_id
        where s.ward_id=$1 and not r.synthetic and r.pm10 is not null and r.ts > now() - interval '7 days'
        group by r.ts order by r.ts`, [await ward()]),
    q<{ rule: string; action: string }>(
      `select a.rule, a.action from case_actions a join cases c on c.id = a.case_id join sites s on s.id = c.site_id
        where s.ward_id=$1 and a.phase='final' and a.created_at > now() - interval '7 days'`, [await ward()]),
    q<{ outcome: string }>(
      `select i.outcome from inspections i join sites s on s.id = i.site_id where s.ward_id=$1 and i.at > now() - interval '7 days'`, [await ward()]),
    getLatestRun(),
    q<{ verdict: string }>(
      `select v.verdict from verifications v join sites s on s.id = v.site_id where s.ward_id=$1 and v.checked_at > now() - interval '7 days'`, [await ward()]),
    q<{ real: number; other: number }>(
      `select count(*) filter (where not r.synthetic)::int as real, count(*) filter (where r.synthetic)::int as other
         from readings r join stations s on s.id = r.station_id where s.ward_id=$1 and r.ts > now() - interval '7 days'`, [await ward()]),
  ]);
  const scores = run ? await q<{ site_id: string; name: string; score: number; band: string; demo: boolean }>(
    `select d.site_id, s.name, d.score, d.band, s.demo from dust_scores d join sites s on s.id = d.site_id
      where d.run_id=$1 order by d.score`, [run.id]) : [];
  return {
    forecast: forecast.map((x) => ({ ts: iso(x.ts), p: Number(x.p) })),
    observed: observed.map((x) => ({ ts: iso(x.ts), pm10: Number(x.pm10) })),
    actions, inspections, scores, checks,
    real_hours: mix[0]?.real ?? 0, filled_or_synthetic_hours: mix[0]?.other ?? 0,
  };
}

export interface MapNode { id: string; name: string; lat: number; lon: number; last_seen_at: string | null; pm10: number | null; status: "live" | "silent" }

// DustTrace Nodes (F9) in the ward, with each one's latest hourly PM10 from the last 3 hours.
export async function getNodes(): Promise<MapNode[]> {
  const rows = await q<Omit<MapNode, "status">>(
    `select n.id, n.name, n.lat, n.lon, n.last_seen_at,
            (select h.pm10 from node_hourly h where h.node_id = n.id and h.ts > now() - interval '3 hours'
              order by h.ts desc limit 1)::float as pm10
       from nodes n where n.ward_id=$1 and n.active order by n.id`, [await ward()]);
  const now = new Date();
  return rows.map((r) => {
    const last_seen_at = r.last_seen_at ? iso(r.last_seen_at) : null;
    return { ...r, last_seen_at, status: nodeStatus(last_seen_at, now) };
  });
}

// Run log (issue #99): the ward's latest runs and what each did, from what it left behind. A step that runs after the
// forecast row is written (alerts to phones, AI notes, case changes) is counted up to the next run of the same ward.
export async function getRunLog(limit = 24): Promise<import("./runLog").RunLogRow[]> {
  const rows = await q<import("./runLog").RunLogRow>(
    `with r as (
       select id, ward_id, created_at, issued_at, data_mode, metrics,
              coalesce(lead(created_at) over w, now()) as next_at,
              coalesce(lag(created_at) over w, created_at - interval '1 hour') as prev_at
         from runs where ward_id=$1 window w as (partition by ward_id order by created_at)
        order by created_at desc limit $2)
     select r.id, r.created_at, r.issued_at, r.data_mode,
            case when jsonb_typeof(r.metrics->'stations') = 'array' then jsonb_array_length(r.metrics->'stations') else 0 end as stations,
            r.metrics->>'newest_real_reading' as newest_real,
            coalesce((r.metrics#>>'{filled,hours}')::int, 0) as filled_hours,
            coalesce((r.metrics->>'weather_hours')::int, 0) as weather_hours,
            coalesce((r.metrics->>'forecast_hours')::int, 0) as forecast_hours,
            (r.metrics->>'mae_model')::float as mae_model, (r.metrics->>'mae_persistence')::float as mae_persistence,
            coalesce((r.metrics#>>'{verified,checked}')::int, 0) as checked, coalesce((r.metrics#>>'{verified,drop}')::int, 0) as drops,
            (select count(*)::int from dust_scores d where d.run_id = r.id) as scores,
            (select count(*)::int from alerts a where a.run_id = r.id) as alerts,
            (select count(*)::int from cases c where c.opened_run_id = r.id) as opened,
            (select count(*)::int from citizen_reports cr join sites s on s.id = cr.site_id
              where s.ward_id = r.ward_id and cr.at >= r.prev_at and cr.at < r.created_at) as reports_in,
            coalesce((select json_agg(json_build_object('case_id', h.case_id, 'site_id', c.site_id, 'site_name', s.name,
                                                        'state', h.state, 'reason', h.reason) order by h.at)
                        from case_states h join cases c on c.id = h.case_id join sites s on s.id = c.site_id
                       where h.run_id = r.id), '[]') as changes,
            coalesce((select json_agg(json_build_object('title', d.title, 'channel', d.channel, 'ok', d.ok) order by d.at)
                        from alert_deliveries d where d.ward_id = r.ward_id and d.at >= r.created_at and d.at < r.next_at), '[]') as phones,
            coalesce((select json_agg(json_build_object('case_id', e.case_id, 'headline', e.text->>'headline') order by e.at)
                        from case_explanations e join cases c on c.id = e.case_id join sites s on s.id = c.site_id
                       where s.ward_id = r.ward_id and e.at >= r.created_at and e.at < r.next_at), '[]') as notes
       from r order by r.created_at desc`,
    [await ward(), limit],
  );
  return rows.map((x) => ({ ...x, id: Number(x.id), created_at: iso(x.created_at), issued_at: iso(x.issued_at),
    newest_real: x.newest_real ? iso(x.newest_real) : null }));
}

// What the agent asked of a site (issue #101): the final actions on its open case, with the site's reply if any.
export async function getSiteAsks(siteId: string): Promise<import("./plan").SiteAsk[]> {
  const rows = await q<import("./plan").SiteAsk>(
    `select a.id, a.action, a.rule, a.reason, a.route, a.phase, a.at, d.at as done_at
       from case_actions a join cases c on c.id = a.case_id left join site_action_done d on d.action_id = a.id
      where c.site_id = $1 and c.closed_at is null and a.phase = 'final' and a.route = 'site'`,
    [siteId],
  );
  return rows.map((r) => ({ ...r, id: Number(r.id), at: r.at ? iso(r.at) : null, done_at: r.done_at ? iso(r.done_at) : null }));
}
