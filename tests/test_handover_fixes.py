"""Regression tests for the problems found in the handover audit of 28 December 2026."""
import io
import pathlib
import re
import time
import zlib

import httpx
import pytest
from openpyxl import load_workbook

import app as app_module
import auth_common
import chatbot
import cv_files
import excel_service
import job_store
import payments
import profile_store
import security
import seeker_store
from tests.control_helpers import admin, job, sale, seeker, stripe_on, webhook  # noqa: F401
from tests.test_job_form_rules import GOOD
from tests.test_questions_reviews_salary import client, employer, text  # noqa: F401


# ------------------------------------------------------- harmful PDFs --
def pdf(stream, pages=1):
    """A small PDF whose pages all show the same content."""
    packed = zlib.compress(stream, 9)
    parts = [b"<</Type/Catalog/Pages 2 0 R>>", b"", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
             b"<</Length %d/Filter/FlateDecode>>stream\n" % len(packed) + packed + b"\nendstream"]
    parts += [b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Resources<</Font<</F1 3 0 R>>>>/Contents 4 0 R>>"] * pages
    parts[1] = b"<</Type/Pages/Count %d/Kids[%s]>>" % (pages, b" ".join(b"%d 0 R" % (5 + i) for i in range(pages)))
    out, places = b"%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        places.append(len(out))
        out += b"%d 0 obj\n" % number + part + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(parts) + 1) + b"".join(b"%010d 00000 n \n" % p for p in places)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(parts) + 1, table)


def test_a_normal_pdf_is_still_read():
    raw = pdf(b"BT /F1 12 Tf 50 700 Td (Hello CV) Tj ET", 3)
    assert cv_files.extract_text(raw, "cv.pdf")[1].count("Hello CV") == 3


@pytest.mark.parametrize("words", [40_000, 15_000])       # over the limit of one page; and many pages just below it
def test_a_pdf_built_to_keep_the_server_busy_is_refused(monkeypatch, words):
    monkeypatch.setattr(cv_files, "PDF_SECONDS", 1)
    raw = pdf(b"BT /F1 1 Tf (abc) Tj ET " * words, 60)
    assert len(raw) < 20_000
    started = time.monotonic()
    with pytest.raises(cv_files.CVError):
        cv_files.extract_text(raw, "cv.pdf")
    assert not excel_service.parse_upload("jobs.pdf", raw)["ok"]
    assert time.monotonic() - started < 10                 # it took 55 seconds


# ------------------------------------------------- redirects, cookies --
@pytest.mark.parametrize("bad", ["/\t/evil.test", "/\n/evil.test", "/\r/evil.test", "//evil.test", "/\\evil.test", "https://evil.test"])
def test_login_never_leads_to_another_website(bad):
    assert auth_common.safe_next(bad) is None and auth_common.safe_next("/jobs?q=java#top") == "/jobs?q=java#top"


def test_expired_form_goes_back_to_this_site_only():
    c = app_module.app.test_client()
    def back(referrer):
        return c.post("/seeker/login", data={"email": "a@b.test"}, headers={"Referer": referrer}).headers["Location"]
    assert "evil" not in back("https://evil.test/x")
    assert back("http://localhost/seeker/register") == "http://localhost/seeker/register"


def test_chat_limit_does_not_depend_on_the_cookie():
    c = client(seeker_id=seeker())
    first = c.get_cookie("session").value
    codes = []
    for _ in range(chatbot.RATE_LIMIT + 3):
        c.set_cookie("session", first)                    # a script sends the same old cookie every time
        codes.append(c.post("/api/chat", json={"message": "hi"}).status_code)
    assert codes == [200] * chatbot.RATE_LIMIT + [429] * 3


# ----------------------------------------------------------- payments --
class Pages:
    """Stripe's open Checkout pages."""
    def __init__(self, monkeypatch, *sessions):
        self.sessions, self.expired = sessions, []
        api = type("Session", (), {"list": lambda **k: type("L", (), {"auto_paging_iter": lambda _: iter(self.sessions)})(),
                                   "expire": self.expired.append})
        fake = type("Stripe", (), {"checkout": type("C", (), {"Session": api})})
        monkeypatch.setattr(payments, "_stripe", lambda: fake)


def _open(sid, jobs, employer_id=1):
    return {"id": sid, "url": "https://pay.test/" + sid, "metadata": {"employer_id": str(employer_id), "job_ids": ",".join(map(str, jobs))}}


