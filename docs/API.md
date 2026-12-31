# JSON API

Everything the website does, for Postman or an app. A ready collection is in `postman/`. The admin API is in `ADMIN_CONTROL.md`.

- Send and receive JSON. Every answer has `ok`; an error has `error` (a sentence) and sometimes `errors` (per field).
- First `GET /api/session`. Send its `csrf_token` as header `X-CSRF-Token` with every POST and PUT. Signing in gives a new token.
- The sign-in is a cookie. There are no API keys, and other websites can't call the API from a browser.
- 200 or 201 done, 400 or 422 wrong data, 401 sign in first, 403 not allowed or old token, 404 not found, 409 not possible any more, 413 too large, 429 too many requests, 503 the database or a service does not answer: try again.

## Session

| Address | What it does |
|---|---|
| `GET /api/session` | Token for the X-CSRF-Token header, and who is signed in |
| `POST /api/{role}/login` | Sign in. role: seeker or employer. email, password |
| `POST /api/{role}/login/code` | Second step of signing in, when it is turned on. code |
| `POST /api/seeker/register` | full_name, email, password |
| `POST /api/employer/register` | company email, password |
| `POST /api/logout` | Sign out |

## Jobs (no login)

| Address | What it does |
|---|---|
| `GET /api/jobs` | Live jobs. q, location, type, mode, industry, experience, salary, page (25 per page) |
| `GET /api/jobs/{job_id}` | One live job |
| `POST /api/jobs/{job_id}/report` | Report a job to the admins. reason, details |
| `GET /api/geo/scope` | Australia only, or worldwide |
| `GET /api/geo/countries` | Countries |
| `GET /api/geo/meta/{country}` | Names of the regions of a country |
| `GET /api/geo/states` | country |
| `GET /api/geo/districts` | country, state |
| `GET /api/geo/cities` | country, state, district |
| `GET /api/geo/search` | City search. q |
| `POST /api/chat` | Question for the JOBFLEX helper. message, history |
| `GET /api/chat/hello` | First words and buttons of the helper |

## Job seeker: profile and resume

| Address | What it does |
|---|---|
| `GET /api/seeker/profile` | Whole profile |
| `GET /api/seeker/profile/{section}` | basic, education, skills, experience or additional |
| `POST /api/seeker/profile/{section}` | Save one section |
| `GET /api/seeker/resume` | Saved resume |
| `POST /api/seeker/resume` | Save the resume. content |
| `POST /api/seeker/resume/analyze` | Written advice for a resume (needs GROQ_API_KEY) |
| `POST /api/seeker/resume/generate` | Write a resume from notes, not saved (needs GROQ_API_KEY) |
| `POST /api/seeker/resume/word` | The resume as a Word file |
| `POST /api/seeker/resume/apply-to-profile` | Add its skills and summary to the profile |
| `POST /api/seeker/resume/reset` | Empty the resume |
| `POST /api/seeker/cv` | Upload a CV file (form data, field file) |
| `POST /api/seeker/cv/delete` | Delete the CV file |
| `POST /api/seeker/interview/generate` | Interview practice for a job (needs GROQ_API_KEY) |
| `POST /api/seeker/interview/answer` | Remember a quiz answer |
| `POST /api/seeker/interview/retrain` | New plan for weak topics (needs GROQ_API_KEY) |
| `POST /api/seeker/interview/ask` | Ask about a question (needs GROQ_API_KEY) |
| `POST /api/seeker/delete-account` | Delete the account. confirm: "DELETE" |

## Job seeker: jobs

| Address | What it does |
|---|---|
| `POST /api/jobs/{job_id}/apply` | Apply. cover_note, answers |
| `GET /api/seeker/applications` | My applications |
| `POST /api/seeker/applications/{application_id}/remove` | Withdraw |
| `POST /api/jobs/{job_id}/save` | Save or unsave |
| `GET /api/seeker/saved` | Saved jobs |
| `GET /api/seeker/searches` | Saved searches |
| `POST /api/seeker/searches` | Save a search |
| `POST /api/seeker/searches/{search_id}/frequency` | How often it is emailed. frequency |
| `POST /api/seeker/searches/{search_id}/delete` | Delete a search |
| `POST /api/companies/{company}/review` | Write a review |
| `POST /api/companies/{company}/review/delete` | Delete my review |
| `POST /api/reviews/{review_id}/report` | Report a review. reason |

## Employer

| Address | What it does |
|---|---|
| `GET /api/employer/company` | Company profile |
| `POST /api/post-job` | Save a job as a draft |
| `GET /api/employer/jobs` | My jobs |
| `GET /api/employer/jobs/{job_id}` | One of my jobs |
| `PUT /api/employer/jobs/{job_id}` | Change a draft, or correct a rejected job |
| `POST /api/employer/jobs/{job_id}/status` | Take an ad offline or show it again. open: true or false |
| `POST /api/employer/jobs/{job_id}/delete` | Delete a job. confirm: "DELETE" |
| `GET /api/employer/cart` | Jobs that are not paid for |
| `GET /api/employer/jobs/bulk-fields` | Columns of a file with many jobs |
| `POST /api/employer/jobs/parse-upload` | Read jobs from a file (form data, field file) |
| `POST /api/employer/jobs/parse-excel` | Old name of parse-upload |
| `POST /api/employer/jobs/bulk-upload` | Save the checked jobs as drafts. jobs |
| `POST /api/payments/job-checkout` | Payment page for one job. job_id, package (needs Stripe) |
| `POST /api/payments/bulk-checkout` | Payment page for many jobs. job_ids, package (needs Stripe) |
| `POST /api/checkout` | Publish without payment; test sites only |
| `GET /api/employer/applicants` | Applicants. page (25 per page) |
| `POST /api/applicants/{application_id}/stage` | Move to another stage. stage; for an interview also interview_at, interview_details; feedback |
| `POST /api/applicants/{application_id}/note` | Private note. note |
| `POST /api/employer/applications/{application_id}/delete` | Remove an application |
| `GET /api/employer/candidates` | Search job seekers who agreed to be found. q, location, page |
| `GET /api/employer/recommended` | People who fit one of my jobs. job |
| `POST /api/employer/jobs/{job_id}/invite` | Invite a job seeker. candidate_id |
| `POST /api/reviews/{review_id}/reply` | Answer a review of my company. reply |
| `POST /api/employer/delete-account` | Delete the account. confirm: "DELETE" |

## Messages

| Address | What it does |
|---|---|
| `GET /api/{role}/messages/{application_id}` | Messages. after: only newer than this message number |
| `POST /api/{role}/messages/{application_id}` | Send. body |
| `POST /api/{role}/messages/{application_id}/block` | Close or open the conversation. blocked |
| `POST /api/{role}/messages/{application_id}/report` | Tell the admins. reason |
| `GET /api/unread` | Numbers for the bell and the messages |

## Test sites only

| Address | What it does |
|---|---|
| `POST /api/demo-role` | Switch the sample role; 404 in production |
