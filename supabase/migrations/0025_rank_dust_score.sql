-- Dust Score incentives in the inspection list (PRD F8, issue #60). Each ranking records the latest
-- stored Dust Score it read (from an earlier run; null before the first score) and what that did:
-- 'top' (below 40, moved to the top) or 'fewer_visits' (80 or above, moved below the sites without a good score).

alter table inspection_rank add column if not exists dust_score real;
alter table inspection_rank add column if not exists incentive text check (incentive in ('top', 'fewer_visits'));
