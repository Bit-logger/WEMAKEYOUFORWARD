"""Offline stand-in for the whole Supabase project (tables, Auth, Storage), so tests never need real keys.

It models what the app relies on: column names and defaults from supabase/*.sql, unique keys, ON DELETE CASCADE,
PostgREST's 1,000-row response limit, and PostgREST error codes for a missing table / column / duplicate.
It is NOT a replacement for one real test against a Supabase test project before launch.
(tests/fake_postgrest.py is the stricter model used for the admin sign-in table.)
"""
import copy
import json
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

MAX_ROWS = 1000
NOW = object()          # column default: now()


class APIError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code


SCHEMA = {
    "ended_sessions": dict(key_hash=None, ended_at=NOW),
    "employers": dict(email=None, password_hash=None, google_sub=None, onboarding_complete=False, is_demo=False,
                      created_at=NOW, last_login_at=None, sessions_valid_after=None, email_notifications=True,
                      owner_id=None, totp_secret=None, totp_last_step=0, recovery_codes=[], new_email=None,
                      new_email_user=None),
    "company_invites": dict(employer_id=None, email=None, created_at=NOW),
    "waiting_emails": dict(to_address=None, subject=None, body=None, tries=1, next_try=NOW, created_at=NOW),
    "companies": dict(employer_id=None, name=None, country=None, registered_name=None, is_registered=True, abn=None,
                      contact_first=None, contact_last=None, phone_country=None, phone=None, updated_at=NOW,
                      logo_path=None, about="", website=""),
    "seekers": dict(email=None, password_hash=None, google_sub=None, full_name="", plan="free", is_demo=False,
                    created_at=NOW, last_login_at=None, sessions_valid_after=None, email_notifications=True,
                    totp_secret=None, totp_last_step=0, recovery_codes=[], new_email=None, new_email_user=None),
    "seeker_profiles": dict(seeker_id=None, headline="", phone="", location="", education=[], experience=[],
                            no_experience=False, skills=[], interests=[], pref_job_type="", pref_work_mode="",
                            pref_location="", work_rights="", linkedin="", portfolio="", updated_at=NOW,
                            visible_to_employers=True),
    "seeker_resumes": dict(seeker_id=None, template="modern", summary="", target_role="", content="", updated_at=NOW),
    "applications": dict(seeker_id=None, job_id=None, status="Applied", cover_note="", applied_at=NOW,
                         updated_at=NOW, stage="New", interview_at=None, interview_details=None, feedback=None, answers=None,
                         employer_note=None),
    "saved_jobs": dict(seeker_id=None, job_id=None, saved_at=NOW),
    "jobs": dict(employer_id=None, is_demo=False, title=None, company=None, company_initials="",
                 company_color="#5D4FE0", location="", type="Full-time", mode="On-site", experience="Entry level",
                 industry="Technology", salary_min=0, salary_max=0, tags=[], closing_date=None, featured=False,
                 urgent=False, status="Draft", views=0, about_role="", responsibilities=[], requirements=[],
                 benefits=[], about_company="", package=None, created_at=NOW, updated_at=NOW,
                 published_at=None, live_from=None, live_until=None, questions=[], rejected_at=None),
    "job_orders": dict(employer_id=None, job_id=None, package=None, amount=0, created_at=NOW, payment_session=None,
                       days=None, job_title=None, refunded_amount=0),
    "admin_reports": dict(type=None, reason="", target="", status="Open", created_at=NOW, job_id=None,
                          reporter_id=None),
    "deletion_log": dict(entity=None, entity_id=None, actor_role=None, actor_id=None, detail="", created_at=NOW),
    "payments": dict(stripe_session_id=None, kind=None, amount=0, currency="aud", employer_id=None, seeker_id=None,
                     job_id=None, package=None, status="paid", created_at=NOW,
                     payment_intent=None, confirmed_by=None, description=None, quantity=1, refunded_amount=0,
                     updated_at=NOW, refund_requested_at=None, refund_reason=None, refund_declined_at=None),
    "price_plans": dict(id=None, audience=None, name=None, tagline="", price=None, days=None, features=[],
                        featured=False, active=True, sort=100, deleted_at=None, created_at=NOW, updated_at=NOW),
    "app_settings": dict(key=None, value=None, updated_at=NOW),
    # migration_007
    "seeker_cvs": dict(seeker_id=None, storage_path=None, file_name="", content_type=None, size_bytes=0,
                       uploaded_at=NOW),
    "login_failures": dict(key_hash=None, failed_at=NOW),
    "seeker_interview_plans": dict(seeker_id=None, plan=None, updated_at=NOW),
    # migration_008
    "saved_searches": dict(seeker_id=None, keywords="", location="", filters={}, frequency="daily", last_run_at=NOW,
                           created_at=NOW),
    "messages": dict(application_id=None, sender=None, body=None, created_at=NOW, file_path=None, file_name=None, file_size=None),
    "conversation_blocks": dict(application_id=None, blocked_by=None, created_at=NOW),
    "notifications": dict(seeker_id=None, employer_id=None, application_id=None, kind=None, title=None, body="",
                          link="", read_at=None, created_at=NOW),
    # migration_009
    "company_reviews": dict(seeker_id=None, company_key=None, company=None, rating=None, title=None, body=None,
                            status="Waiting", created_at=NOW, updated_at=NOW, reply=None, reply_status=None, reply_at=None),
    # migration_010
    "seeker_basic": dict(seeker_id=None, headline="", phone="", location="", no_experience=False, updated_at=NOW),
    "seeker_education": dict(seeker_id=None, position=None, qualification="", institution="", year=""),
    "seeker_experience": dict(seeker_id=None, position=None, title="", company="", started="", ended="", description=""),
    "seeker_skills": dict(seeker_id=None, skills=[], interests=[], updated_at=NOW),
    "seeker_preferences": dict(seeker_id=None, pref_job_type="", pref_work_mode="", pref_location="", work_rights="",
                               linkedin="", portfolio="", visible_to_employers=False, updated_at=NOW),
}
MIGRATION_008_ADMIN_COLUMNS = {("payments", c) for c in ("payment_intent", "confirmed_by", "description", "quantity",
                                                         "refunded_amount", "updated_at")} | \
    {("jobs", c) for c in ("live_from", "live_until")}
