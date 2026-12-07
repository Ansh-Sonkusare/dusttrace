-- The evidence the demo and the Round 2 report rely on (issue #71).

-- F3: each IST day in a back-test's window whose measured ward mean was above 100 µg/m³, against the forecast issued
-- 24 to 48 h before the day began (the latest such; nothing issued later counts). Shape in dusttrace/backtest.py
-- (replay_days): {"days": [{day, starts_at, issued_at, lead_hours, measured_mean, crossed_at, ..., hours: [...]}],
-- "without_forecast": [days with no forecast issued 24 to 48 h before them], "quiet": {days at or below 100 with one, and
-- how many it flagged all the same}}.
alter table backtests add column if not exists replays jsonb;

-- F4: each station's back-trajectory in each hour the inspection ranking uses (the run's first 24), as the console
-- map draws it. `sites` are the sites the line passes over or near in an hour likely to spike: the hours the
-- ranking's "upwind of <station>" reason counts.
create table if not exists back_trajectories (
  run_id      bigint not null references runs(id) on delete cascade,
  station_id  text not null,
  ts          timestamptz not null,                 -- the hour the air reaches the station
  p_exceed    real not null,                        -- ward P(PM10 > 100) that hour; under 0.4 no site counts
  geom        geometry(LineString, 4326) not null,  -- from the station back upwind, one vertex per hour of wind
  sites       jsonb not null default '[]'::jsonb,   -- [{site_id, along_m, cross_m}]: how far up the line, how far off it
  primary key (run_id, station_id, ts)
);

alter table back_trajectories enable row level security;

-- F2: how well each Sentinel-2 discovery run did against a stated reference, candidates inside the ward boundary.
-- Precision counts a candidate right when it lies within 300 m of a real site (mapped in OpenStreetMap, or confirmed
-- by an officer); candidates nobody has checked count as wrong. Recall is over the OSM construction areas only.
create table if not exists discovery_runs (
  id               bigserial primary key,
  ward_id          text not null references wards(id),
  ran_at           timestamptz not null default now(),
  scene_before     text not null,
  scene_after      text not null,
  reference        text not null,
  candidates       integer not null,
  near_osm         integer not null,   -- within 300 m of an OSM construction area
  near_confirmed   integer not null,   -- within 300 m of a site an officer confirmed, and not of an OSM area
  rejected         integer not null,   -- where an officer rejected a candidate before
  unchecked        integer not null,
  osm_sites        integer not null,
  osm_found        integer not null,   -- OSM areas with a candidate within 300 m
  precision        real,               -- null without candidates
  recall           real                -- null without OSM areas
);
create index if not exists discovery_runs_ward_idx on discovery_runs (ward_id, ran_at desc);

alter table discovery_runs enable row level security;