def test_deleting_a_job_closes_its_payment_page(monkeypatch, stripe_on, employer):
    mine, other = job(), job(title="Cook")
    pages = Pages(monkeypatch, _open("cs_mine", [mine]), _open("cs_other", [other]), _open("cs_bob", [mine], 2))
    assert employer.post(f"/api/employer/jobs/{mine}/delete", json={"confirm": "DELETE"}).status_code == 200
    assert pages.expired == ["cs_mine"] and not job_store.get_job(mine)


def test_a_job_can_be_deleted_while_stripe_is_down(monkeypatch, stripe_on, employer):
    mine = job()
    monkeypatch.setattr(payments, "_stripe", lambda: (_ for _ in ()).throw(ConnectionError()))
    assert employer.post(f"/api/employer/jobs/{mine}/delete", json={"confirm": "DELETE"}).status_code == 200


def test_uploading_a_draft_again_closes_the_page_of_the_old_one(monkeypatch, stripe_on, employer):
    old = job(title=GOOD["title"])
    pages = Pages(monkeypatch, _open("cs_old", [old]))
    assert employer.post("/api/employer/jobs/bulk-upload", json={"jobs": [GOOD]}).status_code == 201
    assert pages.expired == ["cs_old"] and not job_store.get_job(old)


@pytest.mark.parametrize("result, status, back", [("won", "paid", 0), ("lost", "refunded", 29)])
def test_disputed_payment(stripe_on, fake_db, admin, result, status, back):
    ad = job()
    webhook("checkout.session.completed", sale(ad))
    dispute = {"payment_intent": "pi_cs_1", "amount": 2900, "status": "needs_response"}
    assert webhook("charge.dispute.created", dispute).status_code == 200
    row = fake_db.rows["payments"][-1]
    assert row["status"] == "disputed" and "Disputed" in admin.page("/payments")
    webhook("checkout.session.completed", sale(ad))        # sent again by Stripe: nothing is applied twice
    assert row["status"] == "disputed" and len(fake_db.rows["job_orders"]) == 1
    webhook("charge.dispute.closed", {**dispute, "status": result})
    row = fake_db.rows["payments"][-1]
    assert (row["status"], row["refunded_amount"]) == (status, back)


def test_a_lost_dispute_is_taken_off_the_revenue(stripe_on, fake_db):
    webhook("checkout.session.completed", sale(job(status="Draft", live_from=None, live_until=None)))
    webhook("charge.dispute.closed", {"payment_intent": "pi_cs_1", "amount": 2900, "status": "lost"})
    assert [float(o["refunded_amount"]) for o in fake_db.rows["job_orders"] if o["payment_session"] == "cs_1"] == [29]


def test_a_lost_dispute_about_a_part_counts_once(stripe_on, fake_db):
    webhook("checkout.session.completed", sale(job()))
    dispute = {"payment_intent": "pi_cs_1", "amount": 1000, "status": "needs_response"}
    webhook("charge.dispute.created", dispute)
    for _ in range(2):                                     # Stripe may send the same message twice
        webhook("charge.dispute.closed", {**dispute, "status": "lost"})
    row = fake_db.rows["payments"][-1]
    assert (row["status"], row["refunded_amount"]) == ("part_refunded", 10)


# ------------------------------------------ an outage is not "nothing" --
def _down(*_a, **_k):
    raise httpx.ConnectError("offline")


def test_applicants_and_profile_say_when_the_database_is_down(monkeypatch, employer):
    who = seeker()
    seeker_store.add_application(who, job(status="Approved"))
    assert "Ada Test" in text(employer, "/applicants")
    monkeypatch.setattr(profile_store, "load", _down)
    assert employer.get("/applicants").status_code == 503
    assert client(seeker_id=who).get("/seeker/profile").status_code == 503


@pytest.mark.parametrize("page, broken", [("messages", "_messages"), ("notifications", "_mark_read")])
def test_messages_and_notices_say_when_the_database_is_down(monkeypatch, fake_db, page, broken):
    import inbox
    who = seeker()
    fake_db.rows["notifications"].append({"id": 1, "seeker_id": who, "kind": "status", "title": "New", "body": "", "link": "/", "read_at": None})
    monkeypatch.setattr(inbox, broken, _down)
    assert client(seeker_id=who).get(f"/seeker/{page}").status_code == 503


def test_admin_page_says_when_the_database_is_down(monkeypatch, admin):
    monkeypatch.setattr(auth_common, "demo_enabled", lambda: False)
    monkeypatch.setattr(job_store, "_orders_since", _down)
    admin.page("", 503)


