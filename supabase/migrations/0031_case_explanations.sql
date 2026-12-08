-- Plain-language case explanations written by Claude from the case file (PRD F12; issue #93).
-- One row per case, rewritten only when the case's decision changes (`fingerprint`). `text` holds the five
-- parts the console shows: headline, what_happened, likely_cause, done_so_far, needs_you. Console only.

create table if not exists case_explanations (
  case_id      bigint primary key references cases(id) on delete cascade,
  text         jsonb not null,
  model        text not null,
  fingerprint  text not null,
  at           timestamptz not null default now()
);

alter table case_explanations enable row level security;
