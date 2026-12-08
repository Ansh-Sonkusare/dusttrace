"""Postgres access (works with Supabase or local PostGIS)."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

import pandas as pd
import psycopg

from .agent import settle
from .config import REPO_ROOT

MIGRATIONS = REPO_ROOT / "supabase" / "migrations"


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, autocommit=False)


MIGRATE_LOCK = 7_235_101  # any fixed number: every init-db takes the same advisory lock
MIGRATE_TRIES = 6


def migrate(conn: psycopg.Connection, force: bool = False) -> list[str]:
    """Apply the migrations that are new or changed since they were last applied, in one transaction, and
    return their names. Every job runs init-db; re-running every file took exclusive table locks each time,
    which queued behind long reads and blocked every reader behind them. Each file stays safe to re-run
    (`force` re-applies them all). Jobs that start at once queue on an advisory lock, and a migration that
    waits on a table lock gives up after 20 s and tries again rather than holding readers up."""
    files = [(f.name, f.read_text(encoding="utf-8")) for f in sorted(Path(MIGRATIONS).glob("*.sql"))]
    for attempt in range(1, MIGRATE_TRIES + 1):
        try:
            conn.execute("select pg_advisory_xact_lock(%s)", (MIGRATE_LOCK,))
            conn.execute("set local lock_timeout = '20s'")
            if conn.execute("select to_regclass('public.dusttrace_migrations')").fetchone()[0] is None:
                conn.execute("""create table dusttrace_migrations (name text primary key, checksum text not null,
                                                                  applied_at timestamptz not null default now())""")
                conn.execute("alter table dusttrace_migrations enable row level security")
            done = dict(conn.execute("select name, checksum from dusttrace_migrations").fetchall())
            applied = []
            for name, sql in files:
                checksum = hashlib.sha256(sql.encode()).hexdigest()
                if not force and done.get(name) == checksum:
                    continue
                conn.execute(sql)
                conn.execute("""insert into dusttrace_migrations (name, checksum) values (%s, %s)
                                on conflict (name) do update set checksum=excluded.checksum, applied_at=now()""",
                             (name, checksum))
                applied.append(name)
            conn.commit()
            return applied
        except psycopg.errors.LockNotAvailable:
            conn.rollback()
            if attempt == MIGRATE_TRIES:
                raise
            time.sleep(5 * attempt)
    return []


def upsert_seed(conn: psycopg.Connection, seed: dict) -> None:
    w = seed["ward"]
    conn.execute(
        """insert into wards (id, name, center_lat, center_lon, bbox, boundary) values (%s,%s,%s,%s,%s,%s)
           on conflict (id) do update set name=excluded.name, center_lat=excluded.center_lat,
           center_lon=excluded.center_lon, bbox=excluded.bbox, boundary=excluded.boundary""",
        (w["id"], w["name"], w["center_lat"], w["center_lon"], w["bbox"],
         json.dumps(w["boundary"]) if w.get("boundary") else None),
    )
    for s in seed["stations"]:
        upsert_station(conn, {**s, "source": "seed"}, w["id"])
    for s in seed["sites"]:
        conn.execute(
            """insert into sites (id, name, activity, developer, lat, lon, ward_id, area_m2, sensor_status, demo)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,true)
               on conflict (id) do update set name=excluded.name, activity=excluded.activity,
               developer=excluded.developer, lat=excluded.lat, lon=excluded.lon, area_m2=excluded.area_m2,
               sensor_status=excluded.sensor_status""",
            (s["id"], s["name"], s["activity"], s.get("developer"), s["lat"], s["lon"], w["id"],
             s.get("area_m2", 5000), s.get("sensor_status", "unknown")),
        )
    for s in seed["sites"]:
        sn = s.get("sensor")
        if sn:
            conn.execute(
                """insert into site_sensors (id, site_id, vendor, has_relay, simulated, injected_fault)
                   values (%s,%s,%s,%s,true,%s)
                   on conflict (id) do update set site_id=excluded.site_id, vendor=excluded.vendor,
                   has_relay=excluded.has_relay, injected_fault=excluded.injected_fault""",
                (sn["id"], s["id"], sn.get("vendor"), bool(sn.get("relay")), sn.get("fault", "none")),
            )
    upsert_receptors(conn, [{**r, "source": "seed"} for r in seed["receptors"]], w["id"])
    conn.commit()


def upsert_sites(conn, sites: list[dict], ward_id: str) -> int:
    """Real construction sites (OSM, or satellite candidates an officer confirmed). Never demo.

    Their monitor feed isn't connected, so sensor_status is 'not_connected'. A refresh updates the
    name, shape and position but keeps any status an officer has set since.
    """
    for s in sites:
        conn.execute(
            """insert into sites (id, name, activity, developer, lat, lon, ward_id, area_m2, sensor_status, demo, source)
               values (%s,%s,%s,%s,%s,%s,%s,%s,'not_connected',false,%s)
               on conflict (id) do update set name=excluded.name, activity=excluded.activity,
               lat=excluded.lat, lon=excluded.lon, area_m2=excluded.area_m2, active=true, updated_at=now()""",
            (s["id"], s["name"], s["activity"], s.get("developer"), s["lat"], s["lon"], ward_id,
             s.get("area_m2", 5000), s.get("source", "osm")),
        )
    return len(sites)


def add_node(conn, n: dict, ward_id: str) -> str:
    """Provision a DustTrace Node, or rotate its key. Returns the key: shown once, stored only as SHA-256."""
    key = secrets.token_urlsafe(32)
    conn.execute(
        """insert into nodes (id, ward_id, name, host_kind, receptor_id, site_id, lat, lon, key_hash)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
           on conflict (id) do update set ward_id=excluded.ward_id, name=excluded.name, host_kind=excluded.host_kind,
           receptor_id=excluded.receptor_id, site_id=excluded.site_id, lat=excluded.lat, lon=excluded.lon,
           key_hash=excluded.key_hash, active=true""",
        (n["id"], ward_id, n["name"], n["host_kind"], n.get("receptor_id"), n.get("site_id"), n["lat"], n["lon"],
         hashlib.sha256(key.encode()).hexdigest()),
    )
    return key


def hot_node_sites(conn, ward_id: str, now, hours: int = 6, threshold: float = 100.0,
                   kinds: list[str] | None = None) -> set[str]:
    """Sites whose plume, in the forecast in force at the time, reached a receptor in an hour when that
    receptor's DustTrace Node read PM10 above the threshold, within the last few hours. `kinds` limits
    it to nodes hosted by those kinds of place (a school or hospital node is a D-rule trigger)."""
    rows = conn.execute("""select distinct e.site_id
                             from nodes n
                             join node_hourly h on h.node_id = n.id
                             join exposures e on e.receptor_id = n.receptor_id and e.ts = h.ts
                            where n.ward_id=%s and n.active and h.ts > %s and h.ts <= %s and h.pm10 > %s
                              and (%s::text[] is null or n.host_kind = any(%s::text[]))
                              and e.run_id = (select r.id from runs r where r.ward_id = n.ward_id and r.issued_at < h.ts
                                               order by r.issued_at desc, r.id desc limit 1)""",
                        (ward_id, (now - pd.Timedelta(hours=hours)).to_pydatetime(), now.to_pydatetime(), threshold,
                         kinds, kinds)).fetchall()
    return {r[0] for r in rows}


NODE_HOUR_MINUTES = 45  # a node sends a reading a minute; like the usual 75% rule for an hourly mean, 45 of 60


def school_node_hours(conn, ward_id: str, now) -> list[dict]:
    """Each active DustTrace Node at a school or hospital with its PM10 in the last complete hour before `now`, when at
    least NODE_HOUR_MINUTES of its minute readings arrived: the hour still running, or a few readings, can't stand for
    the hour. The place is its receptor, else the node."""
    rows = conn.execute("""select n.id, n.name, coalesce(r.name, n.name), n.host_kind, h.ts, h.pm10
                             from nodes n join node_hourly h on h.node_id = n.id
                             left join receptors r on r.id = n.receptor_id
                            where n.ward_id=%s and n.active and n.host_kind in ('school', 'hospital')
                              and h.ts = %s and h.minutes >= %s
                            order by n.id""",
                        (ward_id, (now - pd.Timedelta(hours=1)).to_pydatetime(), NODE_HOUR_MINUTES)).fetchall()
    return [{"node_id": r[0], "name": r[1], "place": r[2], "host_kind": r[3], "ts": pd.Timestamp(r[4]), "pm10": float(r[5])}
            for r in rows]


def upsert_station(conn, s: dict, ward_id: str) -> None:
    meta = {k: v for k, v in s.items() if k in ("sensors", "provider")}
    conn.execute(
        # A station belongs to the ward whose centre is nearest, whichever ward's search found it.
        """insert into stations (id, name, source, lat, lon, ward_id, meta)
           values (%s,%s,%s,%s,%s, coalesce((
             select w.id from wards w
              order by power(w.center_lat - %s, 2) + power((w.center_lon - %s) * cos(radians(%s)), 2), w.id
              limit 1), %s), %s)
           on conflict (id) do update set name=excluded.name, lat=excluded.lat, lon=excluded.lon,
           meta=excluded.meta, ward_id=excluded.ward_id""",
        (s["id"], s["name"], s["source"], s["lat"], s["lon"], s["lat"], s["lon"], s["lat"], ward_id, json.dumps(meta)),
    )


def upsert_receptors(conn, recs: list[dict], ward_id: str) -> None:
    for r in recs:
        conn.execute(
            """insert into receptors (id, name, kind, lat, lon, ward_id, population, source)
               values (%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (id) do update set name=excluded.name, kind=excluded.kind, lat=excluded.lat,
               lon=excluded.lon, population=excluded.population, source=excluded.source""",
            (r["id"], r["name"], r["kind"], r["lat"], r["lon"], ward_id, r.get("population", 500),
             r.get("source", "seed")),
        )


# Real OSM receptors replace the demo ones once loaded: OSM schools and hospitals replace the demo
# schools and hospitals, and census-based OSM housing (issue #31) replaces the demo housing.
RECEPTORS_SQL = """select id, name, kind, lat, lon, population, source from receptors r
  where ward_id=%s and not (source = 'seed' and exists (
    select 1 from receptors o where o.ward_id = r.ward_id and o.source = 'osm'
       and (o.kind = 'housing') = (r.kind = 'housing')))
  order by id"""


def replace_osm_housing(conn, recs: list[dict], ward_id: str) -> None:
    """Upsert the estimated housing cells and drop cells that no longer qualify."""
    upsert_receptors(conn, recs, ward_id)
    conn.execute("""delete from receptors where ward_id=%s and source='osm' and kind='housing'
                    and not (id = any(%s))""", (ward_id, [r["id"] for r in recs]))


def read_receptors(conn, ward_id: str) -> pd.DataFrame:
    return read_frame(conn, RECEPTORS_SQL, (ward_id,))


def write_readings(conn, df: pd.DataFrame, synthetic: bool) -> int:
    if df.empty:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """insert into readings (station_id, ts, pm10, pm25, synthetic) values (%s,%s,%s,%s,%s)
               on conflict (station_id, ts) do update set pm10=excluded.pm10, pm25=excluded.pm25,
               synthetic=excluded.synthetic
               where readings.synthetic or not excluded.synthetic""",  # never overwrite real with synthetic
            [(r.station_id, r.ts.to_pydatetime(), _f(r.pm10), _f(r.pm25), synthetic)
             for r in df.itertuples()],
        )
    conn.commit()
    return len(df)


def write_weather(conn, ward_id: str, df: pd.DataFrame, now: pd.Timestamp, synthetic: bool) -> int:
    if df.empty:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """insert into weather_hourly (ward_id, ts, wind_speed, wind_dir, blh, temp, rh, precip,
               is_forecast, synthetic, fetched_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
               on conflict (ward_id, ts) do update set wind_speed=excluded.wind_speed,
               wind_dir=excluded.wind_dir, blh=excluded.blh, temp=excluded.temp, rh=excluded.rh,
               precip=excluded.precip, is_forecast=excluded.is_forecast, synthetic=excluded.synthetic,
               fetched_at=now()
               where weather_hourly.synthetic or not excluded.synthetic""",  # never overwrite real with synthetic
            [(ward_id, r.ts.to_pydatetime(), _f(r.wind_speed), _f(r.wind_dir), _f(r.blh), _f(r.temp),
              _f(r.rh), _f(r.precip), bool(r.ts > now), synthetic) for r in df.itertuples()],
        )
    conn.commit()
    return len(df)


def read_frame(conn, sql: str, params=()) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d.name for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def create_run(conn, ward_id: str, issued_at, data_mode: str, model: str, metrics: dict) -> int:
    row = conn.execute(
        "insert into runs (ward_id, issued_at, data_mode, model, metrics) values (%s,%s,%s,%s,%s) returning id",
        (ward_id, issued_at, data_mode, model, json.dumps(metrics)),
    ).fetchone()
    return int(row[0])


def _prob(p) -> float:
    """A probability as stored: to 6 places, so a value like 1e-60 from the classifier becomes 0 instead of
    failing the run with a Postgres real underflow."""
    return round(float(p), 6)


def write_forecasts(conn, run_id: int, df: pd.DataFrame) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "insert into forecasts (run_id, station_id, ts, pm10, pm10_lo, pm10_hi, p_exceed) values (%s,%s,%s,%s,%s,%s,%s)",
            [(run_id, r.station_id, pd.Timestamp(r.ts).to_pydatetime(), float(r.pm10), float(r.pm10_lo),
              float(r.pm10_hi), _prob(r.p_exceed)) for r in df.itertuples()],
        )


def write_forecast_daily(conn, run_id: int, df: pd.DataFrame) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "insert into forecast_daily (run_id, station_id, day, starts_at, ends_at, p_exceed) values (%s,%s,%s,%s,%s,%s)",
            [(run_id, r.station_id, int(r.day), pd.Timestamp(r.starts_at).to_pydatetime(),
              pd.Timestamp(r.ends_at).to_pydatetime(), _prob(r.p_exceed)) for r in df.itertuples()],
        )


def write_site_hours(conn, run_id: int, hours, plans: dict) -> None:
    """Plumes, exposures and Safe-Work Windows, with where each Avoid hour's work moves (`exposure.plan`)."""
    with conn.cursor() as cur:
        plumes, exps, wins = [], [], []
        for sh in hours:
            ts = sh.ts.to_pydatetime()
            gj = json.dumps({"type": "Polygon", "coordinates": [sh.ring]}) if len(sh.ring) >= 4 else None
            plumes.append((run_id, sh.site_id, ts, gj, sh.max_conc, sh.length_m))
            for rid, c in sh.exposures:
                exps.append((run_id, sh.site_id, rid, ts, c))
            to, gain, gain_15 = plans[sh.site_id].moves.get(sh.ts, (None, 0.0, 0.0))
            wins.append((run_id, sh.site_id, ts, sh.status, sh.exposed_people, sh.sensitive_hit, sh.reason,
                         round(sh.person_exposure, 1), round(sh.person_exposure_15, 1),  # real can't hold 1e-60
                         to.to_pydatetime() if to is not None else None, round(gain, 1), round(gain_15, 1),
                         round(sh.person_exposure_ward, 1)))
        cur.executemany(
            """insert into plumes (run_id, site_id, ts, geom, max_conc, length_m)
               values (%s,%s,%s, case when %s::text is null then null
                 else st_setsrid(st_geomfromgeojson(%s::text),4326) end, %s,%s)""",
            [(a, b, c, d, d, e, f) for a, b, c, d, e, f in plumes],
        )
        cur.executemany("insert into exposures (run_id, site_id, receptor_id, ts, conc) values (%s,%s,%s,%s,%s)", exps)
        cur.executemany(
            """insert into safe_windows (run_id, site_id, ts, status, exposed_people, sensitive_hit, reason,
               person_exposure, person_exposure_15, move_to, avoided, avoided_15, person_exposure_ward)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", wins)


def write_exposure_avoided(conn, run_id: int, plans: dict) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """insert into exposure_avoided (run_id, site_id, without_plan, with_plan, avoided, avoided_pct,
               without_15, with_15, avoided_15, avoided_15_pct, moved_hours, stuck_hours, without_ward, avoided_ward)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [(run_id, sid, p.without, p.with_plan, p.avoided, p.pct, p.without_15, p.with_15, p.avoided_15, p.pct_15,
              len(p.moves), len(p.stuck), p.without_ward, p.avoided_ward) for sid, p in plans.items()],
        )


def _f(v):
    try:
        if v is None or pd.isna(v):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def retire_osm_sites(conn, ward_id: str, keep: list[str]) -> int:
    """OSM sites the latest pull no longer returns inside the ward stop being planned; history stays."""
    return conn.execute("""update sites set active=false, updated_at=now() where ward_id=%s and source='osm'
                           and active and not (id = any(%s))""", (ward_id, keep)).rowcount


def demo_sites() -> bool:
    """Whether the run includes the demo sites. DUSTTRACE_DEMO_SITES=0 leaves only real ones."""
    return os.environ.get("DUSTTRACE_DEMO_SITES", "1").strip().lower() not in ("0", "false", "no", "off")


def read_sites(conn, ward_id: str) -> pd.DataFrame:
    """The ward's sites for a run, with whether each site's monitor status is known."""
    df = read_frame(conn, """select s.id, s.name, s.activity, s.lat, s.lon, s.area_m2,
                                    s.sensor_status <> 'not_connected' as sensor_known
                               from sites s where s.ward_id=%s and s.active and (%s or not s.demo) order by s.id""",
                    (ward_id, demo_sites()))
    for c in ["lat", "lon", "area_m2"]:
        df[c] = df[c].astype(float)
    return df


def read_sensor_specs(conn, ward_id: str, as_of, imagery_days: int) -> pd.DataFrame:
    """Each site sensor, its calibration date, and the date of the newest Sentinel-2 scene matched to its
    site (not rejected) taken in the `imagery_days` up to `as_of`, the end of the audited week, if any.
    The id gives the scene's UTC day but not its hour, so a scene counts only once that whole day is
    before `as_of`. A scene id without a date counts for nothing."""
    return read_frame(conn, r"""select n.id as sensor_id, n.site_id, s.lat, s.lon, s.area_m2, s.activity,
                                      coalesce(n.injected_fault, 'none') as fault, n.simulated, n.calibrated_on,
                                      (select to_char(max(c.d), 'YYYY-MM-DD')
                                         from (select to_date(substring(k.scene_after from '_(\d{8})_'), 'YYYYMMDD') as d
                                                 from site_candidates k
                                                where k.site_id = s.id and k.status <> 'rejected') c
                                        where (c.d + 1)::timestamp at time zone 'UTC' <= %s
                                          and (c.d + 1)::timestamp at time zone 'UTC' > %s - make_interval(days => %s)) as imagery
                                 from site_sensors n join sites s on s.id = n.site_id
                                where s.ward_id=%s and (%s or not s.demo) order by n.id""",
                      (as_of.to_pydatetime(), as_of.to_pydatetime(), imagery_days, ward_id, demo_sites()))


def write_calibration(conn, dates: dict[str, pd.Timestamp]) -> None:
    """Simulated calibration dates; a real sensor's date on record is never overwritten."""
    with conn.cursor() as cur:
        cur.executemany("update site_sensors set calibrated_on=%s where id=%s and simulated",
                        [(pd.Timestamp(d).date(), k) for k, d in dates.items()])


def node_pm10(conn, ward_id: str, start, end) -> pd.DataFrame | None:
    """Hourly PM10 at the ward's DustTrace Nodes, one column per node; None if it has none reporting."""
    df = read_frame(conn, """select h.node_id, h.ts, h.pm10 from node_hourly h join nodes n on n.id = h.node_id
                              where n.ward_id=%s and n.active and h.ts > %s and h.ts <= %s""",
                    (ward_id, start.to_pydatetime(), end.to_pydatetime()))
    if df.empty:
        return None
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df.pivot_table(index="ts", columns="node_id", values="pm10").astype(float)


def write_site_readings(conn, df: pd.DataFrame) -> int:
    """Simulated site-sensor readings. Always synthetic until BMC's feed is connected."""
    if df.empty:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """insert into site_readings (sensor_id, ts, pm10, pm25, rh, synthetic) values (%s,%s,%s,%s,%s,true)
               on conflict (sensor_id, ts) do update set pm10=excluded.pm10, pm25=excluded.pm25, rh=excluded.rh
               where site_readings.synthetic""",
            [(r.sensor_id, pd.Timestamp(r.ts).to_pydatetime(), _f(r.pm10), _f(r.pm25), _f(r.rh)) for r in df.itertuples()],
        )
    return len(df)


def write_audits(conn, run_id: int, results) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """insert into sensor_audits (run_id, sensor_id, site_id, score, band, checks, reasons)
               values (%s,%s,%s,%s,%s,%s,%s)""",
            [(run_id, a.sensor_id, a.site_id, a.score, a.band, json.dumps(a.checks), a.reasons) for a in results],
        )


