-- Alerts sent to phones over free channels (PRD F11; issue #92): ntfy push and a Telegram bot.
-- One row per alert key (ward, kind, site or node, IST date) and channel. A failed send keeps ok = false and is
-- retried by the next run. `channel` names the ntfy topic (public by design: anyone who knows it can subscribe)
-- but never a Telegram token or chat id.

create table if not exists alert_deliveries (
  key      text not null,
  channel  text not null,
  ward_id  text not null references wards(id) on delete cascade,
  title    text not null,
  ok       boolean not null,
  detail   text,
  tries    int not null default 1,
  at       timestamptz not null default now(),
  primary key (key, channel)
);
create index if not exists alert_deliveries_ward_at_idx on alert_deliveries (ward_id, at desc);

alter table alert_deliveries enable row level security;
