"""The admin's list of outside services, renewal dates and links."""
from datetime import date

import pytest

import app as app_module
import services
from tests import fake_supabase  # noqa: F401
from tests.control_helpers import admin  # noqa: F401

GOOD = {"name": "Backup tool", "link": "https://example.com/billing?x=1", "started": "2026-12-01", "due": "2027-02-01",
        "ends": True, "steps": "Sign in\n\nPay the bill", "plan": "A$5 a month"}


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(services, "_today", lambda: date(2026, 12, 27))


def one(service_id):
    return next((s for s in services.services(fresh=True) if s["id"] == service_id), None)


def test_the_built_in_list_shows_the_first_end_date_first(admin):
    html = admin.page("/services")
    assert [s["id"] for s in services.services()][:4] == ["email", "azure", "supabase", "domain"]
    assert "20 Jan 2027" in html and "24 days left" in html and "17 Dec 2027 ·" in html and "355 days left" in html
    assert "https://supabase.com/dashboard/org/_/billing?panel=subscriptionPlan" in html and "Payment page" in html
    assert html.count('rel="noopener noreferrer"') >= len(services.DEFAULTS)     # the secret address never leaves as referrer


def test_no_built_in_date_is_missing_but_an_empty_one_is_said(admin):
    assert "Date missing" not in admin.page("/services")
    assert "These dates are not checked yet" not in admin.page("/services")
    sid = admin.post("/services", {**GOOD, "due": ""})["id"]
    assert one(sid)["checked"] is False
    assert one(sid)["state"] == services.MISSING and "Date missing" in admin.page("")


def test_the_built_in_list_passes_its_own_checks():
    for s in services.DEFAULTS:
        saved = services.validate({**s, "steps": "\n".join(s["steps"])})
        assert {**saved, "id": s["id"]} == s


def test_add_edit_and_remove(admin):
    sid = admin.post("/services", GOOD)["id"]
    assert one(sid)["steps"] == ["Sign in", "Pay the bill"] and one(sid)["state"] == services.OK
    admin.post(f"/services/{sid}", {**GOOD, "due": "2026-12-20", "checked": True})
    assert one(sid)["state"] == services.LATE and "7 days ago" in admin.page("/services") and one("azure")
    admin.post(f"/services/{sid}", {**GOOD, "ends": False})
    assert one(sid)["state"] == services.FREE and one(sid)["due"] == ""
    admin.post(f"/services/{sid}/delete")
    assert one(sid) is None
    admin.post(f"/services/{sid}", GOOD, 404)


@pytest.mark.parametrize("change,field", [
    ({"name": ""}, "name"), ({"name": "x" * 81}, "name"), ({"link": ""}, "link"), ({"link": "http://example.com"}, "link"),
    ({"link": "javascript:alert(1)"}, "link"), ({"link": 'https://example.com/"onclick=x'}, "link"),
    ({"help_link": "example.com"}, "help_link"), ({"due": "soon"}, "due"), ({"due": "2026-11-30"}, "due"),
    ({"started": "0001-01-01"}, "started"), ({"steps": "a\n" * 16}, "steps"), ({"steps": "a" * 301}, "steps")])
def test_wrong_input_is_refused(admin, change, field):
    assert admin.post("/services", {**GOOD, **change}, 400)["field"] == field


def test_text_is_escaped(admin):
    admin.post("/services", {**GOOD, "name": "<b>Tool</b>", "steps": "<img src=x>"})
    html = admin.page("/services")
    assert "<b>Tool" not in html and "<img src=x>" not in html and "&lt;b&gt;Tool" in html


def test_the_dashboard_warns_only_who_may_see_it(admin):
    html = admin.page("")
    assert "Renew or upgrade soon" in html and "Microsoft Azure" in html and "Date missing" not in html
    assert services.DEFAULTS[0]["link"] in html
    admin.permissions = ["dashboard.view"]
    assert "Renew or upgrade soon" not in admin.page("")


def test_a_database_problem_is_said_and_nothing_is_overwritten(admin, monkeypatch):
    def broken():
        raise RuntimeError("down")
    monkeypatch.setattr(services, "get_db", broken)
    admin.page("/services", 503)
    admin.post("/services", GOOD, 503)
    assert services.due()                                    # the dashboard still opens


def test_visitors_never_see_the_list():
    assert app_module.app.test_client().get("/services").status_code == 404