def site_signals(conn, ward_id: str, now=None) -> dict:
    """Per site: citizen reports in 7 days (not rejected) and verified ones in 30 days; confirmed
    violations in 30 and 90 days, whether an officer confirmed one in the last 7 days, and whether an
    officer approved a D10 referral in the last 7 days; the photo model's (label, confidence) on the photos of
    reports from the last 7 days that an officer verified, unless an officer marked the label wrong (issue #74).
    As of `now` (default: the database clock); nothing after it counts."""
    rows = conn.execute("""with t as (select coalesce(%s::timestamptz, now()) as now)
        select s.id,
            (select count(*) from inspections i where i.site_id=s.id and i.outcome='violation' and i.at > t.now - interval '30 days' and i.at <= t.now),
            (select count(*) from inspections i where i.site_id=s.id and i.outcome='violation' and i.at > t.now - interval '7 days' and i.at <= t.now),
            (select count(*) from inspections i where i.site_id=s.id and i.outcome='violation' and i.at > t.now - interval '90 days' and i.at <= t.now),
            (select count(*) from citizen_reports c where c.site_id=s.id and c.status <> 'rejected' and c.at > t.now - interval '7 days' and c.at <= t.now),
            (select count(*) from citizen_reports c where c.site_id=s.id and c.status = 'verified' and c.at > t.now - interval '30 days' and c.at <= t.now),
            exists (select 1 from site_candidates k where k.site_id=s.id and k.status <> 'rejected'
                      and k.found_at > t.now - interval '120 days' and k.found_at <= t.now),
            exists (select 1 from case_actions a join cases c on c.id = a.case_id where c.site_id=s.id
                      and a.action='REFER_NON_CONSTRUCTION' and a.status='approved'
                      and a.decided_at > t.now - interval '7 days' and a.decided_at <= t.now),
            (select coalesce(json_agg(json_build_array(p.label, p.label_confidence) order by c.id), '[]')
               from citizen_reports c join report_photos p on p.report_id = c.id
              where c.site_id=s.id and c.status = 'verified' and coalesce(c.reviewed_at, c.at) <= t.now
                and c.at > t.now - interval '7 days' and c.at <= t.now and p.label is not null and p.labelled_at <= t.now
                and not exists (select 1 from photo_label_marks m where m.report_id = c.id and not m.correct
                                  and m.marked_at <= t.now))
          from sites s, t where s.ward_id=%s""", (now.to_pydatetime() if now is not None else None, ward_id)).fetchall()
    return {r[0]: {"reports": int(r[4]), "verified_reports": int(r[5]), "violations": int(r[1]),
                   "violations_90d": int(r[3]), "confirmed_violation": r[2] > 0, "satellite": bool(r[6]),
                   "referred": bool(r[7]), "photo_labels": [(lab, float(conf)) for lab, conf in r[8]]} for r in rows}