# CHECK constraints the app has to respect
ALLOWED = {("payments", "kind"): {"job_package", "job_bulk", "seeker_premium"},
           ("company_reviews", "status"): {"Waiting", "Published", "Hidden"},
           ("messages", "sender"): {"employer", "seeker"},
           ("saved_searches", "frequency"): {"off", "instant", "daily", "weekly"},
           ("jobs", "status"): {"Draft", "Pending", "Approved", "Rejected", "Review", "Suspended", "Paused", "Closed"},
           ("price_plans", "audience"): {"employer", "seeker"}}
MIGRATION_009, MIGRATION_009_COLUMNS = {"company_reviews"}, {("jobs", "questions"), ("applications", "answers")}
MIGRATION_007 = {"seeker_cvs", "login_failures", "seeker_interview_plans"}
MIGRATION_010 = {"seeker_basic", "seeker_education", "seeker_experience", "seeker_skills", "seeker_preferences"}
MIGRATION_008 = {"saved_searches", "messages", "notifications"}
MIGRATION_008_COLUMNS = {("jobs", "published_at"), ("applications", "interview_at"), ("applications", "interview_details"),
                         ("applications", "feedback"), ("seekers", "email_notifications"),
                         ("employers", "email_notifications"), ("admin_reports", "job_id"),
                         ("admin_reports", "reporter_id")}
MIGRATION_015 = {"company_invites"}
MIGRATION_015_COLUMNS = {("companies", c) for c in ("logo_path", "about", "website")} | {("employers", "owner_id")} | \
    {(t, c) for t in ("employers", "seekers") for c in ("totp_secret", "totp_last_step", "recovery_codes", "new_email",
                                                        "new_email_user")}
