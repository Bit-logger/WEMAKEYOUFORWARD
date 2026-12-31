-- JOBFLEX migration 018: private notes, message files, blocking, orders that know their job and refund, company replies, sign-out, waiting days.
-- Run after migration_017. It deletes nothing and is safe to run again. Until it has been run, the site works without these features.

-- 1) An employer's private note about an applicant. Encrypted by the app; the applicant never sees it.
alter table public.applications add column if not exists employer_note text;

-- 2) One file per message (private bucket) and blocking a conversation.
alter table public.messages add column if not exists file_path text;
alter table public.messages add column if not exists file_name text;          -- encrypted by the app
alter table public.messages add column if not exists file_size integer;

create table if not exists public.conversation_blocks (
  application_id bigint not null references public.applications(id) on delete cascade,
  blocked_by text not null check (blocked_by in ('employer','seeker')),
  created_at timestamptz not null default now(),
  primary key (application_id, blocked_by)
);
alter table public.conversation_blocks enable row level security;
revoke all on table public.conversation_blocks from anon, authenticated;
grant select, insert, update, delete on table public.conversation_blocks to service_role;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('message-files', 'message-files', false, 5242880,
        array['application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
              'text/plain', 'image/png', 'image/jpeg'])
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;

-- 3) An order keeps its job title and what was paid back (its payment and days: migration_013). It stays when an employer
--    closes the account (without the employer), so that past revenue does not change.
alter table public.job_orders add column if not exists job_title text;
alter table public.job_orders add column if not exists refunded_amount numeric(10,2) not null default 0;
create index if not exists job_orders_payment_session_idx on public.job_orders (payment_session);
alter table public.job_orders alter column employer_id drop not null;
alter table public.job_orders drop constraint if exists job_orders_employer_id_fkey;
alter table public.job_orders add constraint job_orders_employer_id_fkey
  foreign key (employer_id) references public.employers(id) on delete set null;

update public.job_orders o set job_title = j.title from public.jobs j where j.id = o.job_id and o.job_title is null;
-- A refund belongs to the whole payment: each of its orders gets its share.
update public.job_orders o set refunded_amount = least(o.amount, round(o.amount * p.refunded_amount / p.amount, 2))
  from public.payments p
  where p.stripe_session_id = o.payment_session and p.refunded_amount > 0 and p.amount > 0 and o.refunded_amount = 0;

-- 4) A company's reply to a review. It is shown after an admin has published it, like the review.
alter table public.company_reviews add column if not exists reply text;
alter table public.company_reviews add column if not exists reply_status text;
alter table public.company_reviews add column if not exists reply_at timestamptz;
alter table public.company_reviews drop constraint if exists company_reviews_reply_status_check;
alter table public.company_reviews add constraint company_reviews_reply_status_check
  check (reply_status is null or reply_status in ('Waiting','Published','Hidden'));

-- 5) Sign-ins that were ended with "Log out". A copied cookie of one of them is refused.
--    Only a SHA-256 of a random number is stored. The app deletes rows older than 8 days.
create table if not exists public.ended_sessions (
  key_hash text primary key,
  ended_at timestamptz not null default now()
);
create index if not exists ended_sessions_time_idx on public.ended_sessions (ended_at);
alter table public.ended_sessions enable row level security;
revoke all on table public.ended_sessions from anon, authenticated;
grant select, insert, update, delete on table public.ended_sessions to service_role;

-- 6) When an admin rejected the ad. The approval after it gives the waiting time back, two days at most.
alter table public.jobs add column if not exists rejected_at timestamptz;
