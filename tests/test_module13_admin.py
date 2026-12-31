"""Module 13: admin panel. The sign-in itself (passkey + authenticator app) is tested in test_admin_auth_system.py."""
import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

import admin_auth
import admin_crypto
import admin_store
import app as app_module
import au_time
import auth_common
import job_store
from tests.control_helpers import admin  # noqa: F401
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401

AH = {"X-CSRF-Token": "csrf-test"}


def post(admin, path, body=None):  # noqa: F811
    return admin.client.post("/api/admin" + path, json=body if body is not None else {}, headers=AH)


def news(w, **match):  # noqa: F811
    return [n["title"] for n in w.db.rows["notifications"] if all(n.get(k) == x for k, x in match.items())]


def edit(w, c, job, **over):  # noqa: F811
    form = {"title": "Zebra Keeper Two", "description": "Feed the zebras. " * 5, "location": "Perth, Western Australia, Australia", "industry": "Technology", "type": "Full-time",
            "mode": "On-site", "experience": "1-3 years", "salary_min": 60000, "salary_max": 70000, "responsibilities": "Feed", "requirements": "Care", "skills": "Care", **over}
    return c.put(f"/api/employer/jobs/{job}", json=form, headers=H)


@case("M13-F01", "Dashboard", "Dashboard numbers and lists", "Open the dashboard", "2 employers, 3 jobs, 2 applications (test world)", "Page opens and lists the job, both people", "P1", "High")
def test_f01(w, got, admin):  # noqa: F811
    html = admin.page("")
    got(f"Job listed {'Zebra Keeper' in html}; seeker listed {'Ann Example' in html}; employer listed {'a@acme-test.example' in html}")
    assert "Zebra Keeper" in html and "Ann Example" in html and "a@acme-test.example" in html


@case("M13-F02", "Approval", "Reject, review, suspend and approve a job", "Do each with a reason; look at the public page and the employer's notices", "Zebra Keeper", "Public only when approved; employer told each time", "P1", "High")
def test_f02(w, got, admin):  # noqa: F811
    out = []
    for action in ("reject", "review", "suspend", "approve"):
        code = post(admin, f"/jobs/{w.job_a}/moderate", {"action": action, "reason": "Because"}).status_code
        out.append((action, code, client().get(f"/jobs/{w.job_a}").status_code))
    n = news(w, employer_id=w.a, kind="job")
    got(f"{out}; notices {n}")
    assert [x[1:] for x in out] == [(200, 404), (200, 404), (200, 404), (200, 200)] and len(n) == 4


@case("M13-F03", "Approval", "Employer corrects a rejected paid job", "Reject a paid job; employer edits it and sends it again; admin approves", "20 paid days left", "Waits for approval without a new payment; paid days are kept", "P1", "High")
def test_f03(w, got, admin):  # noqa: F811
    until = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
    w.row("jobs", id=w.job_a)["live_until"] = until
    job_store._invalidate()
    post(admin, f"/jobs/{w.job_a}/moderate", {"action": "reject"})
    c = client("employer", w.a)
    form = c.get(f"/post-job?job={w.job_a}").status_code
    r = edit(w, c, w.job_a)
    job_store.refresh()
    state = job_store.get_job(w.job_a)["status"]
    post(admin, f"/jobs/{w.job_a}/moderate", {"action": "approve"})
    job_store.refresh()
    ad = job_store.get_job(w.job_a)
    got(f"Form HTTP {form}; save HTTP {r.status_code}; then {state}; after approval {ad['status']}, {ad['days_left']} days, title {ad['title']!r}")
    assert form == r.status_code == 200 and state == "Pending" and ad["status"] == "Approved" and ad["days_left"] == 20 and ad["title"] == "Zebra Keeper Two"