# --------------------------------------------------------- deletion --
def test_deleted_accounts_leave_nothing_behind_but_payments(stripe_on, fake_db, monkeypatch):
    who, ad = seeker(), job()
    webhook("checkout.session.completed", sale(ad))
    seeker_store.add_application(who, ad)
    Pages(monkeypatch)
    assert job_store.delete_employer_account(1)[0]
    for table in ("jobs", "job_orders", "companies", "notifications"):
        assert not [r for r in fake_db.rows[table] if r.get("employer_id") == 1], table
    assert not [a for a in fake_db.rows["applications"] if a["job_id"] == ad]
    assert fake_db.rows["payments"][-1]["amount"] == 29 and fake_db.rows["payments"][-1]["employer_id"] is None
    assert seeker_store.delete_seeker_account(who)
    assert not [t for t, rows in fake_db.rows.items() if any(r.get("seeker_id") == who for r in rows)]


# --------------------------------- employers manage their live jobs --
def _live(**fields):
    now = job_store._now()
    return job(**{"status": "Approved", "live_from": now.isoformat(), "published_at": now.isoformat(),
                  "live_until": (now + job_store.timedelta(days=20)).isoformat(), **fields})


def _set(c, ad, is_open):
    return c.post(f"/api/employer/jobs/{ad}/status", json={"open": is_open}).status_code


def test_employer_closes_a_filled_job_and_opens_it_again(employer):
    ad, who = _live(), seeker()
    ada, until = client(seeker_id=who), job_store.get_job(ad)["live_until"]
    assert ada.post(f"/api/jobs/{ad}/apply", json={}).status_code in (200, 201)
    assert _set(employer, ad, False) == 200 and _set(employer, ad, False) == 409
    assert client().get(f"/jobs/{ad}").status_code == 410 and f'"id": {ad},' not in text(client(), "/jobs")
    assert "no longer accepts applications" in text(ada, f"/jobs/{ad}") and "(closed)" in text(ada, "/seeker/applications")
    bob = client(seeker_id=seeker("bob@example.test", "Bob"))
    assert bob.post(f"/api/jobs/{ad}/apply", json={}).status_code >= 400
    assert "Ada Test" in text(employer, "/applicants") and "Open again" in text(employer, "/dashboard/employer")
    assert _set(employer, ad, True) == 200 and client().get(f"/jobs/{ad}").status_code == 200
    assert job_store.get_job(ad)["live_until"] == until            # no paid time won or lost


def test_a_closed_job_without_paid_time_must_be_paid_again(stripe_on, employer):
    past = (job_store._now() - job_store.timedelta(days=1)).isoformat()
    ad = _live(status="Closed", live_until=past)
    assert _set(employer, ad, True) == 409 and job_store.can_pay(job_store.get_job(ad))
    assert "Post again" in text(employer, "/dashboard/employer")
    webhook("checkout.session.completed", sale(ad))
    assert job_store.is_live(job_store.get_job(ad))


@pytest.mark.parametrize("status", ["Suspended", "Review", "Rejected", "Pending", "Draft", "Paused"])
def test_only_jobflex_puts_a_stopped_job_online_again(employer, status):
    ad = _live(status=status)
    assert _set(employer, ad, True) == 409 and _set(employer, ad, False) == 409
    assert job_store.get_job(ad)["status"] == status


def _other_employer(fake_db):
    return fake_db.table("employers").insert({"email": "other@company.example"}).execute().data[0]["id"]


def test_strangers_and_broken_requests_change_nothing(employer, fake_db):
    ad = _live(employer_id=_other_employer(fake_db))
    assert _set(employer, ad, False) == 404 and _set(client(), ad, False) in (302, 401)
    assert employer.post(f"/api/employer/jobs/{ad}/status", json={"open": "no"}).status_code == 400
    assert employer.put(f"/api/employer/jobs/{ad}", json=GOOD).status_code == 404
    assert job_store.get_job(ad)["status"] == "Approved"


@pytest.mark.parametrize("status", ["Approved", "Closed"])
def test_a_posted_job_can_be_corrected_but_not_turned_into_another_one(employer, status):
    ad = _live(status=status, about_company="We bake.")
    before = job_store.get_job(ad)
    page = text(employer, f"/post-job?job={ad}")
    assert "Save changes" in page and "readonly" in page and "Payment</span>" not in page
    changed = {**GOOD, "title": "Pilot", "location": "Perth", "industry": "Finance", "description": "New text", "closing_date": ""}
    assert employer.put(f"/api/employer/jobs/{ad}", json=changed).get_json()["status"] == status
    after = job_store.get_job(ad)
    assert after["about_role"] == "New text" and after["salary_max"] == int(GOOD["salary_max"])
    for kept in ("title", "location", "industry", "company", "status", "live_until", "published_at", "views", "about_company"):
        assert after[kept] == before[kept], kept


