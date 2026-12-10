-- The site manager marks an action the agent asked of the site as done (issue #101), from the signed plan link.
-- One reply per action; nothing is assumed for an action with no reply.
create table if not exists site_action_done (
  action_id  bigint primary key references case_actions(id) on delete cascade,
  at         timestamptz not null default now()
);
alter table site_action_done enable row level security;
