# Admin control: payments, plans, jobs, applications, prices, website texts

## Before this version goes live

### 1. Database (once)

1. Open **Supabase** and choose the JOBFLEX project.
2. Click **SQL Editor**, then **New query**.
3. Open `supabase/migration_008_admin_control.sql`, copy everything, paste it, click **Run**.
4. Do the same with `supabase/migration_008_messages_alerts.sql` if you have not run it yet. The order does not matter.
5. The result of the first file must show `price_plans = 1` and `live_until = 1`.

It adds things only. Every job ad that is online at that moment gets 30 more days.
If the website goes live first, it keeps working, but payments cannot be listed and prices cannot be saved until the file is run.

### 2. Stripe messages (once)

1. Open **Stripe**, click **Developers**, then **Webhooks**.
2. Open the entry that ends with `/stripe/webhook` and edit its events.
3. Tick these seven and save:
   - `checkout.session.completed`
   - `checkout.session.async_payment_succeeded`
   - `checkout.session.async_payment_failed`
   - `payment_intent.payment_failed`
   - `charge.refunded`
   - `charge.dispute.created`
   - `charge.dispute.closed`

Stripe keeps test mode and live mode apart. When you change to the live key, add this webhook again in live mode and put its
new secret into `STRIPE_WEBHOOK_SECRET`. Admin -> Services tells you when the webhook or one of its events is missing.

## What each page does

| Page | What you can do | Permission | Passkey asked |
|---|---|---|---|
| Overview | What waits for you, the numbers of a period, the newest job ads and people | `dashboard.view` | no |
| Check jobs | Read ads one after the other: approve, reject, suspend, mark as checked, also several at once (50 at most) | `jobs.moderate` | no |
| Reports | Read what job seekers reported, mark it as resolved | `jobs.moderate` | no |
| Employers, Job seekers | Find an account, see its jobs or applications and its history | `users.manage` | no |
| Employers, Job seekers: delete | Remove the account | `users.manage` | yes |
| Insights | Where applications stand, places, industries, strongest ads, ads without applications | `dashboard.view` | no |
| Deletions | What was deleted, when and by whom | `audit.view` | no |
| Automation | Switch rules on or off, pause everything, see what was done | `settings.manage` | yes, to change it |
| Settings | Australia only or worldwide | `settings.manage` | yes |
| Download (jobs, employers, job seekers, applications, payments) | Save the whole list as a file for Excel | the permission of that list | yes |
| Payments | See who paid, how much, for what, and the status | `payments.view` | no |
| Payments: close a refund request | No money is moved | `payments.view` | yes |
| Plans | See end dates, "Due soon" (7 days or less), "Overdue" | `payments.view` | no |
| Jobs | Add, edit, change status | `jobs.edit` | no |
| Jobs: delete | Remove the job and its applications | `jobs.delete` | yes |
| Applications | Add, change stage | `applications.manage` | no |
| Applications: delete | Remove one application | `applications.manage` | yes |
| Prices | Create, edit, switch on or off, delete | `prices.manage` | yes |
| Website texts | Home, contact and footer, announcement, privacy, terms, refunds | `content.manage` | yes |
| Reviews | Read, publish, hide company reviews | `reviews.manage` | no |
| Reviews: delete | Remove a review | `reviews.manage` | yes |
| Services: see | Launch check, test email, end dates, links and steps | `services.manage` | no |
| Services: add, edit, remove | Change the reminder list | `services.manage` | yes |

The main admin has every permission. Other admins need the new ones ticked on the Administrators page.

## Rules

- **A paid job ad goes online by itself.** Nobody has to approve it first. "Check jobs" lists it for 14 days under
  "New online, not checked" until an admin marks it as checked. If the employer changes the text, it is listed again.
- "Waiting for you" lists ads that are offline until an admin decides. An ad that was never paid cannot be approved.
- The hints beside an ad (contact details, money asked from applicants, very short text, the same ad twice) are simple
  word checks. They can be wrong in both directions. They never decide anything.
