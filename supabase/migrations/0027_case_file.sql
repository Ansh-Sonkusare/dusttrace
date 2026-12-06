-- The case file (PRD F11, F12; issue #72): a Node alert when PM rises at a school or hospital, photo requests an
-- officer can answer, each case's state history, the trigger detail a decision saw, the top cause behind each fix
-- check, and the case file itself in the PRD's shape, built here so the console and the engine export the same file.

-- F11: a DustTrace Node at a school or hospital reading PM10 above 100 µg/m³ in its last complete hour.
alter table alerts drop constraint if exists alerts_kind_check;
alter table alerts add constraint alerts_kind_check check (kind in ('critical', 'action', 'node', 'receptor', 'sensor'));
alter table alerts add column if not exists node_id text references nodes(id) on delete set null;

-- What each trigger saw at the latest decision, and the hour the decision was taken as of (the engine's clock).
alter table cases add column if not exists trigger_detail jsonb not null default '{}'::jsonb;
alter table cases add column if not exists as_of timestamptz;

-- Every state a case has rested in, with when it entered it.
create table if not exists case_states (
  id       bigserial primary key,
  case_id  bigint not null references cases(id) on delete cascade,
  state    text not null,
  at       timestamptz not null default clock_timestamp(),
  run_id   bigint references runs(id) on delete set null,
  reason   text
);
create index if not exists case_states_case_idx on case_states (case_id, at, id);

-- Cases opened before this history was kept: their open time, then the state on record when last updated (or their
-- close). Only the times on the case itself; changes in between were not kept. Runs once per case.
with todo as (select * from cases c where not exists (select 1 from case_states s where s.case_id = c.id))
insert into case_states (case_id, state, at, run_id, reason)
select id, 'CASE_OPENED', opened_at, opened_run_id, 'From the case record; changes before the history was kept are not known.'
  from todo
union all
select id, state, coalesce(closed_at, updated_at), last_run_id, stop_reason from todo;

-- A photo the site sent in reply to REQUEST_SITE_PHOTO, as the officer recorded it. Received means the photo is here
-- and the officer said what it shows; not received means no photo, and the next run escalates under D7.
create table if not exists evidence_replies (
  action_id    bigint primary key references case_actions(id) on delete cascade,
  received     boolean not null,
  finding      text check (finding in ('problem', 'in_order')),
  jpeg         bytea,
  width        int,
  height       int,
  answered_by  text not null,
  answered_at  timestamptz not null default now(),
  check (received = (jpeg is not null and finding is not null and width is not null and height is not null)),
  check (received or (finding is null and width is null and height is null))
);

-- Fix effectiveness per cause (PRD "which fix works"): the case's top cause hypothesis when the check ran.
alter table verifications add column if not exists cause text;
update verifications v set cause = c.hypotheses->0->>0 from cases c where c.id = v.case_id and v.cause is null;

alter table case_states      enable row level security;
alter table evidence_replies enable row level security;

create or replace function dt_ist(t timestamptz) returns text language sql stable as $$
  select to_char(t at time zone 'Asia/Kolkata', 'YYYY-MM-DD"T"HH24:MI:SS"+05:30"')
$$;

-- One case in the PRD's shape (PRD F12, "Example case file"), with every action's rule, route and status, the photo
-- replies, each fix check, and the state history, keys in the PRD's order (json keeps it). Null when there is
-- no such case.
drop function if exists case_file(bigint);  -- its return type may change; nothing depends on it
create or replace function case_file(p_case bigint) returns json language sql stable as $$
  with c as (
    select c.*, s.name as site_name, s.demo,
           'DT-' || upper(left(split_part(s.ward_id, '-', 1), 1) || left(split_part(s.ward_id, '-', 2), 1)) || '-'
             || lpad(c.id::text, 4, '0') as code
      from cases c join sites s on s.id = c.site_id where c.id = p_case),
  checks as (
    select v.case_id, v.action_id, v.checked_at, v.id,
           json_strip_nulls(json_build_object(
             'action', v.action, 'cause', v.cause,
             'window', to_char(v.window_start at time zone 'Asia/Kolkata', 'Dy DD Mon HH24:MI') || '–'
                       || to_char(v.window_end at time zone 'Asia/Kolkata', 'HH24:MI') || ' IST',
             'window_start', dt_ist(v.window_start), 'window_end', dt_ist(v.window_end),
             'monitor', coalesce(st.name, n.name), 'pm10_during', round(v.during::numeric),
             'pm10_comparable_days', round(v.baseline::numeric), 'comparable_days', v.days,
             'change_pct', round(v.change_pct::numeric), 'verdict', v.verdict, 'note', v.note,
             'checked_at', dt_ist(v.checked_at))) as doc
      from verifications v left join stations st on st.id = v.station_id left join nodes n on n.id = v.node_id
     where v.case_id = p_case),
  acts as (
    select a.phase, a.id, json_strip_nulls(json_build_object(
             'action', a.action, 'route', a.route, 'rule', a.rule, 'reason', a.reason, 'type', a.type, 'status', a.status,
             'at', dt_ist(a.at), 'deadline', dt_ist(a.deadline), 'decided_by', a.decided_by,
             'decided_at', dt_ist(a.decided_at), 'created_at', dt_ist(a.created_at),
             'reply', (select json_build_object('received', r.received, 'finding', r.finding, 'answered_by', r.answered_by,
                                                 'answered_at', dt_ist(r.answered_at),
                                                 'photo', case when r.received then '/api/site-photos/' || a.id end)
                         from evidence_replies r where r.action_id = a.id),
             'check', (select k.doc from checks k where k.action_id = a.id))) as doc
      from case_actions a where a.case_id = p_case)
  select json_build_object(
    'case_id', c.code,
    'trigger', json_build_object(
      'type', c.triggers[1],
      -- decided before as_of was kept: the clock of the case's last run
      'as_of', dt_ist(coalesce(c.as_of, (select r.issued_at from runs r where r.id = c.last_run_id), c.updated_at)),
      'detail', coalesce(c.trigger_detail ->> c.triggers[1], 'Not recorded: this decision was taken before trigger details were kept.')),
    'site', case when c.demo and length(c.site_id) <= 3 then 'Site ' || c.site_id || ', ' || c.site_name else c.site_name end,
    'cause_hypotheses', coalesce((select json_agg(json_build_object('cause', h->>0, 'p', (h->>1)::numeric) order by o)
                                    from jsonb_array_elements(c.hypotheses) with ordinality e(h, o)), '[]'::json),
    'next_best_actions', json_build_object(
      'initial', coalesce((select json_agg(doc order by id) from acts where phase = 'initial'), '[]'::json),
      'final', coalesce((select json_agg(doc order by id) from acts where phase = 'final'), '[]'::json),
      'what_changed', c.what_changed),
    'verification', (select doc from checks order by checked_at desc, id desc limit 1),
    'stop_reason', c.stop_reason,
    'state', c.state,
    'state_history', coalesce((select json_agg(json_strip_nulls(json_build_object('state', s.state, 'at', dt_ist(s.at),
                                                                                       'reason', s.reason)) order by s.at, s.id)
                                 from case_states s where s.case_id = c.id), '[]'::json),
    'triggers', coalesce((select json_agg(json_build_object('type', t, 'detail', c.trigger_detail ->> t) order by o)
                            from unnest(c.triggers) with ordinality u(t, o)), '[]'::json),
    'signals', to_json(c.signals),
    'site_id', c.site_id,
    'demo_site', c.demo,
    'opened_at', dt_ist(c.opened_at),
    'closed_at', dt_ist(c.closed_at))
  from c
$$;