PRIMARY_KEY = {"ended_sessions": ("key_hash",), "conversation_blocks": ("application_id", "blocked_by"),
               "companies": ("employer_id",), "seeker_profiles": ("seeker_id",), "seeker_resumes": ("seeker_id",),
               "saved_jobs": ("seeker_id", "job_id"), "app_settings": ("key",), "price_plans": ("id",),
               "seeker_cvs": ("seeker_id",),
               "seeker_interview_plans": ("seeker_id",), "seeker_basic": ("seeker_id",),
               "seeker_education": ("seeker_id", "position"), "seeker_experience": ("seeker_id", "position"),
               "seeker_skills": ("seeker_id",), "seeker_preferences": ("seeker_id",)}
UNIQUE = {"employers": [("email",), ("google_sub",)], "seekers": [("email",), ("google_sub",)],
          "applications": [("seeker_id", "job_id")], "payments": [("stripe_session_id",)],
          "admin_reports": [("job_id", "reporter_id")], "company_reviews": [("seeker_id", "company_key")],
          "company_invites": [("employer_id", "email")]}
# parent table -> [(child table, column)] removed together with the parent row
CASCADE = {"seekers": [(t, "seeker_id") for t in ("seeker_profiles", "seeker_resumes", "applications", "saved_jobs",
                                                  "seeker_cvs", "seeker_interview_plans", "saved_searches",
                                                  "notifications", "company_reviews", "seeker_basic", "seeker_education",
                                                  "seeker_experience", "seeker_skills", "seeker_preferences")],
           "employers": [(t, "employer_id") for t in ("companies", "jobs", "notifications", "company_invites")]
           + [("employers", "owner_id")],
           "jobs": [(t, "job_id") for t in ("applications", "saved_jobs")],
           "applications": [(t, "application_id") for t in ("messages", "notifications", "conversation_blocks")]}
# parent table -> [(child table, column)] emptied when the parent row is deleted (ON DELETE SET NULL)
SET_NULL = {"seekers": [("payments", "seeker_id"), ("admin_reports", "reporter_id")], "employers": [("payments", "employer_id"), ("job_orders", "employer_id")],
            "jobs": [("payments", "job_id"), ("job_orders", "job_id"), ("admin_reports", "job_id")]}
BUCKETS = ("candidate-cvs", "company-logos", "message-files")


class FakeSupabase:
    def __init__(self):
        self.lock = threading.RLock()
        self.rows = {t: [] for t in SCHEMA}
        self.next_id = {t: 1 for t in SCHEMA}
        self.next_id["jobs"] = 5000
        self.missing_tables = set()      # tables whose migration "has not been run"
        self.missing_columns = set()     # {(table, column)}
        self.users = {}                  # Supabase Auth: email -> password
        self.user_ids = {}               # Supabase Auth: email -> id, when it is not "id-<email>" (a changed address)
        self.files = {}                  # Storage: (bucket, path) -> (bytes, options)
        self.buckets = set(BUCKETS)
        self.queries = 0
        self.auth = _Auth(self)
        self.storage = SimpleNamespace(from_=lambda bucket: _Bucket(self, bucket))

    def table(self, name):
        return _Query(self, name)

    def snapshot(self):
        return copy.deepcopy((self.rows, self.next_id, self.users, self.files, self.user_ids))

    def restore(self, state):
        self.rows, self.next_id, self.users, self.files, self.user_ids = copy.deepcopy(state)
        self.missing_tables, self.missing_columns, self.buckets = set(), set(), set(BUCKETS)


