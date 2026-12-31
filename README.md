# JOBFLEX

A job marketplace: Flask, Jinja templates and plain JavaScript. Accounts, jobs, applications, messages, alerts, reviews,
payments and settings are stored in Supabase. Employers pay per job ad through Stripe Checkout; it is free for job seekers.

## Run it

```
pip install -r requirements.txt
# copy .env.example to .env and configure Supabase first
python app.py
```

Then open **http://127.0.0.1:5000**.

## Try it without the live database, and test the API in Postman

`python app.py` uses the database in `.env`. To use test data only:

```
pip install -r requirements-dev.txt
python tools/offline_server.py        # http://127.0.0.1:5050, test accounts are listed in that file
```

In Postman choose Import and select `postman/JOBFLEX.postman_collection.json`, fill in the emails and passwords under
Variables, and run the folders from top to bottom. The website uses the same API. `tests/test_api.py` runs the whole
collection too, so it can't go out of date.

- POST and PUT need the header `X-CSRF-Token`. `GET /api/session` returns it, and the collection sends it for you.
- 200 = done, 201 = created, 401 = log in, 403 = not allowed, 404 = not found, 422 = the fields in `errors` need fixing.
- Employers need a company email address, to register, to log in and to post jobs. Each side can send 25 messages per application (`MESSAGE_LIMIT` in `inbox.py`).

## Employer accounts (real authentication)

Employer registration, login, company-profile setup and the dashboard use Flask sessions:
accounts and company profiles are stored in Supabase, passwords are hashed,
forms are CSRF-protected, logins are rate-limited, and employer pages/APIs require a session.

| URL | Purpose |
|---|---|
| `/employer/register` | Create account (email + password, or Google) |
| `/employer/login` | Sign in · `/employer/forgot` password reset |
| `/employer/setup` | Company profile (first-time setup, and later edits via *Company Profile*) |
| `/dashboard/employer` | Dashboard (redirects to login / setup as needed) |

Quick start for a demo account matching the design mockup (2 jobs, 44 applications, 444 views):

```
flask --app app seed-demo      # prints demo@northlane.com.au + a password
```

Environment variables: copy `.env.example`; every setting is explained in [docs/ENVIRONMENT.md](docs/ENVIRONMENT.md).
All addresses of the JSON API: [docs/API.md](docs/API.md). Backups: [docs/BACKUP_AND_RESTORE.md](docs/BACKUP_AND_RESTORE.md).

Run the tests (no keys or database needed, they use an offline copy): `pip install -r requirements-dev.txt`, then
`python -m pytest tests`

The same tests on a real PostgreSQL (Linux): see the first lines of `tests/real_database.py`.

## Database

New database: run `supabase/schema.sql` in the Supabase SQL Editor, then the `migration_...` files in number order, up to
`migration_018_modules_9_to_16.sql` (there are two files with number 008: run both; there is no 014). Every file can be run again safely.

## Job seeker accounts (real authentication)

Job seekers have the same production-style auth as employers, using the same look and feel.

| URL | Purpose |
|---|---|
| `/seeker/register` · `/seeker/login` | Create account / sign in (email + password, or Google) · `/seeker/forgot` reset |
| `/dashboard/seeker` | Dashboard: profile completion, resume status, recommended jobs, upcoming interviews, quick access |
| `/jobs` | Find Jobs (Save and Apply need a seeker login; visitors are sent to log in and brought back) |
| `/seeker/profile` | My Profile: Basic info, Education, Skills & interests, Work experience, Additional details |
| `/seeker/applications` | My Applications: status set by the employer (Applied / Shortlisted / Interview / Offer / Hired / Rejected), interview details, feedback, withdraw |
| `/seeker/resume` | Resume Studio: AI resume generator, written review, 3 templates, edit on the page, Word file and PDF (browser print → Save as PDF) |
| `/seeker/matches` | All matches (JOBFLEX is free for job seekers) |
| `/seeker/alerts` | Saved searches and job alerts |
| `/seeker/messages` · `/seeker/notifications` | Messages with employers · the bell |
| `/seeker/interview-practice` | Interview Practice |
| `/seeker/account` | Emails, password, delete account |

How it works
- **Profile completion** is weighted: Basic 25, Education 20, Skills 25, Experience 20, Additional 10.
- **Matching engine** (`matching.py`) scores each live job 0-99 from skills (60), role/title fit (25),
  location (7), work mode (4) and job type (4), using the profile *and* resume text. Every
  seeker sees all matches from 40%.
- **Applying** stores one application in the database; the employer sees it as "New" on the applicants board.

Google sign-in: add **both** redirect URIs in Google Cloud:
`https://<your-domain>/employer/google/callback` and `https://<your-domain>/seeker/google/callback`.

## Demo mode (testing only)

Demo mode allows skipping the login, switching roles, sample jobs and publishing without payment. It is on when you run the
site on your own computer and off in production. `JOBFLEX_DEMO_MODE=1` or `0` forces it on or off: never set `1` on the live site.

## Main files

| File | What it does |
|---|---|
| `app.py` | Public pages, employer pages and their API, error pages, security headers |
| `api.py` | JSON API used by the website and Postman |
| `seeker_auth.py`, `employer_auth.py`, `auth_common.py`, `login_throttle.py` | Sign-up, sign-in, password reset, login lockout |
| `seeker_portal.py`, `seeker_store.py`, `profile_store.py`, `cv_files.py` | Job seeker pages, their data, CV files |
| `job_store.py`, `excel_service.py`, `questions.py` | Jobs, applicants, bulk upload, screening questions |
| `payments.py`, `price_plans.py`, `billing.py` | Stripe Checkout and webhook, prices, invoices |
| `inbox.py`, `job_alerts.py` | Messages, notifications, job alerts |
| `matching.py`, `insights.py`, `salary_guide.py`, `reviews.py` | Job matches, dashboard tips, salary guide, company reviews |
| `resume_builder.py`, `groq_service.py`, `role_skills.py`, `chatbot.py` | Resume, interview practice and chat (AI: `GROQ_API_KEY`; without it, basic answers that are labelled) |
| `admin_auth.py`, `admin_routes.py`, `admin_manage.py`, `admin_records.py`, `admin_store.py` | Admin sign-in (passkey and code) and admin pages: [ADMIN_AUTH.md](docs/ADMIN_AUTH.md), [ADMIN_CONTROL.md](docs/ADMIN_CONTROL.md) |
| `db.py`, `encryption.py`, `settings_store.py` | Database connection, encryption of personal data, settings |
| `runtime_config.py`, `security.py`, `client_ip.py`, `monitoring.py` | Start-up checks, headers and rate limits, visitor address, logs |
| `data.py` | Fixed lists, and sample jobs for demo mode |
| `gunicorn.conf.py`, `.github/workflows/ci-deploy.yml` | Web server, tests and deployment |

## Libraries

`requirements.txt` names the libraries, `constraints.txt` the exact versions that were tested. After changing one, run all
tests, then renew the versions in `constraints.txt`. The website runs on Python 3.12.

The secret Supabase key (`SUPABASE_SERVICE_ROLE_KEY`) is used on the server only. Never put it in JavaScript or in Git.
