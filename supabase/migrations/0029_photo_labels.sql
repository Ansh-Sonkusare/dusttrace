-- The photo model's label on each resident photo, and officers' marks on it (PRD F2, F10; issue #74).
-- `label-photos` fills the label columns of report_photos (migration 0022) once per photo. An officer can mark
-- a label right or wrong; those marks are the only ground truth, so each keeps the label, model and
-- confidence it judged. Photos and labels stay behind the console password, like the photos themselves.

alter table report_photos add column if not exists labelled_at timestamptz;

do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'report_photos_label_known') then
    alter table report_photos add constraint report_photos_label_known
      check (label in ('uncovered_debris', 'no_barricade', 'dry_excavation', 'uncovered_truck', 'unclear'));
  end if;
end $$;

create table if not exists photo_label_marks (
  report_id         bigint primary key references report_photos(report_id) on delete cascade,
  label             text not null,
  label_model       text not null,
  label_confidence  real not null check (label_confidence between 0 and 1),
  correct           boolean not null,
  marked_by         text not null default 'ward officer',
  marked_at         timestamptz not null default now()
);

alter table photo_label_marks enable row level security;