class _Query:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.op, self.payload, self.cols = "select", None, "*"
        self.filters, self.orders, self.window, self.conflict = [], [], None, None
        self.count_mode = self.head = None

    def select(self, *cols, count=None, head=None):
        self.cols, self.count_mode, self.head = ",".join(cols) or "*", count, head
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def upsert(self, payload, on_conflict=None):
        self.op, self.payload, self.conflict = "upsert", payload, on_conflict
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def _filter(self, col, test):
        self.filters.append((col, test))
        return self

    def eq(self, col, val):
        return self._filter(col, lambda v: v == val)

    def neq(self, col, val):
        return self._filter(col, lambda v: v is not None and v != val)

    def like(self, col, pattern):
        assert pattern.endswith("%") and "%" not in pattern[:-1], "only 'starts with' is needed so far"
        return self._filter(col, lambda v: str(v or "").startswith(pattern[:-1]))

    def is_(self, col, val):
        assert val == "null"
        return self._filter(col, lambda v: v is None)

    def in_(self, col, vals):
        vals = list(vals)
        return self._filter(col, lambda v: v in vals)

    def gte(self, col, val):
        return self._filter(col, lambda v: v is not None and (v >= val if isinstance(v, int) else str(v) >= str(val)))

    def lt(self, col, val):
        return self._filter(col, lambda v: v is not None and (v < val if isinstance(v, int) else str(v) < str(val)))

    def order(self, col, desc=False):
        self.orders.append((col, desc))
        return self

    def limit(self, n):
        self.window = (0, n)
        return self

    def range(self, start, end):
        self.window = (start, end - start + 1)
        return self

    def execute(self):
        with self.db.lock:
            self.db.queries += 1
            if self.name not in SCHEMA or self.name in self.db.missing_tables:
                raise APIError("PGRST205", f"Could not find the table 'public.{self.name}' in the schema cache")
            data, count = self._run()
            return SimpleNamespace(data=json.loads(json.dumps(data)), count=count)

    # --------------------------------------------------------------------------------------------------
    def _check_cols(self, cols):
        for col in cols:
            if (col != "id" and col not in SCHEMA[self.name]) or (self.name, col) in self.db.missing_columns:
                raise APIError("PGRST204", f"Could not find the '{col}' column of '{self.name}' in the schema cache")

    def _check_values(self, payload):
        try:                                                # like PostgreSQL: no zero character, only complete letters
            stored = json.dumps(payload, ensure_ascii=False).encode()
        except UnicodeEncodeError as exc:
            raise APIError("22P02", "invalid input syntax for type json") from exc
        if b"\\u0000" in stored:
            raise APIError("22P05", "unsupported Unicode escape sequence")
        for col, value in payload.items():
            if value not in ALLOWED.get((self.name, col), (value,)):
                raise APIError("23514", f'new row violates check constraint "{self.name}_{col}_check"')

    def _keys(self):
        return [PRIMARY_KEY.get(self.name, ("id",))] + UNIQUE.get(self.name, [])

    def _conflicts(self, row, keys):
        return [r for r in self.db.rows[self.name]
                if any(all(row.get(c) is not None and r.get(c) == row.get(c) for c in key) for key in keys)]

    def _new_row(self, payload):
        self._check_cols(payload)
        self._check_values(payload)
        row = {k: (datetime.now(timezone.utc).isoformat() if v is NOW else copy.deepcopy(v))
               for k, v in SCHEMA[self.name].items() if (self.name, k) not in self.db.missing_columns}
        if self.name not in PRIMARY_KEY:
            row["id"] = self.db.next_id[self.name]
        row.update(payload)
        if isinstance(row.get("id"), int):
            self.db.next_id[self.name] = max(self.db.next_id[self.name], row["id"] + 1)
        return row

    def _run(self):
        rows = self.db.rows[self.name]
        self._check_cols([c for c, _ in self.filters])
        payload = json.loads(json.dumps(self.payload)) if self.payload is not None else None
        if self.op in ("insert", "upsert"):
            out = []
            for item in payload if isinstance(payload, list) else [payload]:
                keys = [tuple(self.conflict.split(","))] if self.conflict else self._keys()
                hit = self._conflicts(item, keys)
                if hit and self.op == "insert":
                    raise APIError("23505", "duplicate key value violates unique constraint")
                if hit:
                    self._check_cols(item)
                    self._check_values(item)
                    hit[0].update(item)
                    out.append(hit[0])
                else:
                    rows.append(self._new_row(item))
                    out.append(rows[-1])
            return out, None
        hits = [r for r in rows if all(test(r.get(c)) for c, test in self.filters)]
        if self.op == "update":
            self._check_cols(payload)
            self._check_values(payload)
            keys = [k for k in self._keys() if set(k) & set(payload)]
            for r in hits:
                if any(o is not r for o in self._conflicts({**r, **payload}, keys)):
                    raise APIError("23505", "duplicate key value violates unique constraint")
                r.update(payload)
            return hits, None
        if self.op == "delete":
            self._delete(self.name, hits)
            return hits, None
        for col, desc in reversed(self.orders):
            hits = sorted(hits, key=lambda r: (r.get(col) is not None, r.get(col)), reverse=desc)
        count = len(hits) if self.count_mode else None
        if self.head:
            return [], count
        start, size = self.window or (0, MAX_ROWS)
        hits = hits[start:start + min(size, MAX_ROWS)]
        return [self._project(r) for r in hits], count

    def _delete(self, table, gone):
        if not gone:
            return
        ids = {id(r) for r in gone}
        self.db.rows[table] = [r for r in self.db.rows[table] if id(r) not in ids]
        for child, col in CASCADE.get(table, []):
            parents = {r["id"] for r in gone}
            self._delete(child, [r for r in self.db.rows[child] if r.get(col) in parents])
        for child, col in SET_NULL.get(table, []):
            for row in self.db.rows[child]:
                if row.get(col) in {r["id"] for r in gone}:
                    row[col] = None

    def _project(self, row):
        cols = self.cols.replace(" ", "")
        if cols == "*":
            return dict(row)
        out = {}
        if "companies(" in cols:                    # embedded one-to-one resource used by the admin page
            cols = cols.split("companies(")[0].rstrip(",")
            out["companies"] = next((c for c in self.db.rows["companies"] if c["employer_id"] == row["id"]), None)
        names = cols.split(",")
        self._check_cols(names)
        return {**{c: row.get(c) for c in names}, **out}


