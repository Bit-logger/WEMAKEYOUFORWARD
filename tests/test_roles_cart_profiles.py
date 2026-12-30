"""Company-mail login, role-specific resumes, the cart, one table per profile section, and the employer history."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import json
import re
import pytest

import au_time
import app as app_module
import data
import inbox
import job_store
import payments
import profile_store
import role_skills
import seeker_store as store
from tests import conftest
from tests.fake_supabase import MIGRATION_010
from tests.test_api import JOB, application, employer, post, seeker, signed_in  # noqa: F401  (fixtures)
from tools import split_profiles

PROFILE = {"headline": "Python Developer", "phone": "0400 000 000", "skills": ["Python", "Flask", "Excel"], "interests": [],
           "education": [{"qualification": "BSc", "institution": "RMIT", "year": "2024"}],
           "experience": [{"title": "Developer", "company": "Acme", "start": "2020", "end": "2022", "description": "Used Docker"},
                          {"title": "Tester", "company": "Beta", "start": "2018", "end": "2020", "description": ""}],
           "visible_to_employers": True, "work_rights": "Citizen", "linkedin": "https://linkedin.com/in/x"}


@pytest.fixture
def ctx():
    with app_module.app.app_context():
        yield


@pytest.fixture
def before_009(fake_db, monkeypatch):
    monkeypatch.setattr(profile_store, "_split", False)
    for table in MIGRATION_010:
        fake_db.rows[table].clear()
    fake_db.missing_tables |= MIGRATION_010
    fake_db.missing_columns.add(("seeker_resumes", "target_role"))
    return fake_db


# --------------------------------------------------------------- login --
def test_employer_login_needs_a_company_mail(fake_db):
    fake_db.users["boss@gmail.com"] = "RightPassword1"
    client = signed_in("nobody")
    for path in ("/api/employer/login", "/api/employer/register"):
        resp = post(client, path, {"email": "boss@gmail.com", "password": "RightPassword1"})
        assert resp.status_code == 422 and "company" in resp.get_json()["errors"]["email"].lower()
    page = client.post("/employer/login", data={"csrf_token": "tok", "email": "boss@gmail.com", "password": "RightPassword1"})
    assert "company" in page.get_data(as_text=True).lower()
    with client.session_transaction() as s:
        assert "employer_id" not in s


@pytest.mark.parametrize("role, mail", [("employer", "hr@acme.com.au"), ("seeker", "me@gmail.com")])
def test_unconfirmed_mail_gets_a_new_link(role, mail, monkeypatch):
    sent = []

    def refuse(_credentials):
        exc = Exception("Email not confirmed")
        exc.code = "email_not_confirmed"
        raise exc
    auth = SimpleNamespace(auth=SimpleNamespace(sign_in_with_password=refuse, resend=sent.append))
    monkeypatch.setattr("db.get_auth_client", lambda: auth)
    resp = post(signed_in("nobody"), f"/api/{role}/login", {"email": mail, "password": "RightPassword1"})
    assert resp.status_code in (401, 422) and "Confirm your email" in resp.get_json()["error"]
    assert [s["email"] for s in sent] == [mail]


@pytest.mark.parametrize("role, mail, extra", [("employer", "hr@acme.com.au", {}), ("seeker", "me@gmail.com", {"full_name": "Ann Lee"})])
def test_the_confirmation_link_of_a_new_account_leads_to_its_login(role, mail, extra, monkeypatch):
    sent = []
    new = SimpleNamespace(user=SimpleNamespace(email=mail, identities=[{"provider": "email"}]), session=None)
    auth = SimpleNamespace(auth=SimpleNamespace(sign_up=lambda body: sent.append(body) or new))
    monkeypatch.setattr("db.get_auth_client", lambda: auth)
    resp = post(signed_in("nobody"), f"/api/{role}/register", {"email": mail, "password": "green-river-77-boat", **extra})
    assert resp.status_code in (200, 201), resp.get_json()
    assert [s["options"]["email_redirect_to"].endswith(f"/{role}/login") for s in sent] == [True]


# --------------------------------------------------------------- roles --
@pytest.mark.parametrize("text, skill, found", [
    ("I know JavaScript", "Java", False), ("Java, SQL", "Java", True), ("REST API design", "REST APIs", True),
    ("I like C and cs", "CSS", False), ("Node.js.", "Node.js", True), ("PostgreSQL", "SQL", False), ("Uses AWS.", "AWS", True),
    ("Built a dashboard", "Dashboards", True), ("", "Python", False)])
def test_mentions(text, skill, found):
    assert role_skills.mentions(text, skill) is found


def test_skills_depend_on_the_role(ctx):
    for role in ("Python Developer", "senior python engineer"):
        assert {"Python", "Django", "Flask"} <= set(role_skills.for_role(role))
    assert "Python" not in role_skills.for_role("Registered Nurse")
    assert "React" in role_skills.for_role("Front-End Developer") and "Git" in role_skills.for_role("Developer")
    assert role_skills.for_role("Zookeeper") == role_skills.for_role("Engineer") == role_skills.for_role("") == []
    for role in role_skills._ROLES:
        assert role_skills.for_role(role)[:3] == role_skills._ROLES[role][:3]


def shown(page):
    return json.loads(re.search(r'id="resume-data">(.*?)</script>', page)[1])["shown"]


def test_resume_follows_the_target_role(seeker, ctx):
    store.save_profile_fields(1, **PROFILE)
    answer = post(seeker, "/api/seeker/resume", {"summary": "x", "target_role": "Python Developer"}).get_json()["resume"]
    assert {"Python", "Flask", "Docker"} <= set(answer["role_skills_found"]) and "Django" in answer["role_skills_missing"]
    page = seeker.get("/seeker/resume").get_data(as_text=True)
    assert shown(page)["skills"][:2] == ["Python", "Flask"]                 # the skills of the role come first
    assert "Python Developer with experience as Developer at Acme. Skilled in Python and Flask. BSc from RMIT." in page
    post(seeker, "/api/seeker/resume", {"summary": "x", "target_role": "Data Analyst"})
    page = seeker.get("/seeker/resume").get_data(as_text=True)
    assert "Power BI" in page and shown(page)["skills"][:2] == ["Python", "Excel"]
    post(seeker, "/api/seeker/resume", {"summary": "y"})                    # role not sent: kept
    assert store.get_resume(1)["target_role"] == "Data Analyst"


def test_check_names_the_skills_of_the_role(seeker, monkeypatch):
    monkeypatch.setattr("groq_service.call_groq", lambda *a, **k: (None, "off"))
    form = {"target_role": "Python Developer", "resume_text": "Experience: Python and Flask at Acme"}
    report = seeker.post("/api/seeker/resume/analyze", data=form, headers={"X-CSRF-Token": "tok"}).get_json()["report"]
    assert report["role_have"] == ["Python", "Flask"] and "Django" in report["role_missing"]
    nurse = seeker.post("/api/seeker/resume/analyze", data={**form, "target_role": "Nurse"},
                        headers={"X-CSRF-Token": "tok"}).get_json()["report"]
    assert not nurse["role_have"] and "ats_score" not in nurse


# ------------------------------------------------------ profile tables --
def comparable(profile):
    return {k: profile[k] for k in PROFILE}


def test_profile_before_and_after_the_migration(before_009, ctx):
    fake = before_009
    store.save_profile_fields(1, **PROFILE)
    store.save_resume(1, "modern", "Text", "Python Developer")              # the column is missing: the rest is saved
    assert store.get_resume(1)["summary"] == "Text"
    assert comparable(store.get_profile(1)) == PROFILE and not fake.rows["seeker_basic"]
    old = dict(next(r for r in fake.rows["seeker_profiles"] if r["seeker_id"] == 1))

    fake.missing_tables.clear()
    assert comparable(store.get_profile(1)) == PROFILE                      # not copied yet: read from the old table
    store.save_profile_fields(1, headline="Lead")                           # the first save copies everything
    assert comparable(store.get_profile(1)) == {**PROFILE, "headline": "Lead"}
    assert next(r for r in fake.rows["seeker_profiles"] if r["seeker_id"] == 1) == old
    assert fake.rows["seeker_basic"][0]["phone"].startswith("enc:") and \
        all(r["company"].startswith("enc:") for r in fake.rows["seeker_experience"])
    store.save_profile_fields(1, experience=PROFILE["experience"][:1])      # fewer jobs than before
    assert store.get_profile(1)["experience"] == PROFILE["experience"][:1]


def test_copy_tool(before_009, ctx, capsys):
    store.save_profile_fields(1, **PROFILE)
    before_009.missing_tables.clear()
    assert split_profiles.main(run=False) == 0 and not before_009.rows["seeker_basic"]
    assert split_profiles.main(run=True) == 0 and "none" in capsys.readouterr().out
    assert comparable(store.get_profile(1)) == PROFILE
    assert split_profiles.main(run=True) == 0 and "Copied 0" in capsys.readouterr().out


def test_other_database_errors_do_not_look_like_an_old_database(before_009, ctx):
    before_009.missing_tables.clear()
    with mock.patch.object(profile_store, "get_db", side_effect=ConnectionError), pytest.raises(ConnectionError):
        store.save_profile_fields(1, headline="x")


def test_hiding_a_profile_works_after_the_copy(before_009, ctx):
    store.save_profile_fields(1, **PROFILE)
    before_009.missing_tables.clear()
    found = lambda: [c["id"] for c in store.search_candidates("python", "")[0]]  # noqa: E731
    assert found() == [1]
    store.save_profile_fields(1, visible_to_employers=False)                # the old row still says "visible"
    assert found() == []


# ---------------------------------------------------------------- cart --
def test_cart_keeps_unpaid_jobs(employer, application):
    job_id = post(employer, "/api/post-job", {**JOB, "title": "Cart Job"}).get_json()["job_id"]
    page = employer.get("/cart").get_data(as_text=True)
    assert f'data-cart-row="{job_id}"' in page and page.count("data-cart-row=") == 1      # the paid one is not in it
    answer = employer.get("/api/employer/cart").get_json()
    assert [j["id"] for j in answer["jobs"]] == [job_id] and answer["total"] == data.JOB_POST_PRICE
    assert "Cart Job" not in app_module.app.test_client().get("/jobs").get_data(as_text=True)
    assert app_module.app.test_client().get(f"/api/jobs/{job_id}").status_code == 404
    with app_module.app.app_context():
        job_store.go_live(job_store.get_job(job_id), 30)
    assert "Your cart is empty" in employer.get("/cart").get_data(as_text=True)


def test_cart_is_for_employers(seeker):
    assert seeker.get("/api/employer/cart").status_code == 401
    assert app_module.app.test_client().get("/cart").status_code == 302


def test_two_tabs_do_not_pay_twice(employer, monkeypatch):
    job_id = post(employer, "/api/post-job", JOB).get_json()["job_id"]
    other = post(employer, "/api/post-job", JOB).get_json()["job_id"]
    monkeypatch.setattr(payments, "enabled", lambda: True)
    cents = payments._minor(payments.job_price())

    def page(sid, owner, ids, total):
        terms = payments._terms(payments.KIND_JOB_BULK, payments.package(), "aud", employer_id=owner, job_ids=ids)
        return {"id": sid, "status": "open", "url": f"https://checkout.stripe.com/{sid}", "metadata": {**terms, "unit": str(total)}}
    api = mock.Mock()
    api.create.return_value = mock.Mock(url="https://checkout.stripe.com/new")
    with mock.patch.object(payments, "_stripe", return_value=mock.Mock(**{"checkout.Session": api})):
        pay = lambda ids: post(employer, "/api/payments/bulk-checkout", {"job_ids": ids}).get_json()["url"]  # noqa: E731
        api.list.return_value.auto_paging_iter.return_value = [page("same", "1", str(job_id), cents),
                                                               page("foreign", "2", str(job_id), cents)]
        assert pay([job_id]).endswith("/same") and not api.create.called and not api.expire.called
        api.list.return_value.auto_paging_iter.return_value = [page("part", "1", str(job_id), cents)]
        assert pay([job_id, other]).endswith("/new")
        api.expire.assert_called_once_with("part")
        assert api.create.call_args.kwargs["cancel_url"].endswith("/cart?cancelled=1")
        api.expire.reset_mock()
        api.list.return_value.auto_paging_iter.return_value = [page("old-price", "1", str(job_id), cents - 100)]
        assert pay([job_id]).endswith("/new")                               # the price changed: the old page is closed
        api.expire.assert_called_once_with("old-price")
        key = api.create.call_args.kwargs["idempotency_key"]
        api.list.side_effect = RuntimeError
        assert pay([job_id]).endswith("/new")                               # Stripe's list is down: paying still works
        assert api.create.call_args.kwargs["idempotency_key"] != key        # a closed page is never handed out again


# ------------------------------------------------- notices and history --
def test_one_notice_when_a_job_has_ended(application, fake_db, ctx):
    def news():
        return [n["kind"] for n in fake_db.rows["notifications"] if n["employer_id"] == 1 and n["kind"].startswith("end")]
    day = lambda n: (datetime.now(au_time.ZONE) + timedelta(days=n)).date().isoformat()  # noqa: E731
    job_store.update_job(application[0], live_from=day(-20))                # a closing date from before that is an old one
    for ends, expected in ((day(-30), []), (day(10), []), (day(0), ["ending"]), (day(-1), ["ending", "ended"])):
        job_store.update_job(application[0], closing_date=ends)
        inbox.job_end_notices()
        inbox.job_end_notices()
        assert news() == expected


def test_notice_when_the_paid_time_ended_earlier_today(application, fake_db, ctx):
    an_hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    job_store.update_job(application[0], closing_date=None, live_until=an_hour_ago)
    inbox.job_end_notices()
    assert [n["kind"] for n in fake_db.rows["notifications"] if n["employer_id"] == 1 and n["kind"].startswith("end")] == ["ended"]


def test_admin_sees_the_history_and_can_write(employer, application, fake_db, monkeypatch):
    url = "/api/admin/employers/1"
    assert employer.get(url + "/history").status_code in (401, 403, 404)
    assert post(employer, url + "/message", {"message": "x"}).status_code in (401, 403, 404)
    admin = {"id": "a", "email": "a@jobflex.test", "name": "A", "role": "super_admin", "permissions": [], "status": "active"}
    monkeypatch.setattr(app_module.admin_auth, "current_admin", lambda: admin)
    boss = signed_in("nobody")
    assert post(boss, url + "/message", {"message": " "}).status_code == 422
    assert post(boss, url + "/message", {"message": "Please add a salary."}).status_code == 201
    assert boss.post(url + "/message", json={"message": "x"}).status_code == 403                    # no token
    assert "Please add a salary." in employer.get("/employer/notifications").get_data(as_text=True)
    post(employer, f"/api/employer/jobs/{application[0]}/delete", {"confirm": "DELETE"})
    history = boss.get(url + "/history").get_json()["history"]
    assert {"Notice sent", "Job deleted by the employer"} <= {h["what"] for h in history}
    assert boss.get("/api/admin/employers/99999/history").status_code == 404
    assert 'data-employer-history="1"' in boss.get(f"/{app_module.ADMIN_PATH}").get_data(as_text=True)


# ------------------------------------------------------------ exposure --
def test_visitors_never_see_accounts_or_internals(application, seeker):
    client = app_module.app.test_client()
    secrets = [conftest.employer_auth.DEMO_EMAIL, conftest.seeker_auth.DEMO_EMAIL, "enc:v1", "service_role", "employer_id"]
    for path in ("/", "/jobs", f"/jobs/{application[0]}", "/companies", "/api/jobs", f"/api/jobs/{application[0]}", "/api/session",
                 "/employer/login", "/seeker/login", "/nothing", "/api/nothing"):
        text = client.get(path).get_data(as_text=True)
        assert not [s for s in secrets if s in text], path
    for path in ("/.env", "/app.py", "/static/../.env", "/supabase/schema.sql", "/postman/JOBFLEX.postman_collection.json"):
        assert client.get(path).status_code == 404