@pytest.mark.parametrize("waited, back, how", [(1, 1, "button"), (5, 2, "button"), (5, 2, "form"), (0.5, 0.5, "last hours")])
def test_waiting_after_a_rejection_gives_two_days_back_at_most(w, admin, waited, back, how):  # noqa: F811
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=-1 if how == "last hours" else 480)               # its time ran out while it waited
    w.row("jobs", id=w.job_a).update(live_until=end.isoformat(), closing_date=au_time.day(end), status="Pending" if how != "last hours" else "Rejected",
                                     rejected_at=(now - timedelta(days=waited)).isoformat())
    job_store._invalidate()
    if how == "last hours":                                                       # no second payment
        edit(w, client("employer", w.a), w.job_a, closing_date="")
        assert w.row("jobs", id=w.job_a)["status"] == "Pending"
    if how == "form":
        job = job_store.get_job(w.job_a)
        form = {k: job[k] for k in ("title", "company", "location", "type", "mode", "experience", "industry", "salary_min", "salary_max", "closing_date", "about_role")}
        assert post(admin, f"/jobs/{w.job_a}", {**form, "employer_id": w.a, "salary_min": 60000, "salary_max": 70000, "live_until": au_time.day(end), "status": "Approved"}).status_code == 200
    else:
        post(admin, f"/jobs/{w.job_a}/moderate", {"action": "approve"})
    row = w.row("jobs", id=w.job_a)
    gained = (au_time.parse(row["live_until"]) - end) / timedelta(days=1)
    assert row["status"] == "Approved" and row["rejected_at"] is None and abs(gained - back) < 0.01
    if how != "last hours":
        assert row["closing_date"] == au_time.day(row["live_until"])
        post(admin, f"/jobs/{w.job_a}/moderate", {"action": "approve"})            # a second click gives nothing more
        assert w.row("jobs", id=w.job_a)["live_until"] == row["live_until"]


@case("M13-F04", "Approval", "A rejected job without paid time can't get free days", "Reject; paid time is over; employer edits", "0 days left", "Becomes a draft that must be paid", "P1", "High")
def test_f04(w, got, admin):  # noqa: F811
    w.row("jobs", id=w.job_a).update(live_until=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), status="Rejected")
    job_store._invalidate()
    r = edit(w, client("employer", w.a), w.job_a)
    job_store.refresh()
    got(f"HTTP {r.status_code}; status {job_store.get_job(w.job_a)['status']}")
    assert r.status_code == 200 and job_store.get_job(w.job_a)["status"] == "Draft"


@case("M13-F05", "Applications", "Admin changes a stage", "Move Ann to Shortlisted", "Stage select", "Employer and applicant see it; applicant is told", "P1", "Medium")
def test_f05(w, got, admin):  # noqa: F811
    r = post(admin, f"/applications/{w.app_ann}/stage", {"stage": "Shortlisted"})
    n = news(w, seeker_id=w.ann)
    got(f"HTTP {r.status_code}; stage {w.row('applications', id=w.app_ann)['stage']}; notices {n}")
    assert r.status_code == 200 and len(n) == 1 and "shortlisted" in n[0]


@case("M13-F06", "Applications", "Admin deletes an application", "Delete Ann's application", "Button on the Applications page", "Gone, logged, applicant is told", "P1", "Medium")
def test_f06(w, got, admin):  # noqa: F811
    r = post(admin, f"/applications/{w.app_ann}/delete")
    n = news(w, seeker_id=w.ann)
    log = [x["entity"] for x in w.db.rows["deletion_log"]]
    got(f"HTTP {r.status_code}; left {w.row('applications', id=w.app_ann)}; log {log}; notices {n}")
    assert r.status_code == 200 and not w.row("applications", id=w.app_ann) and "application" in log and len(n) == 1


