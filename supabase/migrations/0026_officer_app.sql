-- Officer app (PRD F6, issue #70): outcomes logged on a phone with no signal wait on the phone and are sent
-- later. Each carries an id made on the phone, so a resend after a lost reply is stored once. `at` is when the
-- officer tapped (the phone's clock, within the last 7 days); `received_at` is when the server got it, null for
-- outcomes logged before this migration.

alter table inspections add column if not exists client_id uuid;
create unique index if not exists inspections_client_id_key on inspections (client_id);
alter table inspections add column if not exists received_at timestamptz;
alter table inspections alter column received_at set default now();

-- One photo per inspection, as evidence: a JPEG the phone shrank and the server stripped of EXIF, the same rules
-- as residents' photos. Served only behind the console password.
create table if not exists inspection_photos (
  inspection_id  bigint primary key references inspections(id) on delete cascade,
  jpeg           bytea not null,
  width          int not null,
  height         int not null
);

alter table inspection_photos enable row level security;
