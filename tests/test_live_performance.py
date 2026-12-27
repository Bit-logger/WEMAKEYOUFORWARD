"""Fixes from the live test of 27 Dec 2026: compression, small logos, one address, long lists in parts, keep-alive."""
import gzip
import re
from pathlib import Path

import pytest

import app as app_module
import job_store
from tests.control_helpers import admin, job, seeker  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
GZ = {"Accept-Encoding": "gzip, br"}


@pytest.fixture
def web():
    return app_module.app.test_client()


def signed_in(**who):
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        s.update(who)
    return c


# ---------------------------------------------------------- compression --
def test_pages_and_files_are_compressed_and_unchanged(web):
    for path in ("/jobs", "/static/css/tailwind.css", "/static/js/vendor/lucide-0.468.0.min.js"):
        plain, small = web.get(path), web.get(path, headers=GZ)
        assert small.headers["Content-Encoding"] == "gzip" and "Accept-Encoding" in small.headers["Vary"]
        assert int(small.headers["Content-Length"]) == len(small.data) < len(plain.data) / 2
        clean = lambda b: re.sub(rb'nonce="[^"]+"|content="[\w.-]{20,}"', b"", b)  # noqa: E731
        assert clean(gzip.decompress(small.data)) == clean(plain.data)
        assert "Content-Encoding" not in plain.headers


def test_unchanged_files_are_not_sent_again(web):
    first = web.get("/static/css/custom.css", headers=GZ)
    again = web.get("/static/css/custom.css", headers={**GZ, "If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304 and not again.data


def test_what_is_not_compressed(web):
    assert "Content-Encoding" not in web.get("/static/images/favicon.png", headers=GZ).headers     # already small
    assert "Content-Encoding" not in web.get("/healthz", headers=GZ).headers
    assert "Content-Encoding" not in web.head("/jobs", headers=GZ).headers
    assert "Content-Encoding" not in web.get("/jobs", headers={"Accept-Encoding": "gzip;q=0"}).headers


def test_admin_pages_are_not_compressed(admin):  # noqa: F811
    r = admin.client.get("/" + app_module.ADMIN_PATH, headers=GZ)
    assert r.status_code == 200 and "Content-Encoding" not in r.headers


def test_the_size_of_a_page_with_a_token_varies():
    c = app_module.app.test_client()
    assert len({len(c.get("/contact", headers=GZ).data) for _ in range(12)}) > 3


# --------------------------------------------------------------- logos --
def test_logos_are_small(web):
    for page in ("/", "/seeker/login"):
        logos = set(re.findall(r'<img src="/static/(images/jobflex-logo[^"]+)', web.get(page).get_data(as_text=True)))
        assert logos and sum((ROOT / "static" / p).stat().st_size for p in logos) < 160_000


# ----------------------------------------------------------- www address --
def test_www_goes_to_the_main_address(web, monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://jobflex.com.au")
    monkeypatch.setenv("ALLOWED_HOSTS", "")
    r = web.get("/jobs?q=chef&x=1", headers={"Host": "www.jobflex.com.au"})
    assert (r.status_code, r.headers["Location"]) == (301, "https://jobflex.com.au/jobs?q=chef&x=1")
    r = web.get("//evil.example/", headers={"Host": "www.jobflex.com.au"})
    assert r.headers.get("Location", "https://jobflex.com.au/").startswith("https://jobflex.com.au/")
    assert web.get("/jobs", headers={"Host": "jobflex.com.au"}).status_code == 200
    assert web.get("/healthz", headers={"Host": "www.jobflex.com.au"}).status_code == 200
    assert web.get("/jobs", headers={"Host": "www.other.example"}).status_code == 200


# ------------------------------------------------------------ long lists --
def test_matches_are_shown_in_pages(monkeypatch):
    import seeker_portal
    real, person = seeker_portal.portal_context, signed_in(seeker_id=seeker())
    row = {"id": 1, "title": "Baker", "company": "Bread", "company_initials": "B", "company_color": "#123456",
           "location": "Sydney", "type": "Full-time", "mode": "Remote"}
    monkeypatch.setattr(seeker_portal, "portal_context", lambda: {
        **real(), "matches": [{"job": {**row, "id": n}, "score": 90, "matched": []} for n in range(45)]})
    count = lambda q: person.get("/seeker/matches" + q).get_data(as_text=True).count("data-apply=\"")  # noqa: E731
    assert [count(q) for q in ("", "?page=2", "?page=3", "?page=99", "?page=x", "?page=²")] == [20, 20, 5, 5, 20, 20]


def test_applicants_show_the_newest_and_the_real_totals(monkeypatch):
    monkeypatch.setattr(app_module, "APPLICANTS_SHOWN", 2)
    number = job(status="Approved")
    for n in range(5):
        app_module.store.add_application(seeker(f"p{n}@example.test", f"Person {n}"), number)
    boss = signed_in(employer_id=1)
    cards = lambda q: re.findall(r'data-candidate-card="(\d+)"', boss.get("/applicants" + q).get_data(as_text=True))  # noqa: E731
    page = boss.get(f"/applicants?job={number}").get_data(as_text=True)
    assert len(cards(f"?job={number}")) == 2 and '<span class="chip chip-on-navy">5</span>' in page
    assert f"show=4&amp;job={number}" in page
    assert len(cards(f"?job={number}&show=4")) == 4
    assert len(cards(f"?job={number}&show=6")) == 5
    assert "Show more" not in boss.get(f"/applicants?job={number}&show=6").get_data(as_text=True)


def test_admin_dashboard_lists_waiting_jobs_first(admin, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_module, "ADMIN_JOBS_SHOWN", 3)
    waiting = job(status="Pending")
    for _ in range(4):
        job(status="Approved")
    job_store.refresh()
    page = admin.page("")
    rows = re.findall(r'data-job-row="(\d+)"', page)
    assert len(rows) == 3 and rows[0] == str(waiting) and "Showing 3 of" in page


def test_plans_are_shown_in_pages(admin):  # noqa: F811
    before = admin.page("/plans")
    for n in range(26):
        job(status="Approved", title=f"Planned {n}")
    assert "Page 1 of" not in before and "Page 1 of 2" in admin.page("/plans")
    assert "Page 2 of 2" in admin.page("/plans?page=2")


# ---------------------------------------------------------------- server --
def test_server_keeps_connections_longer_than_azure():
    settings = {}
    exec((ROOT / "gunicorn.conf.py").read_text(encoding="utf-8"), settings)
    assert settings["keepalive"] > 240
    for name in ("procfile", "render.yaml"):
        assert f"--keep-alive {settings['keepalive']} " in (ROOT / name).read_text(encoding="utf-8")
