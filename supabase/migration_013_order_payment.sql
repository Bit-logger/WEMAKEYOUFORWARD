-- Links each job order to the Stripe payment that paid for it, so that an invoice shows the days that were bought and a
-- refund. Changes no amounts. Safe to run more than once. The app works without it, but invoices then do not show refunds.
alter table public.job_orders add column if not exists payment_session text;
alter table public.job_orders add column if not exists days integer;

-- Older orders: the employer's last payment of the same price that was made in the hour before the order.
update public.job_orders o set payment_session = (
  select p.stripe_session_id from public.payments p
  where p.employer_id = o.employer_id and p.package = o.package and p.status in ('paid', 'refunded', 'part_refunded')
    and p.amount = o.amount * coalesce(p.quantity, 1)
    and p.created_at between o.created_at - interval '1 hour' and o.created_at + interval '1 minute'
  order by p.created_at desc limit 1)
where o.payment_session is null;
