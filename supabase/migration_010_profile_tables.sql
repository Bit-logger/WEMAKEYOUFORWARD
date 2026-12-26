-- JOBFLEX migration 010: one table per profile section, and the target role of a resume.
-- Run ONCE in the Supabase SQL editor (Dashboard -> SQL Editor -> New query -> paste -> Run). Safe to run again.
-- It only adds things: seeker_profiles and its data stay as they are. Deploy the new app version BEFORE you run this.
-- Then copy the existing profiles with:  python tools/split_profiles.py          (shows what it would do)
--                                        python tools/split_profiles.py --run
-- The texts marked "encrypted" are encrypted by the app.

create table if not exists public.seeker_basic (
  seeker_id bigint primary key references public.seekers(id) on delete cascade,
  headline text not null default '',
  phone text not null default '',            -- encrypted
  location text not null default '',
  no_experience boolean not null default false,
  updated_at timestamptz not null default now()
);

create table if not exists public.seeker_education (
  seeker_id bigint not null references public.seekers(id) on delete cascade,
  position smallint not null,                -- 0 is shown first
  qualification text not null default '',    -- encrypted
  institution text not null default '',      -- encrypted
  year text not null default '',             -- encrypted
  primary key (seeker_id, position)
);

create table if not exists public.seeker_experience (
  seeker_id bigint not null references public.seekers(id) on delete cascade,
  position smallint not null,
  title text not null default '',            -- encrypted
  company text not null default '',          -- encrypted
  started text not null default '',          -- encrypted
  ended text not null default '',            -- encrypted
  description text not null default '',      -- encrypted
  primary key (seeker_id, position)
);

create table if not exists public.seeker_skills (
  seeker_id bigint primary key references public.seekers(id) on delete cascade,
  skills jsonb not null default '[]'::jsonb,
  interests jsonb not null default '[]'::jsonb,
  updated_at timestamptz not null default now()
);

create table if not exists public.seeker_preferences (
  seeker_id bigint primary key references public.seekers(id) on delete cascade,
  pref_job_type text not null default '',
  pref_work_mode text not null default '',
  pref_location text not null default '',
  work_rights text not null default '',
  linkedin text not null default '',         -- encrypted
  portfolio text not null default '',        -- encrypted
  visible_to_employers boolean not null default false,
  updated_at timestamptz not null default now()
);
create index if not exists seeker_preferences_visible_idx on public.seeker_preferences (updated_at desc)
  where visible_to_employers;

alter table public.seeker_resumes add column if not exists target_role text not null default '';

-- Only the Flask server (service-role key) may use these tables.
alter table public.seeker_basic enable row level security;
alter table public.seeker_education enable row level security;
alter table public.seeker_experience enable row level security;
alter table public.seeker_skills enable row level security;
alter table public.seeker_preferences enable row level security;
revoke all on public.seeker_basic, public.seeker_education, public.seeker_experience, public.seeker_skills,
  public.seeker_preferences from anon, authenticated;
grant select, insert, update, delete on public.seeker_basic, public.seeker_education, public.seeker_experience,
  public.seeker_skills, public.seeker_preferences to service_role;