class _Auth:
    """client.auth: the password sign-up / sign-in calls the app makes."""

    def __init__(self, db):
        self.db = db

    def sign_up(self, body):
        if body["email"] in self.db.users:
            return SimpleNamespace(user=SimpleNamespace(email=body["email"], identities=[]), session=None)
        self.db.users[body["email"]] = body["password"]
        return SimpleNamespace(user=SimpleNamespace(email=body["email"], identities=[{"provider": "email"}]),
                               session=None)

    @property
    def admin(self):
        """Only the calls that find or remove a login."""
        def list_users(page=1, per_page=50):
            return [self._user(e) for e in list(self.db.users)[(page - 1) * per_page:page * per_page]]

        def find(user_id):
            return next(u for u in list_users(per_page=10 ** 6) if u.id == user_id)
        return SimpleNamespace(list_users=list_users, delete_user=lambda i: self.db.users.pop(find(i).email),
                               get_user_by_id=lambda i: SimpleNamespace(user=find(i)))

    def _user(self, email, **more):
        return SimpleNamespace(id=self.db.user_ids.get(email, f"id-{email}"), email=email, **more)

    def change_email(self, old, new):
        """What happens at Supabase when somebody opens the confirmation links: same login, new address."""
        self.db.user_ids[new] = self._user(old).id
        self.db.users[new] = self.db.users.pop(old)

    def sign_in_with_password(self, body):
        if self.db.users.get(body["email"]) != body["password"]:
            raise APIError("invalid_credentials", "Invalid login credentials")
        return SimpleNamespace(user=self._user(body["email"]), session=SimpleNamespace(access_token="t"))


class _Bucket:
    def __init__(self, db, bucket):
        self.db, self.bucket = db, bucket

    def _check(self):
        if self.bucket not in self.db.buckets:
            raise APIError("404", "Bucket not found")

    def upload(self, path, file, file_options=None):
        self._check()
        if (self.bucket, path) in self.db.files:
            raise APIError("409", "The resource already exists")
        self.db.files[(self.bucket, path)] = (bytes(file), dict(file_options or {}))

    def remove(self, paths):
        self._check()
        return [{"name": p} for p in paths if self.db.files.pop((self.bucket, p), None)]

    def create_signed_url(self, path, expires_in, options=None):
        self._check()
        if (self.bucket, path) not in self.db.files:
            raise APIError("404", "Object not found")
        url = f"https://offline.supabase.invalid/storage/v1/object/sign/{self.bucket}/{path}?token=fake&exp={expires_in}"
        return {"signedURL": url, "signedUrl": url}