def test_a_closing_date_never_gives_more_days_than_were_paid(employer):
    soon = job_store._now() + job_store.timedelta(days=3)
    ad = _live(live_until=soon.isoformat())
    late = (job_store._now() + job_store.timedelta(days=15)).date().isoformat()
    assert employer.put(f"/api/employer/jobs/{ad}", json={**GOOD, "closing_date": late}).status_code == 200
    assert job_store._parse_ts(job_store.get_job(ad)["ends_at"]) <= soon


def test_a_cart_has_a_limit(monkeypatch, employer):
    import data
    monkeypatch.setattr(data, "MAX_DRAFTS", 2)
    codes = [employer.post("/api/post-job", json={**GOOD, "title": f"Baker {i}"}).status_code for i in range(3)]
    assert codes == [201, 201, 409]
    r = employer.post("/api/employer/jobs/bulk-upload", json={"jobs": [{**GOOD, "title": "Cook"}]})
    assert r.status_code == 400 and "cart" in r.get_json()["error"]
    again = {"jobs": [{**GOOD, "title": "Baker 1"}]}                 # replaces a draft, so nothing is added
    assert employer.post("/api/employer/jobs/bulk-upload", json=again).status_code == 201


def test_applicants_as_an_excel_list(employer, fake_db):
    ad, who = _live(), seeker(name="=HYPERLINK(1)")
    seeker_store.add_application(who, ad, "+61 call me")
    seeker_store.add_application(seeker("bob@example.test", "Bob"), _live(employer_id=_other_employer(fake_db)))
    r = employer.get("/applicants/export.xlsx")
    cells = [c for row in load_workbook(io.BytesIO(r.data)).active.iter_rows() for c in row]
    texts = [c.value for c in cells]
    assert "=HYPERLINK(1)" in texts and "+61 call me" in texts and "Bob" not in texts and "f" not in {c.data_type for c in cells}
    assert "attachment" in r.headers["Content-Disposition"] and r.headers["Cache-Control"] == "no-store"
    assert client(seeker_id=who).get("/applicants/export.xlsx").status_code == 302


# ------------------------------------------------------ search, Google --
@pytest.mark.parametrize("words, found", [("baker", True), ("bak", True), ("bread", True), ("bread pty", True), ("sour dough", True),
                                          ("dough", False), ("baker bread", False), ("cook", False)])
def test_search_by_title_skill_or_company(words, found):
    import job_alerts
    assert job_alerts.keywords_match(words, {"title": "Baker", "company": "Bread Pty", "tags": ["Sour Dough"]}) is found


def test_live_jobs_are_described_for_google():
    import json
    import re
    ad = _live(about_role="Bake </script><b>bread</b>", location="Sydney, New South Wales, Australia", salary_min=70000, salary_max=80000)
    page = text(client(), f"/jobs/{ad}")
    found = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)[1])
    assert found["title"] == "Baker" and found["hiringOrganization"]["name"] == "Bread Pty" and found["employmentType"] == "FULL_TIME"
    assert found["baseSalary"]["value"]["minValue"] == 70000 and found["jobLocation"]["address"]["addressRegion"] == "New South Wales"
    assert "<b>" not in found["description"] and found["validThrough"]
    abroad = text(client(), f"/jobs/{_live(location='Paris, France')}")
    assert "baseSalary" not in abroad


# ----------------------------------------------------------- accounts --
def test_sign_out_on_all_devices():
    who = seeker()
    phone, laptop = client(seeker_id=who, auth_at=time.time() - 60), client(seeker_id=who, auth_at=time.time() - 60)
    assert phone.get("/dashboard/seeker").status_code == 200
    assert laptop.post("/seeker/account/signout", data={"csrf_token": "csrf-test"}).status_code == 302
    assert phone.get("/dashboard/seeker").status_code == 302