def ignored_windows(conn, ward_id: str, now, days: int = 7) -> dict:
    """D8 (issue #56), per site: IST days in the last `days` with an Avoid hour (06:00-22:00 IST) of a plan the
    site manager had accepted before that hour, in which the DustTrace Node at the site's gate read PM10 above
    twice the ambient (D4's test; ambient is the mean of the ward's measured station readings that hour).
    Silence is not evidence: no accepted plan, no gate node, no node reading or no measured ambient counts
    as followed. The BMC site-sensor feed is simulated today, so it is not used."""
    rows = conn.execute("""
        with given as (
          select distinct p.site_id, w.ts
            from plan_acceptances p
            join runs r on r.id = p.run_id
            join safe_windows w on w.run_id = p.run_id and w.site_id = p.site_id and w.status = 'avoid'
           where r.ward_id = %(ward)s and p.accepted_at <= w.ts
             and w.ts > r.issued_at and w.ts <= r.issued_at + interval '24 hours'
             and w.ts > %(since)s and w.ts <= %(now)s
             and extract(hour from w.ts at time zone 'Asia/Kolkata') between 6 and 21),
        ambient as (
          select r.ts, avg(r.pm10) as pm10 from readings r join stations st on st.id = r.station_id
           where st.ward_id = %(ward)s and not r.synthetic and r.pm10 is not null
             and r.ts > %(since)s and r.ts <= %(now)s
           group by r.ts)
        select g.site_id, count(distinct (g.ts at time zone 'Asia/Kolkata')::date)
          from given g
          join nodes n on n.site_id = g.site_id and n.host_kind = 'site_gate'
          join node_hourly h on h.node_id = n.id and h.ts = g.ts
          join ambient a on a.ts = g.ts
         where h.pm10 > 2 * a.pm10
         group by g.site_id""",
        {"ward": ward_id, "now": now.to_pydatetime(), "since": (now - pd.Timedelta(days=days)).to_pydatetime()}).fetchall()
    return {r[0]: int(r[1]) for r in rows}


