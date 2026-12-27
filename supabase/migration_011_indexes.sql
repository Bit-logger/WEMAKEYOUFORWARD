-- Speeds up looking up (and deleting) the orders, payments, saved jobs and reports of one account or job.
-- Changes no data. Safe to run more than once.
create index if not exists job_orders_employer_idx on public.job_orders (employer_id);
create index if not exists job_orders_job_idx on public.job_orders (job_id);
create index if not exists payments_job_idx on public.payments (job_id);
create index if not exists saved_jobs_job_idx on public.saved_jobs (job_id);
create index if not exists admin_reports_reporter_idx on public.admin_reports (reporter_id);