def test_download_my_data(employer):
    ad, who = _live(), seeker()
    seeker_store.add_application(who, ad, "My note")
    seeker_store.add_application(seeker("bob@example.test", "Bob"), ad, "Bob's note")
    r = client(seeker_id=who).get("/seeker/account/data")
    mine = r.get_json()
    assert mine["account"]["full_name"] == "Ada Test" and mine["applications"][0]["cover_note"] == "My note"
    assert "Bob" not in r.get_data(as_text=True) and "attachment" in r.headers["Content-Disposition"]
    r = employer.get("/employer/account/data")
    assert ad in [j["id"] for j in r.get_json()["jobs"]] and "Ada" not in r.get_data(as_text=True)
    assert "password_hash" not in r.get_data(as_text=True) and client().get("/seeker/account/data").status_code == 302


def test_a_script_can_not_copy_all_candidates(employer):
    codes = [employer.get("/api/employer/candidates").status_code for _ in range(62)]
    assert codes[59] == 200 and codes[60:] == [429, 429]


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_alerts_are_checked_without_visitors(monkeypatch):
    import threading
    import job_alerts
    checked = threading.Event()

    def once():
        checked.set()
        raise SystemExit            # ends the endless timer, so it does not disturb the next tests
    monkeypatch.setattr(job_alerts, "check_soon", once)
    job_alerts.keep_checking(app_module.app, pause=0.01)
    assert checked.wait(5)
    for timer in threading.enumerate():
        if timer.name == "job-alerts":
            timer.join(5)


def test_revenue_months_are_sydney_months(fake_db):
    fake_db.rows["job_orders"] = [{"id": 1, "amount": 29, "package": "standard", "created_at": job_store.au_time.month_start(), "refunded_amount": 0}]     # still last month in UTC
    assert job_store.revenue_by_month()[-1][1] == 29 and job_store.platform_stats()["revenue_month"] == 29


def test_nothing_is_called_saved_when_the_database_is_down(monkeypatch):
    """The two places that kept data in the memory of one server and said "saved"."""
    import settings_store
    assert settings_store.set("test-key", "old")[0]

    def down():
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(settings_store, "get_db", down)
    monkeypatch.setattr(seeker_store, "get_db", down)
    settings_store._cache["test-key"] = ("old", 0)                  # known, but older than 30 seconds
    for save in (lambda: settings_store.set("test-key", "new"), lambda: seeker_store.save_interview_plan(1, {"days": []}),
                 lambda: seeker_store.get_interview_plan(1)):
        with pytest.raises(httpx.ConnectError):
            save()
    assert settings_store.get("test-key") == "old"                  # not the default, and not the value that was refused


def test_the_admin_is_told_when_a_setting_is_not_saved(admin, fake_db):
    fake_db.missing_tables = {"app_settings"}
    r = admin.client.post("/api/admin/settings/location-scope", json={"scope": "WORLD"}, headers={"X-CSRF-Token": "csrf-test"})
    assert r.status_code == 400 and r.get_json()["ok"] is False and "Not saved" in r.get_json()["error"]


def test_every_way_to_start_the_server_uses_the_same_threads():
    root = pathlib.Path(__file__).parent.parent
    wanted = re.search(r"^threads = (\d+)$", (root / "gunicorn.conf.py").read_text("utf8"), re.M)[1]
    names = [p for p in root.iterdir() if p.name.lower() == "procfile"] + [root / "render.yaml"]
    assert len(names) == 2
    for file in names:
        assert f"--threads {wanted} " in file.read_text("utf8"), file.name


# --------------------------------------------- dates, candidate search --
MORNING = "2026-12-29T22:30:00+00:00"                      # 9:30 on 30 December in Sydney


def test_dates_are_sydney_dates(fake_db, employer):
    ad, who = _live(), seeker()
    seeker_store.add_application(who, ad, "")
    fake_db.rows["applications"][-1]["applied_at"] = MORNING
    order = fake_db.table("job_orders").insert({"employer_id": 1, "job_id": ad, "package": "standard", "amount": 29,
                                                "created_at": MORNING}).execute().data[0]
    assert "Date: 2026-12-30" in text(employer, f"/employer/billing/{order['id']}")
    people = employer.get("/api/employer/applicants").get_json()["applicants"]
    assert [p["applied_date"] for p in people if p["email"] == "ada@example.test"] == ["2026-12-30"]
    assert seeker_store.format_date(MORNING) == "30 Dec 2026"


def test_candidate_search_says_when_the_database_fails(employer, monkeypatch):
    def down(*_a, **_k):
        raise ConnectionError("down")
    monkeypatch.setattr(profile_store, "visible", down)
    text(employer, "/api/employer/candidates", 503)
