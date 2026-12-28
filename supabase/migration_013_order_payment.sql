-- Links each job order to the Stripe payment that paid for it, so that an invoice shows the days that were bought and a
-- refund. Changes no amounts. Safe to run more than once. The app works without it, but invoices then do not show refunds.
alter table public.job_orders add column if not exists payment_session text;
alter table public.job_orders add column if not exists days integer;

-- Older orders: the employer's last payment in the hour before the order. It can cover several orders, so its amount is a
-- multiple of theirs. The quantity is not used: payments from before migration 008 do not have the right one.
update public.job_orders o set payment_session = (
  select p.stripe_session_id from public.payments p
  where p.employer_id = o.employer_id and p.package = o.package and p.status in ('paid', 'refunded', 'part_refunded')
    and mod(p.amount, nullif(o.amount, 0)) = 0
    and p.created_at between o.created_at - interval '1 hour' and o.created_at + interval '1 minute'
  order by p.created_at desc limit 1)
where o.payment_session is null;
