"""Module 12: company reviews and reports."""
import threading

import pytest

import app as app_module
import db
import job_store
import reviews
from tests.control_helpers import admin  # noqa: F401
from tests.fake_supabase import _Query
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401

KEY = "acme-test"
GOOD = {"rating": 4, "title": "Fair process", "body": "They answered quickly and were friendly in the interview."}


def write(c, key=KEY, **over):
    return c.post(f"/api/companies/{key}/review", json={**GOOD, **over}, headers=H)


def publish(admin, n, status="Published"):  # noqa: F811
    return admin.client.post(f"/api/admin/reviews/{n}/status", json={"status": status}, headers={"X-CSRF-Token": "csrf-test"})


def page(c=None, key=KEY):
    return (c or client()).get(f"/companies/{key}").get_data(as_text=True)


@pytest.fixture
def one(w):  # noqa: F811
    """Ann's waiting review of Acme Test: its number."""
    assert write(client("seeker", w.ann)).status_code == 200
    return w.db.rows["company_reviews"][-1]["id"]


def news(w, **match):  # noqa: F811
    return [(n["title"], n["body"]) for n in w.db.rows["notifications"] if all(n.get(k) == x for k, x in match.items())]


@case("M12-F01", "Submission", "An applicant writes a review", "Send a review; look at the public page", "4 stars", "Saved as waiting, not public yet", "P1", "High")
def test_f01(w, got):
    r = write(client("seeker", w.ann))
    row = w.db.rows["company_reviews"][-1]
    got(f"HTTP {r.status_code}; status {row['status']}; public: {'Fair process' in page()}")
    assert r.status_code == 200 and row["status"] == "Waiting" and "Fair process" not in page()


@case("M12-F02", "Moderation", "Admin publishes and hides", "Publish; look; hide; look", "One review", "Shown without the name, then gone", "P1", "High")
def test_f02(w, got, one, admin):  # noqa: F811
    a = publish(admin, one).status_code
    html = page()
    b = publish(admin, one, "Hidden").status_code
    got(f"HTTP {a}/{b}; shown {'Fair process' in html}; name shown {'Ann Example' in html}; after hiding {'Fair process' in page()}")
    assert a == b == 200 and "Fair process" in html and "Ann" not in html and "Fair process" not in page()


@case("M12-F03", "Ratings", "Average and number", "Publish 4 and 1 stars, keep a third waiting", "4, 1 (5 waiting)", "2.5 of 5 from 2 reviews, also in the company list", "P1", "Medium")
def test_f03(w, got, one, admin):  # noqa: F811
    for p, stars in ((w.bob, 1), (w.seeker("c@p.example", "Cy"), 5)):
        w.apply(p, w.job_a)
        write(client("seeker", p), rating=stars)
    publish(admin, one); publish(admin, one + 1)
    html, lst = page(), client().get("/companies").get_data(as_text=True)
    got(f"'2.5 of 5': {'2.5 of 5' in html}; 'from 2 reviews': {'from 2 reviews' in html}; in the list: {'2.5' in lst}")
    assert "2.5 of 5" in html and "from 2 reviews" in html and "2.5" in lst


