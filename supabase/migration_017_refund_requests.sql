-- =====================================================================
-- JOBFLEX migration 017: an employer can ask for a refund on the Billing page.
-- Run ONCE in Supabase -> SQL Editor -> New query -> paste -> Run.  Safe to run again.
--
-- ADDS 3 empty columns to payments. Does NOT delete, rename or change any existing table, column or row.
-- The site keeps working if this has not been run yet: the "Request a refund" link is then not shown.
-- =====================================================================
alter table public.payments add column if not exists refund_requested_at timestamptz;
alter table public.payments add column if not exists refund_reason       text;          -- stored encrypted
alter table public.payments add column if not exists refund_declined_at  timestamptz;   -- an admin closed it without a refund