def write_ranking(conn, run_id: int, ranked) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """insert into inspection_rank (run_id, site_id, rank, score, components, reasons, dust_score, incentive)
               values (%s,%s,%s,%s,%s,%s,%s,%s)""",
            [(run_id, r.site_id, r.rank, r.score, json.dumps(r.components), r.reasons, r.dust_score, r.incentive)
             for r in ranked],
        )


def latest_dust_scores(conn, ward_id: str) -> dict:
    """Each site's most recently stored Dust Score. A run scores its sites after ranking them, so its
    ranking reads the scores of earlier runs; before the first scored run there are none."""
    rows = conn.execute("""select distinct on (d.site_id) d.site_id, d.score from dust_scores d
                             join sites s on s.id = d.site_id where s.ward_id=%s
                            order by d.site_id, d.run_id desc""", (ward_id,)).fetchall()
    return {r[0]: float(r[1]) for r in rows}


def write_trajectories(conn, run_id: int, lines) -> None:
    """Each station's back-trajectory per hour (attribution.Trajectory), from the station back upwind."""
    with conn.cursor() as cur:
        cur.executemany(
            """insert into back_trajectories (run_id, station_id, ts, p_exceed, geom, sites)
               values (%s,%s,%s,%s, st_setsrid(st_geomfromgeojson(%s), 4326), %s)""",
            [(run_id, t.station_id, t.ts.to_pydatetime(), round(t.p_exceed, 4),  # real can't hold 1e-60
              json.dumps({"type": "LineString", "coordinates": [[round(lon, 6), round(lat, 6)] for lat, lon in t.path]}),
              json.dumps(t.passes)) for t in lines if len(t.path) >= 2],
        )


