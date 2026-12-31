# Backups

The website keeps all its data in Supabase. The Free plan has **no backups**: what is deleted by mistake is gone.

## 1. Daily backups (owner, once)

1. Supabase -> Organization -> Billing -> Change subscription plan -> **Pro**.
2. The next day: Database -> Backups. A backup of last night must be listed. Supabase keeps the last 7 days.

These backups hold the tables. They do **not** hold the files in Storage (buckets
`candidate-cvs`, `company-logos` and `message-files`): copy these buckets too, for example with the Supabase CLI.

## 2. A copy somewhere else (once a week)

1. Supabase does not let newer projects download the daily backup. Make your own copy with the
   [Supabase CLI](https://supabase.com/docs/reference/cli/supabase-db-dump): `supabase db dump --linked -f schema.sql`, then
   `supabase db dump --linked --data-only -f data.sql`.
2. Keep it in a private, encrypted place that is not Supabase and not GitHub: it holds personal data.
3. Delete copies older than 30 days, so that deleted accounts do not stay in old copies.

`DATA_ENCRYPTION_KEY` and `ADMIN_ENCRYPTION_KEYS` (Azure Key Vault) must be kept too, apart from the backup. Without it names, phone numbers, CV texts
and messages in a backup can't be read by anybody.

## 3. Test a restore (before the launch, then every 3 months)

A backup that was never restored is a guess. Never test on the live project.

1. Supabase -> New project, for example `jobflex-restore-test`. Database -> Backups -> Restore to a new project does both at once.
2. Compare the number of rows with the live project (SQL Editor, in both):

   ```sql
   select (select count(*) from jobs) jobs, (select count(*) from seekers) seekers, (select count(*) from employers) employers,
          (select count(*) from applications) applications, (select count(*) from payments) payments;
   ```
3. Start the website on your own computer with the address and keys of the **test** project and the same
   `DATA_ENCRYPTION_KEY`. Open one job and one profile: names must be readable.
4. Write the date and the result here, then delete the test project.

| Date | Backup of | Rows the same | Names readable | Who |
|---|---|---|---|---|
| not done yet | | | | |

## Change the encryption key

1. Make a backup.
2. `DATA_ENCRYPTION_KEYS=<new>,<old>` and restart. New data uses the new key; old data can still be read.
3. `python tools/encrypt_existing_data.py --rotate`
4. Check a few profiles, then remove the old key. Keep it with the old backups: they need it.

Do not use this tool from a version before 30 December 2026: it mixed up the work history of people with several jobs.

## If data is lost

1. Write down the time. Stop the website in Azure (App Service -> Stop), so that nothing new is written.
2. Database -> Backups -> the last good backup -> Restore. Everything that came in after that backup is lost.
3. Start the website, open `/readyz`, one job and one company. Compare the payments with Stripe -> Payments.
