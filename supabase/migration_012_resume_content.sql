-- Keeps the complete resume a job seeker created or edited (encrypted by the application).
-- Changes no existing data. Safe to run more than once. Run it BEFORE the new version goes live.
alter table public.seeker_resumes add column if not exists content text not null default '';