def pending_requests(conn, site_id: str) -> list[dict]:
    """Evidence requests on the site's open case still waiting; `received` is False once an officer marked the
    reply not received (D7 then escalates), None while nobody has said."""
    rows = conn.execute("""select a.action, a.deadline, r.received from case_actions a join cases c on c.id = a.case_id
                             left join evidence_replies r on r.action_id = a.id
                            where c.site_id=%s and c.closed_at is null and a.phase='final'
                              and a.status='requested' and a.deadline is not null""", (site_id,)).fetchall()
    return [{"action": r[0], "deadline": r[1], "received": r[2]} for r in rows]


def site_photo(conn, site_id: str) -> str | None:
    """What the latest photo the site sent for its open case shows, as the officer read it: problem or in_order."""
    row = conn.execute("""select r.finding from evidence_replies r join case_actions a on a.id = r.action_id
                            join cases c on c.id = a.case_id
                           where c.site_id=%s and c.closed_at is null and r.received
                           order by r.answered_at desc limit 1""", (site_id,)).fetchone()
    return row[0] if row else None


def record_state(conn, case_id: int, state: str, reason: str | None, run_id: int | None) -> None:
    """Append to the case's state history when its state changes."""
    conn.execute("""insert into case_states (case_id, state, run_id, reason)
                    select %s, %s, %s, %s where %s is distinct from (
                      select s.state from case_states s where s.case_id = %s order by s.at desc, s.id desc limit 1)""",
                 (case_id, state, run_id, reason, state, case_id))