- **Automation** runs every 15 minutes, after each payment and after an employer changes an ad. On from the start: mark safe
  ads as checked, close answered reports, the morning email. Off until you switch them on, because employers notice them:
  stop ads that ask for money, stop an ad after 3 reports, send back ads with an email address or phone number.
- Automation never deletes, never moves money, never blocks an account and never publishes a review. It takes at most 10 ads
  offline in 24 hours, then it emails the main admins and stops no more. A text you approved is never stopped again.
- An ad that automation takes offline keeps its paid days for up to 2 days, as after a rejection.
- The numbers on the overview compare a period with the same number of days before it. Days are Sydney days.
- Search with **Ctrl K**. What you type is never put in an address or in the audit log.
- In "Check jobs": **J** and **K** go to the next and the previous ad, **A** approves or marks as checked, **R** rejects.
- A downloaded list holds personal data. Delete the file when you no longer need it. Every download is in the audit log.
- **Paid** is shown only after Stripe's signed message. The page a customer returns to never makes a payment "Paid".
- Nothing renews by itself. One payment is one job ad for the days in its price.
- An employer can choose an earlier closing date. The ad then ends on that day.
- After the last day a job ad leaves the public website. The employer still sees it and can pay again.
- A price change counts for the next purchase. An open checkout keeps the price the customer saw.
- There is always at least one price for posting a job.
- **Paid, but the job is not online** means Stripe took the money but publishing failed. Stripe keeps trying for about 3 days.
- Refunds are made in Stripe and appear on the Payments page. The employer gets an email. A full refund ends the paid time
  of the job: it goes offline unless another payment still covers it. After a part refund the job stays online.
- An employer can ask for a refund on their Billing page. You get an email, and the request is on the Payments page under
  "Refund requests". It is finished by a refund in Stripe, or by **Close without refund**.
- Website texts are plain text. HTML and code are shown as text and never run.

- Company reviews (`supabase/migration_009_questions_reviews.sql` needed): only people who applied to the company can write
  one. It is shown after an admin publishes it, without the writer's name. A changed review waits for the admin again.
  When someone reports a review, it appears on the Reports page.
- Services starts with the launch check: what this server still needs, and a button that sends a test email to yourself.
  It shows names of settings, never their values. Below it is a reminder list. It never pays or renews.
  The overview warns 30 days before a date. After a renewal, type the next date. No SQL file is needed. Never type passwords there.
- Questions for applicants: change them on the job's edit page. Answers already given keep the old wording.

## For developers

- `admin_desk.py` holds what waits and how an ad is decided, `admin_people.py` the people, the search and the downloads,
  `admin_insights.py` the numbers. The design is in `static/css/admin.css`, the frame in `templates/admin_auth/_shell.html`.
- `admin_auto.py` holds the automation: a rule is an entry in `QUIET` or `OFFLINE` and a function in `WORK`. The switches are in
  `app_settings` (`automation`), also what was stopped (`auto-stopped:<number>:<fingerprint>`). `automation-ran` is the last run.
- "Checked" is stored in `app_settings` as `job-checked:<number>:<fingerprint of the text>`. No SQL file is needed.
- `price_plans.py` is the only source of prices. `JOB_POST_PRICE` counts only until that price is first saved on
  the Prices page. JOBFLEX is free for job seekers.
- `payments.fulfill()` records a sale; `source="webhook"` confirms it. A failed webhook answers 500 so Stripe sends it again.
- `site_content.py` holds the list of editable texts; changes are stored in `app_settings` as `content:<group>`.
- Admin scripts ask with `JFDialog` (`static/js/admin-ui.js`), never with the browser's own boxes.
- A new admin API must be listed in `admin_manage.API_RULES`, and in `CALLS` in `tests/test_control_records.py`.