@case("M13-F07", "Users", "Admin deletes accounts", "Delete a seeker and an employer", "Ann, employer A", "Data gone; both get an email", "P1", "Medium")
def test_f07(w, got, admin, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(auth_common, "send_email", lambda to, s, b: sent.append((to, s)))
    a = post(admin, f"/users/seeker/{w.ann}/delete").status_code
    b = post(admin, f"/users/employer/{w.b}/delete", {"reason": "Fake company"}).status_code
    mails = [t for t, s in sent if "account was deleted" in s]
    got(f"HTTP {a}/{b}; left {w.row('seekers', id=w.ann)}, {w.row('employers', id=w.b)}; deletion emails to {mails}")
    assert a == b == 200 and not w.row("seekers", id=w.ann) and not w.row("employers", id=w.b) and sorted(mails) == ["ann@people.example", "b@beta-test.example"]


@case("M13-F08", "Users", "Message to an employer and history", "Send a notice; open the history", "Please add a salary", "Employer sees it; it is in the history", "P2")
def test_f08(w, got, admin):  # noqa: F811
    r = post(admin, f"/employers/{w.a}/message", {"message": "Please add a salary"})
    h = admin.client.get(f"/api/admin/employers/{w.a}/history").get_json()["history"]
    got(f"HTTP {r.status_code}; history {[x['what'] for x in h][:3]}")
    assert r.status_code == 201 and any("Please add a salary" in x["detail"] for x in h)


@case("M13-F09", "Jobs", "Admin adds and edits a job", "Create for employer A; change the title", "Admin job form", "Saved and public", "P2")
def test_f09(w, got, admin):  # noqa: F811
    form = {"title": "Admin Job", "company": "Acme Test", "employer_id": w.a, "location": "Perth", "type": "Full-time", "mode": "Remote", "experience": "1-3 years",
            "industry": "Technology", "salary_min": "1000", "salary_max": "2000", "status": "Approved", "about_role": "x"}
    r = post(admin, "/jobs", form)
    e = post(admin, f"/jobs/{r.get_json()['id']}", {**form, "title": "Admin Job 2"})
    html = client().get(f"/jobs/{r.get_json()['id']}")
    got(f"HTTP {r.status_code}/{e.status_code}; public HTTP {html.status_code}, new title {'Admin Job 2' in html.get_data(as_text=True)}")
    assert r.status_code == e.status_code == 200 and "Admin Job 2" in html.get_data(as_text=True)


@case("M13-F10", "Encryption", "Admin secrets can be re-encrypted with a new key", "Encrypt; put a new key in front; read; remove the old key; read", "Two Fernet keys", "Readable with both keys, a clear error with the wrong key", "P1", "High")
def test_f10(got, monkeypatch):
    one, two = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("ADMIN_ENCRYPTION_KEYS", one)
    secret = admin_crypto.encrypt("TOTPSECRET")
    monkeypatch.setenv("ADMIN_ENCRYPTION_KEYS", f"{two},{one}")
    both = admin_crypto.decrypt(secret)
    monkeypatch.setenv("ADMIN_ENCRYPTION_KEYS", two)
    try:
        wrong = admin_crypto.decrypt(secret)
    except admin_crypto.KeyConfigError as exc:
        wrong = f"KeyConfigError: {str(exc)[:40]}"
    got(f"Text readable in storage: {'TOTPSECRET' in secret}; after rotation {both == 'TOTPSECRET'}; wrong key -> {wrong}")
    assert "TOTPSECRET" not in secret and both == "TOTPSECRET" and wrong.startswith("KeyConfigError")


@case("M13-F11", "Storage", "Admin store on a developer's computer", "Insert, read, replace with an old version, delete", "SQLite store", "Works; an old version is refused", "P2")
def test_f11(got, monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_STORE_BACKEND", "local")
    monkeypatch.setenv("ADMIN_LOCAL_STORE_PATH", str(tmp_path / "a.sqlite3"))
    admin_store.reset_cache()
    try:
        s = admin_store.get_store()
        tag = s.insert("Admins", "admin", "x", {"a": 1})
        s.replace("Admins", "admin", "x", {"a": 2}, tag)
        out = [s.get("Admins", "admin", "x")["a"], len(s.list("Admins", "admin"))]
        for again in (lambda: s.replace("Admins", "admin", "x", {"a": 3}, tag), lambda: s.insert("Admins", "admin", "x", {})):
            try:
                again(); out.append("accepted")
            except admin_store.Conflict:
                out.append("Conflict")
        s.delete("Admins", "admin", "x")
        out.append(s.get("Admins", "admin", "x"))
    finally:
        monkeypatch.undo()
        admin_store.reset_cache()
    got(out)
    assert out == [2, 1, "Conflict", "Conflict", None]


@case("M13-N01", "Broken input", "Every admin action with wrong data", "Send 12 kinds of wrong values to every changing admin API", "null, numbers, lists, objects, very long text, wrong types in every field", "4xx answers, never a server error", "P1", "High")
def test_n01(w, got, admin):  # noqa: F811
    fields = ("action", "reason", "status", "stage", "scope", "email", "job_id", "title", "price", "days", "name", "active", "message", "confirm", "employer_id", "salary_min", "tags",
              "questions", "features", "closing_date", "live_until", "link", "steps", "due", "company", "location", "type", "mode", "experience", "industry")
    bad, total = [], 0
    for rule in app_module.app.url_map.iter_rules():
        if not str(rule).startswith("/api/admin/") or "POST" not in rule.methods:
            continue
        for ids in (str(w.job_a), str(w.app_ann), "999999", "9" * 23):
            path = str(rule)
            for a in rule.arguments:
                kind = {"user_type": "seeker", "group": "home", "price_id": "standard", "service_id": "azure"}.get(a, ids)
                path = path.replace(next(p for p in (f"<int:{a}>", f"<{a}>") if p in path), kind)
            for value in (None, 5, -1, 1.5, True, [], {}, [1], {"a": 1}, "x" * 9000, "\x00", "9" * 400):
                r = admin.client.post(path, json={f: value for f in fields}, headers=AH)
                total += 1
                if r.status_code >= 500:
                    bad.append((path[:60], str(value)[:12], r.status_code))
    got(f"{total} requests; server errors {len(bad)}: {sorted({b[0] + ' ' + b[1] for b in bad})[:6]}")
    assert not bad


@case("M13-N02", "Broken input", "Sign-in and recovery with wrong data", "Send wrong types to every admin sign-in address", "null, numbers, lists, objects, long text", "4xx answers, never a server error", "P1", "High")
def test_n02(got, monkeypatch):
    from tests.test_admin_auth_system import FakeSupabase, ORIGIN, RP_ID
    env = {"ADMIN_ENCRYPTION_KEYS": Fernet.generate_key().decode(), "ADMIN_SETUP_TOKEN": "s" * 40, "ADMIN_WEBAUTHN_RP_ID": RP_ID, "ADMIN_WEBAUTHN_ORIGINS": ORIGIN,
           "ADMIN_STORE_BACKEND": "supabase", "ADMIN_SUPABASE_URL": "https://unit-test.supabase.invalid", "ADMIN_SUPABASE_SERVICE_ROLE_KEY": "x"}
    for k, x in env.items():
        monkeypatch.setenv(k, x)
    db = FakeSupabase()
    monkeypatch.setattr(admin_store, "_make_supabase_client", lambda url, key: db)
    admin_store.reset_cache()
    monkeypatch.setattr(admin_auth, "ip_rate_ok", lambda *a, **k: True)
    monkeypatch.setattr(admin_auth, "ip_locked", lambda *a, **k: False)
    monkeypatch.setattr(admin_auth, "admin_locked", lambda *a, **k: False)
    with app_module.app.test_request_context("/", base_url="http://localhost"):
        a = admin_auth.create_admin("real@jobflex.test", "Real Admin", "super_admin", [], "active", "test")
        def ready(x):
            x["totp_enc"] = admin_crypto.encrypt(admin_auth.new_totp_secret())
            admin_auth.issue_recovery_codes(x)
        admin_auth.update_admin(a["id"], ready)
    monkeypatch.setattr(admin_auth, "verify_admin_totp", lambda *a, **k: True)
    app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
    app_module.app.config["TESTING"] = False
    c, bad, total = client(), [], 0
    base = "/" + app_module.ADMIN_PATH
    for path in ("/api/login/options", "/api/login/passkey", "/api/login/totp", "/api/login/recovery", "/api/recover/lost-passkey", "/api/invite/open", "/api/enroll/passkey/options",
                 "/api/enroll/passkey/verify", "/api/enroll/totp/verify"):
        for value in (None, 5, 1.5, True, [], {}, [1], {"a": 1}, "x" * 9000, "\x00", "123456789012"):
            for email in (value, "real@jobflex.test"):
                r = c.post(base + path, json={"credential": value, "code": value, "email": email, "totp": value, "recovery_code": value, "token": value, "name": value}, headers=H)
                total += 1
                if r.status_code >= 500:
                    bad.append((path, str(value)[:8], r.status_code))
    admin_store.reset_cache()
    got(f"{total} requests; server errors {len(bad)}: {sorted({b[0] + ' ' + b[1] for b in bad})[:8]}")
    assert not bad


@case("M13-N03", "Failure", "Database fails on admin pages", "Every admin page while the database is down", "Simulated error", "503 or a page that works; never invented numbers or a crash", "P1", "Medium")
def test_n03(w, got, admin, monkeypatch):  # noqa: F811
    from tests.fake_supabase import _Query
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "0")
    def bad(self): raise ConnectionError("down")
    monkeypatch.setattr(_Query, "execute", bad)
    job_store._invalidate()
    app_module.app.config["TESTING"] = False
    out = {p: admin.client.get("/" + app_module.ADMIN_PATH + p).status_code for p in ("", "/payments", "/plans", "/jobs", "/applications", "/prices", "/reviews", "/services", "/content")}
    got(out)
    assert all(c in (200, 503) for c in out.values())


@case("M13-P01", "Performance", "Dashboard with 5,000 jobs", "Open dashboard and job list", "5,000 jobs", "Under 3 s offline", "P2")
def test_p01(w, got, admin):  # noqa: F811
    row = w.row("jobs", id=w.job_a)
    w.db.rows["jobs"] += [{**row, "id": 50000 + n, "title": f"Job {n}"} for n in range(5000)]
    job_store._invalidate()
    t = time.time(); admin.page(""); a = time.time() - t
    t = time.time(); admin.page("/jobs?q=job"); b = time.time() - t
    got(f"Dashboard {a:.2f} s, jobs page {b:.2f} s")
    assert a < 3 and b < 3


@case("M13-S01", "Access", "Nobody without an admin sign-in gets in", "Every admin page and API as visitor, seeker and employer", "All admin addresses", "Login page, 403 or 404", "P1", "Critical")
def test_s01(w, got):
    out, total = set(), 0
    for c in (client(), client("seeker", w.ann), client("employer", w.a)):
        for rule in app_module.app.url_map.iter_rules():
            path = str(rule)
            if not (path.startswith("/api/admin/") or path.startswith("/" + app_module.ADMIN_PATH)) or "/api/login" in path or "setup" in path:
                continue
            for a in rule.arguments:
                path = path.replace(f"<int:{a}>", "1").replace(f"<{a}>", "x")
            for method in rule.methods & {"GET", "POST"}:
                r = c.open(path, method=method, json={} if method == "POST" else None, headers=H)
                total += 1
                body = r.get_data(as_text=True)
                if r.status_code == 200 and ("Zebra Keeper" in body or "bob@people.example" in body):
                    out.add(("LEAK", path))
                if r.status_code == 200 and path.startswith("/api/admin/"):
                    out.add(("OPEN", path))
    got(f"{total} requests; problems {sorted(out)}")
    assert not out


@case("M13-S02", "Access", "Permissions of a guest admin", "Guest with only 'View dashboard' tries every changing API", "permissions = dashboard.view", "403 everywhere, nothing changes", "P1", "Critical")
def test_s02(w, got, admin):  # noqa: F811
    admin.permissions[:] = ["dashboard.view"]
    before, out = json.dumps(w.db.rows, default=str, sort_keys=True), {}
    for rule in app_module.app.url_map.iter_rules():
        path = str(rule)
        if path.startswith("/api/admin/") and "POST" in rule.methods:
            for a in rule.arguments:
                path = path.replace(f"<int:{a}>", "1").replace(f"<{a}>", "standard")
            out[path] = post(admin, path[len("/api/admin"):], {"action": "approve", "stage": "Hired"}).status_code
    html = admin.page("")
    got(f"{len(out)} APIs, answers {set(out.values())}; data changed {before != json.dumps(w.db.rows, default=str, sort_keys=True)}; personal data on the dashboard {'ann@people' in html}")
    assert set(out.values()) == {403} and before == json.dumps(w.db.rows, default=str, sort_keys=True) and "ann@people" not in html


@case("M13-S03", "Access", "Critical actions ask for the passkey again", "No fresh passkey check; delete a job, change a price", "reauth_fresh = no", "401 with 'reauth_required', nothing changes", "P1", "Critical")
def test_s03(w, got, admin):  # noqa: F811
    admin.fresh = False
    r = [post(admin, f"/jobs/{w.job_a}/delete"), post(admin, "/prices/standard", {"price": "1"}), post(admin, f"/users/seeker/{w.ann}/delete")]
    got(f"HTTP {[x.status_code for x in r]}; asks for passkey {[x.get_json().get('reauth_required') for x in r]}")
    assert [x.status_code for x in r] == [401] * 3 and w.row("jobs", id=w.job_a) and w.row("seekers", id=w.ann)


@case("M13-B01", "Real services", "A real passkey device", "Sign in with a phone or laptop passkey and an authenticator app", "Real device, https address", "Signed in", "P1", "High")
def test_b01(got):
    got("Not run: needs a real device. The server side is tested with a software passkey in test_admin_auth_system.py.")
    pytest.skip("needs a device")