def write_actions(conn, case_id: int, phase: str, acts) -> None:
    """Record actions on a case. An action already there keeps its status and deadline."""
    with conn.cursor() as cur:
        cur.executemany(
            """insert into case_actions (case_id, phase, action, type, route, rule, reason, status, at, deadline)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (case_id, phase, action, rule) do update set reason=excluded.reason, at=excluded.at""",
            [(case_id, phase, a.action, a.type, a.route, a.rule, a.reason, a.status,
              a.at.to_pydatetime() if a.at is not None else None,
              a.deadline.to_pydatetime() if a.deadline is not None else None) for a in acts],
        )


def write_case(conn, run_id: int, site_id: str, d, as_of=None) -> int | None:
    """Update the site's open case with this run's decision, or open one; close it when nothing triggers,
    or when the decision closes it (D10 after an approved referral). Existing actions keep their status and
    deadline, so officer decisions and D7 clocks survive runs, and the case rests in the state its actions stand
    in (`agent.settle`). Every change of state goes into the case's history. `as_of` is the engine's clock.
    Returns the open case id, or None when there is no open case."""
    row = conn.execute("select id from cases where site_id=%s and closed_at is null", (site_id,)).fetchone()
    if d is None:
        if row:
            why = "Nothing triggers in the latest run."
            conn.execute("""update cases set state='DONE', closed_at=now(), updated_at=now(), last_run_id=%s,
                            stop_reason=%s where id=%s""", (run_id, why, row[0]))
            record_state(conn, row[0], "DONE", why, run_id)
        return None
    if d.state == "DONE" and not row:  # already closed with no action; don't open a case just to close it
        return None
    vals = (d.triggers, d.signals, json.dumps(d.hypotheses), d.what_changed, json.dumps(d.trigger_detail),
            as_of.to_pydatetime() if as_of is not None else None, run_id)
    if row:
        case_id = row[0]
        conn.execute("""update cases set triggers=%s, signals=%s, hypotheses=%s, what_changed=%s, trigger_detail=%s,
                        as_of=%s, last_run_id=%s, updated_at=now() where id=%s""", (*vals, case_id))
    else:
        case_id = conn.execute("""insert into cases (state, triggers, signals, hypotheses, what_changed, trigger_detail,
                                  as_of, last_run_id, opened_run_id, site_id) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                                  returning id""", (d.state, *vals, run_id, site_id)).fetchone()[0]
        record_state(conn, case_id, "CASE_OPENED", f"Opened on {', '.join(t.replace('_', ' ') for t in d.triggers)}.", run_id)
    write_actions(conn, case_id, "initial", d.initial)
    write_actions(conn, case_id, "final", d.final)
    if d.expired:
        conn.execute("""update case_actions set status='expired' where case_id=%s and status='requested'
                        and action = any(%s)""", (case_id, d.expired))
    state, stop = d.state, d.stop_reason
    if state != "DONE":
        state, stop = settle([r[0] for r in conn.execute(
            "select status from case_actions where case_id=%s and phase='final'", (case_id,)).fetchall()])
    conn.execute("""update cases set state=%s, stop_reason=%s, closed_at=case when %s then now() end where id=%s""",
                 (state, stop, state == "DONE", case_id))
    record_state(conn, case_id, state, stop, run_id)
    return None if state == "DONE" else case_id