@case("M12-F04", "Submission", "Changing a published review", "Publish; writer changes it", "New title", "Waits for the admin again; still one review", "P1", "Medium")
def test_f04(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    write(client("seeker", w.ann), title="Changed title")
    row = w.db.rows["company_reviews"]
    got(f"Rows {len(row)}, status {row[-1]['status']}, public {'Changed title' in page()}")
    assert len(row) == 1 and row[-1]["status"] == "Waiting" and "Changed title" not in page()


@case("M12-F05", "Publication notice", "The writer is told", "Admin publishes, then hides", "One review", "Two notices: online, not shown", "P1", "Medium")
def test_f05(w, got, one, admin):  # noqa: F811
    publish(admin, one); publish(admin, one); publish(admin, one, "Hidden")
    n = [t for t, _b in news(w, seeker_id=w.ann)]
    got(f"Notices: {n}")
    assert len(n) == 2 and "online" in n[0]


@case("M12-F06", "Publication notice", "The employer is told about a new public review", "Admin publishes", "One review", "One notice without the writer's name", "P2", "Low")
def test_f06(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    n = news(w, employer_id=w.a)
    got(f"Notices: {n}")
    assert len(n) == 1 and "Ann" not in str(n)


@case("M12-F07", "Employer reply", "The company answers a review", "Employer replies; admin publishes the reply; look at the page", "Thank you for your time.", "Shown under the review after the admin's check", "P1", "Medium")
def test_f07(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    r = client("employer", w.a).post(f"/api/reviews/{one}/reply", json={"reply": "Thank you for your time."}, headers=H)
    before = "Thank you for your time." in page()
    a = admin.client.post(f"/api/admin/reviews/{one}/reply", json={"status": "Published"}, headers={"X-CSRF-Token": "csrf-test"})
    after = "Thank you for your time." in page()
    got(f"Reply HTTP {r.status_code}; public before check {before}; admin HTTP {a.status_code}; public after {after}; on admin page {'Thank you for your time.' in admin.page('/reviews?show=Published')}")
    assert r.status_code == a.status_code == 200 and not before and after


@case("M12-F08", "Reporting", "Report a public review", "Seeker reports twice", "It names a person", "One open report for the admin", "P1", "Medium")
def test_f08(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    c = client("seeker", w.bob)
    out = [c.post(f"/api/reviews/{one}/report", json={"reason": "It names a person"}, headers=H).status_code for _ in range(2)]
    n = [r for r in w.db.rows["admin_reports"] if r["type"] == "Company review"]
    got(f"HTTP {out}; reports {len(n)}: {n[0]['target']}")
    assert out == [200, 200] and len(n) == 1


@case("M12-F09", "Submission", "Delete my own review", "Publish; writer deletes", "One review", "Gone everywhere", "P2")
def test_f09(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    r = client("seeker", w.ann).post(f"/api/companies/{KEY}/review/delete", json={}, headers=H)
    got(f"HTTP {r.status_code}; rows {len(w.db.rows['company_reviews'])}")
    assert r.status_code == 200 and not w.db.rows["company_reviews"]


@case("M12-F10", "Company identity", "Two companies must not share one review page", "Employer B tries to register as 'Acmé Tést' while 'Acme Test' exists", "Acmé Tést", "Refused", "P1", "High")
def test_f10(w, got):
    with app_module.app.app_context():
        out = {n: db.company_name_taken(n, w.b) for n in ("Acmé Tést", "ACME-test", "acme test", "Other Name", "株式会社")}
    got(f"Taken: {out}")
    assert out == {"Acmé Tést": True, "ACME-test": True, "acme test": True, "Other Name": False, "株式会社": False}


@case("M12-F11", "Company identity", "Renaming a company", "Publish a review; employer changes the name to 'Acme Group'", "Acme Test -> Acme Group", "Live ads and reviews move to the new name", "P1", "Medium")
def test_f11(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    c = client("employer", w.a)
    r = c.post("/employer/setup", data=dict(csrf_token="tok", company_name="Acme Group", country="AU", registered_name="Acme Pty", is_registered="yes", abn="", contact_first="A", contact_last="B", phone_country="AU", phone="0412345678"))
    job_store.refresh()
    html = page(key="acme-group")
    got(f"HTTP {r.status_code}; ad company {job_store.get_job(w.job_a)['company']}; review on the new page {'Fair process' in html}")
    assert r.status_code == 302 and job_store.get_job(w.job_a)["company"] == "Acme Group" and "Fair process" in html


@case("M12-N01", "Input", "Wrong ratings", "Send each rating", "0, 6, -1, 4.9, true, 'x', null, [5], 10^400", "400, nothing saved", "P1", "Medium")
def test_n01(w, got):
    c = client("seeker", w.ann)
    out = {str(x)[:5]: write(c, rating=x).status_code for x in (0, 6, -1, 4.9, True, "x", None, [5], float("inf"))}
    got(f"{out}; saved {len(w.db.rows['company_reviews'])}")
    assert set(out.values()) == {400} and not w.db.rows["company_reviews"]


@case("M12-N02", "Input", "Length limits", "Title 2/3/100/101, text 29/30/2000/2001 characters", "8 reviews", "Only 3-100 and 30-2000 are accepted", "P2")
def test_n02(w, got):
    c = client("seeker", w.ann)
    t = [write(c, title="x" * n).status_code for n in (2, 3, 100, 101)]
    b = [write(c, body="y" * n).status_code for n in (29, 30, 2000, 2001)]
    got(f"Titles {t}; texts {b}")
    assert t == b == [400, 200, 200, 400]


@case("M12-N03", "Input", "Code in a review and a reply", "Publish both; read the page", "<script>", "Shown as text", "P1", "High")
def test_n03(w, got, one, admin):  # noqa: F811
    bad = "<script>alert(1)</script> and more words here"
    write(client("seeker", w.ann), title=bad[:40], body=bad)
    publish(admin, one)
    client("employer", w.a).post(f"/api/reviews/{one}/reply", json={"reply": bad}, headers=H)
    admin.client.post(f"/api/admin/reviews/{one}/reply", json={"status": "Published"}, headers={"X-CSRF-Token": "csrf-test"})
    html = page() + admin.page("/reviews?show=Published")
    got(f"Raw code in the pages: {'<script>alert(1)' in html}; escaped: {html.count('&lt;script&gt;')}")
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html


@case("M12-N04", "Input", "Replies that must be refused", "Empty, 1,001 characters, number; hidden review; unknown number", "5 replies", "4xx", "P2", "Medium")
def test_n04(w, got, one, admin):  # noqa: F811
    c = client("employer", w.a)
    rep = lambda n, t: c.post(f"/api/reviews/{n}/reply", json={"reply": t}, headers=H).status_code  # noqa: E731
    waiting = rep(one, "Thank you very much.")
    publish(admin, one)
    out = [waiting, rep(one, ""), rep(one, "x" * 1001), rep(one, 5), rep(999999, "Thank you very much."), rep("9" * 23, "Thank you very much.")]
    got(f"HTTP {out}")
    assert out == [404, 400, 400, 400, 404, 404]


@case("M12-N05", "Duplicate", "Two reviews at the same moment", "Two threads send a review", "Same person and company", "One review, no 500", "P2")
def test_n05(w, got):
    out = []
    ts = [threading.Thread(target=lambda: out.append(write(client("seeker", w.ann)).status_code)) for _ in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    got(f"HTTP {out}; rows {len(w.db.rows['company_reviews'])}")
    assert out == [200, 200] and len(w.db.rows["company_reviews"]) == 1


@case("M12-N06", "Failure", "Reviews can't be read", "Table fails; open the company page", "Simulated error", "Page works and does not say 'No reviews yet'", "P2", "Medium")
def test_n06(w, got, one, admin, monkeypatch):  # noqa: F811
    publish(admin, one)
    real = _Query.execute
    def bad(self):
        if self.name == "company_reviews": raise ConnectionError("down")
        return real(self)
    monkeypatch.setattr(_Query, "execute", bad)
    r = client().get(f"/companies/{KEY}")
    seek = client("seeker", w.ann).get(f"/companies/{KEY}").status_code
    got(f"HTTP {r.status_code}, as applicant {seek}; says 'No reviews yet': {'No reviews yet' in r.get_data(as_text=True)}")
    assert r.status_code == seek == 200 and "No reviews yet" not in r.get_data(as_text=True)


@case("M12-N07", "Failure", "Before migration_018", "Reply columns missing; write, publish, read, reply", "company_reviews without reply columns", "Reviews work; reply says not available", "P1", "High")
def test_n07(w, got, one, admin):  # noqa: F811
    w.db.missing_columns = {("company_reviews", c) for c in ("reply", "reply_status", "reply_at")}
    a, html = publish(admin, one).status_code, page()
    r = client("employer", w.a).post(f"/api/reviews/{one}/reply", json={"reply": "Thank you very much."}, headers=H).status_code
    got(f"Publish HTTP {a}; shown {'Fair process' in html}; reply HTTP {r}")
    assert a == 200 and "Fair process" in html and r == 503


@case("M12-P01", "Performance", "5,000 published reviews", "Open the company list and one company page", "5,000 rows", "Under 2 s each", "P2")
def test_p01(w, got):
    import time
    base = dict(seeker_id=1, company=KEY, rating=3, title="T", body="B" * 40, status="Published", created_at="2026-12-01T00:00:00+00:00", updated_at="2026-12-01T00:00:00+00:00", reply=None, reply_status=None, reply_at=None)
    w.db.rows["company_reviews"] += [{**base, "id": 100 + n, "company_key": KEY if n < 300 else f"c{n % 50}"} for n in range(5000)]
    t = time.time(); a = client().get("/companies").status_code; one_ = time.time() - t
    t = time.time(); b = page(); two = time.time() - t
    got(f"List HTTP {a} {one_:.2f} s; company page {two:.2f} s; count shown correctly: {'from 300 reviews' in b}")
    assert a == 200 and one_ < 2 and two < 2 and "from 300 reviews" in b


@case("M12-S01", "Access", "Who may write, reply and publish", "Not an applicant, employer, visitor; other employer replies; seeker replies; seeker publishes", "6 requests", "All refused", "P1", "Critical")
def test_s01(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    rep = lambda c: c.post(f"/api/reviews/{one}/reply", json={"reply": "Thank you very much."}, headers=H).status_code  # noqa: E731
    out = [write(client("seeker", w.bob)).status_code, write(client("employer", w.a)).status_code, write(client()).status_code,
           rep(client("employer", w.b)), rep(client("seeker", w.ann)), rep(client())]
    got(f"HTTP {out}")
    assert out[0] == 403 and out[1] in (401, 403) and out[2] == 401 and out[3] in (403, 404) and out[4] in (401, 403) and out[5] == 401


@case("M12-S02", "Access", "Reviews without a form token", "Write, delete, report, reply without token", "4 requests", "403", "P1", "High")
def test_s02(w, got, one, admin):  # noqa: F811
    publish(admin, one)
    s, e = client("seeker", w.ann), client("employer", w.a)
    out = [s.post(f"/api/companies/{KEY}/review", json=GOOD).status_code, s.post(f"/api/companies/{KEY}/review/delete", json={}).status_code,
           s.post(f"/api/reviews/{one}/report", json={"reason": "something"}).status_code, e.post(f"/api/reviews/{one}/reply", json={"reply": "Thank you very much."}).status_code]
    got(f"HTTP {out}")
    assert out == [403] * 4