def plans_accepted_today(conn, ward_id: str) -> set[str]:
    rows = conn.execute("""select distinct p.site_id from plan_acceptances p join sites s on s.id = p.site_id
                            where s.ward_id=%s and (p.accepted_at at time zone 'Asia/Kolkata')::date
                                  = (now() at time zone 'Asia/Kolkata')::date""", (ward_id,)).fetchall()
    return {r[0] for r in rows}


def write_alerts(conn, run_id: int, rows) -> None:
    with conn.cursor() as cur:
        cur.executemany("""insert into alerts (run_id, kind, site_id, case_id, node_id, title, action)
                           values (%s,%s,%s,%s,%s,%s,%s)""",
                        [(run_id, a.kind, a.site_id, a.case_id, a.node_id, a.title, a.action) for a in rows])


def alert_channels(conn, ward_id: str, hours: int = 24) -> list[str]:
    """The channels that sent this ward an alert in the last `hours` (issue #92)."""
    return [r[0] for r in conn.execute(
        """select distinct channel from alert_deliveries
            where ward_id=%s and ok and at > now() - make_interval(hours => %s) order by channel""",
        (ward_id, hours)).fetchall()]


def write_dust_scores(conn, run_id: int, scores: dict) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """insert into dust_scores (run_id, site_id, score, band, components, notes, inputs)
               values (%s,%s,%s,%s,%s,%s,%s)""",
            [(run_id, sid, s.score, s.band, json.dumps(s.components), s.notes, json.dumps(s.inputs)) for sid, s in scores.items()],
        )


def windows_followed(conn, ward_id: str) -> dict:
    """Per site, over the last 7 days: days the manager accepted the plan / days the site had Avoid
    windows (IST dates of the runs). Sites with nothing to avoid are left out (unknown)."""
    rows = conn.execute("""
        with avoid_days as (
          select distinct w.site_id, (r.created_at at time zone 'Asia/Kolkata')::date as d
            from safe_windows w join runs r on r.id = w.run_id join sites s on s.id = w.site_id
           where s.ward_id=%s and w.status='avoid' and r.created_at > now() - interval '7 days'),
        accepted as (
          select distinct site_id, (accepted_at at time zone 'Asia/Kolkata')::date as d
            from plan_acceptances where accepted_at > now() - interval '7 days')
        select a.site_id, count(*), count(x.d) from avoid_days a
          left join accepted x on x.site_id = a.site_id and x.d = a.d group by a.site_id""", (ward_id,)).fetchall()
    return {r[0]: round(r[2] / r[1], 3) for r in rows}


def write_candidates(conn, ward_id: str, before: str, after: str, cands: list[dict]) -> int:
    """Replace the ward's unverified candidates with this scene pair's; confirmed or rejected ones stay."""
    conn.execute("delete from site_candidates where ward_id=%s and status='unverified'", (ward_id,))
    with conn.cursor() as cur:
        cur.executemany(
            """insert into site_candidates (ward_id, scene_before, scene_after, lat, lon, area_m2, site_id)
               values (%s,%s,%s,%s,%s,%s,%s)""",
            [(ward_id, before, after, c["lat"], c["lon"], c["area_m2"], c.get("site_id")) for c in cands],
        )
    conn.commit()
    return len(cands)


def write_discovery_run(conn, ward_id: str, before: str, after: str, reference: str, score: dict) -> None:
    """How a Sentinel-2 discovery run scored (discover.evaluate) and against what."""
    conn.execute(
        """insert into discovery_runs (ward_id, scene_before, scene_after, reference, candidates, near_osm, near_confirmed,
           rejected, unchecked, osm_sites, osm_found, precision, recall)
           values (%(ward)s, %(before)s, %(after)s, %(reference)s, %(candidates)s, %(near_osm)s, %(near_confirmed)s,
                   %(rejected)s, %(unchecked)s, %(osm_sites)s, %(osm_found)s, %(precision)s, %(recall)s)""",
        {"ward": ward_id, "before": before, "after": after, "reference": reference, **score})
    conn.commit()


def write_cams(conn, df: pd.DataFrame) -> int:
    """CAMS model values at station positions; refreshed on every ingest (the forecast part changes)."""
    df = df.dropna(subset=["pm10"]) if not df.empty else df
    if df.empty:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """insert into cams_hourly (station_id, ts, pm10, pm25) values (%s,%s,%s,%s)
               on conflict (station_id, ts) do update set pm10=excluded.pm10, pm25=excluded.pm25, fetched_at=now()""",
            [(r.station_id, pd.Timestamp(r.ts).to_pydatetime(), _f(r.pm10), _f(r.pm25)) for r in df.itertuples()],
        )
    return len(df)
