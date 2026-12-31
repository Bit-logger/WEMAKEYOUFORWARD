"""The admin's desk: what waits, checking job ads, employers and job seekers, numbers and files to download."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone

import pytest

import admin_auth
import admin_desk
import admin_insights
import app as app_module
import job_store
import seeker_store
from tests.control_helpers import BASE, admin, job, seeker  # noqa: F401
from tests.fake_supabase import APIError

TEXT = "You will bake bread and cakes for our shop in the city together with two colleagues. " * 3
ago = lambda **t: (datetime.now(timezone.utc) - timedelta(**t)).isoformat()  # noqa: E731


def ad(**fields):
    """An ad as it is after a payment: online by itself."""
    return job(**{"status": "Approved", "about_role": TEXT, "published_at": ago(days=1), "live_from": ago(days=1),
                  "live_until": ago(days=-20), "salary_min": 60000, "salary_max": 70000, **fields})


def ids(which):
    job_store.refresh()
    return [j["id"] for j in admin_desk.queue(which)]


def form(admin, path, **values):  # noqa: F811
    return admin.client.post(BASE + path, data={"csrf_token": "csrf-test", **values})


# ------------------------------------------------------------ check jobs --
def test_a_new_ad_is_listed_until_it_was_checked_and_again_after_a_change(admin):  # noqa: F811
    number = ad(title="Night Baker")
    assert number in ids("new") and "Night Baker" in admin.page("/check-jobs?show=new")
    assert admin.post("/jobs/bulk", {"ids": [number], "action": "check"})["done"] == [number]
    assert number not in ids("new") and job_store.get_job(number)["status"] == "Approved"
    job_store.update_job(number, about_role="Send money first. " * 20)
    assert number in ids("new")


def test_old_and_sample_ads_are_not_new(admin):  # noqa: F811
    old, sample = ad(published_at=ago(days=30)), ad(is_demo=True)
    assert not {old, sample} & set(ids("new"))


def test_waiting_ads_come_first_and_are_decided_together(admin, fake_db):  # noqa: F811
    first, second = job(status="Pending", updated_at=ago(days=3)), job(status="Review", updated_at=ago(days=1))
    assert ids("waiting") == [first, second]
    assert "These ads stay offline until you decide" in admin.page("/check-jobs")
    out = admin.post("/jobs/bulk", {"ids": [first, second, 999999], "action": "approve"})
    assert out["done"] == [first, second] and [f["id"] for f in out["failed"]] == [999999]
    assert job_store.get_job(first)["status"] == job_store.get_job(second)["status"] == "Approved"
    assert not ids("waiting") and first not in ids("new")             # approving counts as read
    event, details = admin.log[-1]
    assert event == "api:adminmanage.api_jobs_bulk" and details["job_ids"] == [first, second]


def test_the_employer_hears_the_reason_once(admin, fake_db):  # noqa: F811
    number = ad()
    for _ in range(2):
        admin.post("/jobs/bulk", {"ids": [number], "action": "reject", "reason": "The salary is missing."})
    news = [n for n in fake_db.rows["notifications"] if "The salary is missing." in n["body"]]
    assert len(news) == 1 and number in ids("stopped")


def test_an_unpaid_ad_can_not_be_put_online(admin):  # noqa: F811
    number = job(status="Draft")
    out = admin.post("/jobs/bulk", {"ids": [number], "action": "approve"})
    assert not out["done"] and "pay" in out["failed"][0]["error"] and job_store.get_job(number)["status"] == "Draft"


@pytest.mark.parametrize("body", [{}, {"ids": []}, {"ids": "1"}, {"ids": [True]}, {"ids": ["1"]}, {"ids": [2 ** 70]}, {"ids": [-1]},
                                  {"ids": list(range(1, 60)), "action": "approve"}, {"ids": [1], "action": "delete"}, {"ids": [1], "action": 5}])
def test_wrong_decisions_are_refused(admin, body):  # noqa: F811
    admin.post("/jobs/bulk", body, 400)


@pytest.mark.parametrize("change,words", [
    ({"about_role": TEXT + "Pay the registration fee first."}, "fee"), ({"about_role": TEXT + "Young female only."}, "exclude"),
    ({"about_role": TEXT + "Call 0412 345 678."}, "contact details"), ({"about_role": TEXT + "Write to a@b.example"}, "contact details"),
    ({"about_role": "Bake."}, "very short"), ({"salary_min": 10, "salary_max": 90}, "double"), ({"salary_min": 0, "salary_max": 0}, "no salary")])
def test_hints(change, words):
    with app_module.app.app_context():
        number = ad(**change)
        found = [text for _serious, text in admin_desk.hints(job_store.get_job(number), job_store.all_jobs())]
    assert any(words in text for text in found), found


def test_a_normal_ad_has_no_serious_hint_and_a_copy_has_one():
    with app_module.app.app_context():
        first = ad(title="Unique Baker", about_role=TEXT + "5 days a week, 38 hours, start at 0400. Salary 60000 to 70000.")
        assert not [t for serious, t in admin_desk.hints(job_store.get_job(first), job_store.all_jobs()) if serious]
        copy = ad(title="Unique Baker")
        assert any(f"number {first}" in t for _s, t in admin_desk.hints(job_store.get_job(copy), job_store.all_jobs()))


# --------------------------------------------------------------- waiting --
def test_the_overview_says_what_waits_and_only_to_who_can_answer(admin, fake_db):  # noqa: F811
    job(status="Pending")
    fake_db.table("payments").insert({"kind": "job_package", "employer_id": 1, "amount": 29, "stripe_session_id": "cs_w",
                                      "refund_requested_at": ago(hours=5), "refund_reason": "x"}).execute()
    html = admin.page("")
    assert "waiting for you" in html and "refund request" in html and "offline until you decide" in html
    assert json.loads(admin.page("/waiting.json"))["payments"] == 1
    admin.permissions = ["dashboard.view", "jobs.moderate"]
    html = admin.page("")
    assert "refund request" not in html and "offline until you decide" in html and "Revenue" not in html
    admin.permissions = ["dashboard.view"]
    assert set(json.loads(admin.page("/waiting.json")).values()) == {0} and "waiting for you" not in admin.page("")


def test_one_broken_list_does_not_take_the_overview_away(admin, monkeypatch):  # noqa: F811
    def broken():
        raise ConnectionError("down")
    monkeypatch.setattr(admin_desk, "open_reports", broken)
    monkeypatch.setitem(admin_desk.KINDS, "reports", (*admin_desk.KINDS["reports"][:-1], broken))
    assert "did not load" in admin.page("")


def test_reports_are_read_and_resolved(admin, fake_db):  # noqa: F811
    number = ad(title="Odd Job")
    fake_db.table("admin_reports").insert({"type": "Job listing", "target": "Odd Job", "reason": "<b>Asks for money</b>", "job_id": number}).execute()
    row = fake_db.rows["admin_reports"][-1]["id"]
    html = admin.page("/reports")
    assert "&lt;b&gt;Asks for money" in html and f'data-resolve-report="{row}"' in html
    admin.post(f"/reports/{row}/resolve")
    assert f'data-report-row="{row}"' not in admin.page("/reports") and f'data-report-row="{row}"' in admin.page("/reports?show=resolved")


# ---------------------------------------------------------------- people --
def test_people_are_found_by_name_without_the_name_in_the_address(admin):  # noqa: F811
    number = seeker("zoe@example.test", "Zoe Zebra")
    seeker("max@example.test", "Max Other")
    html = form(admin, "/seekers", q="zoe zeb").get_data(as_text=True)
    assert "Zoe Zebra" in html and "Max Other" not in html
    assert "zoe@example.test" in admin.page(f"/seekers/{number}")
    assert "Zoe Zebra" not in admin.client.get(BASE + "/seekers?q=max").get_data(as_text=True) or "Max Other" in admin.page("/seekers?q=zoe")
    admin.page("/seekers/999999", 404)
    admin.page("/employers/999999", 404)


def test_a_search_needs_the_form_token(admin):  # noqa: F811
    r = admin.client.post(BASE + "/seekers", data={"q": "zoe"})
    assert r.status_code == 302 and "zoe" not in r.headers["Location"]


def test_the_employer_page_shows_money_only_with_that_permission(admin):  # noqa: F811
    assert "Paid so far" in admin.page("/employers/1")
    admin.permissions = ["users.manage"]
    assert "Paid so far" not in admin.page("/employers/1")


def test_quick_search_keeps_the_words_out_of_the_audit_log(admin):  # noqa: F811
    seeker("zoe@example.test", "Zoe Zebra")
    found = admin.post("/search", {"q": "zebra"})["found"]
    assert [f["label"] for f in found] == ["Zoe Zebra"]
    assert "ebra" not in str(admin.log)
    number = ad(title="Zebra Keeper")
    job_store.refresh()
    assert {f["group"] for f in admin.post("/search", {"q": "zebra"})["found"]} == {"Job ads", "Job seekers"}
    admin.permissions = ["users.manage"]
    assert f"/jobs/{number}" not in str(admin.post("/search", {"q": "zebra"}))


# ------------------------------------------------------------- downloads --
def rows_of(answer):
    return list(csv.reader(io.StringIO(answer["text"].lstrip("\ufeff"))))


def test_downloads_hold_every_row_and_no_formula(admin):  # noqa: F811
    seeker("eve@example.test", "=HYPERLINK(1)")
    rows = rows_of(admin.post("/export/seekers"))
    assert rows[0][:3] == ["Number", "Name", "Email"] and ["'=HYPERLINK(1)", "eve@example.test"] in [r[1:3] for r in rows]
    for kind in ("jobs", "employers", "applications", "payments"):
        answer = admin.post(f"/export/{kind}")
        table = rows_of(answer)
        assert answer["name"].endswith(".csv") and all(len(r) == len(table[0]) for r in table)


@pytest.mark.parametrize("kind,perm", [("jobs", "jobs.edit"), ("employers", "users.manage"), ("seekers", "users.manage"),
                                       ("applications", "applications.manage"), ("payments", "payments.view")])
def test_a_download_needs_the_permission_of_its_list_and_a_passkey(admin, kind, perm):  # noqa: F811
    admin.permissions = [p for p in admin_auth.PERMISSIONS if p != perm]
    admin.post(f"/export/{kind}", status=403)
    admin.permissions = ["dashboard.view", perm]
    admin.post(f"/export/{kind}")
    admin.fresh = False
    assert admin.post(f"/export/{kind}", status=401)["reauth_required"]


# --------------------------------------------------------------- numbers --
def test_a_period_is_compared_with_the_one_before(admin):  # noqa: F811
    who = [seeker(f"n{i}@example.test") for i in range(4)]
    number = ad()
    with app_module.app.app_context():
        before = {s["key"]: s for s in admin_insights.overview(7)["series"]}["applications"]
        for person, day in zip(who, (0, 1, 6, 9)):
            seeker_store.add_application(person, job_store.get_job(number), "")
            app_module.db.get_db().table("applications").update({"applied_at": ago(days=day)}).eq("seeker_id", person).execute()
        after = {s["key"]: s for s in admin_insights.overview(7)["series"]}["applications"]
    assert (after["total"] - before["total"], after["before"] - before["before"]) == (3, 1)
    assert len(after["now"]) == 7 and sum(after["now"]) == after["total"]


@pytest.mark.parametrize("days", admin_insights.PERIODS)
def test_every_period_has_its_steps(admin, days):  # noqa: F811
    with app_module.app.app_context():
        numbers = admin_insights.overview(days, money=True)
    assert days % admin_insights.PERIODS[days][1] == 0
    assert all(len(s["now"]) == len(s["earlier"]) == len(numbers["steps"]) for s in numbers["series"])
    admin.page(f"/insights?days={days}")


@pytest.mark.parametrize("value", ["", "0", "-5", "abc", "99999999999999999999"])
def test_unknown_periods_show_the_usual_one(admin, value):  # noqa: F811
    assert "Last 30 days" in admin.page(f"?days={value}")


def test_an_ad_without_applications_is_named(admin):  # noqa: F811
    ad(title="Lonely Job", published_at=ago(days=12), live_from=ago(days=12))
    job_store.refresh()
    assert "Lonely Job" in admin.page("/insights")


@pytest.mark.parametrize("location,region", [("Perth, Western Australia, Australia", "Western Australia"), ("Perth, WA", "Western Australia"),
                                             ("Sydney, NSW, Australia", "New South Wales"), ("Hobart, Tasmania", "Tasmania"),
                                             ("Remote", "Remote"), ("", "No place"), (None, "No place")])
def test_one_state_has_one_name(location, region):
    assert admin_insights._region(location) == region


# ----------------------------------------------------------------- frame --
def test_the_menu_shows_only_what_the_admin_may_open(admin):  # noqa: F811
    html = admin.page("")
    assert 'class="ad-side"' in html and "jf-splash" not in html and "nx-pubnav" not in html
    for path in ("check-jobs", "employers", "payments", "audit"):
        assert f'href="{BASE}/{path}"' in html
    admin.permissions = ["dashboard.view"]
    html = admin.page("")
    for path in ("check-jobs", "employers", "payments", "audit", "jobs"):
        assert f'href="{BASE}/{path}"' not in html
    assert f'href="{BASE}/insights"' in html


def test_admin_scripts_use_no_browser_boxes():
    for path in (app_module.app.static_folder + f"/js/{n}.js" for n in ("admin", "admin-ui", "admin-manage", "admin-auth", "admin-check", "admin-overview")):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        assert not any(word in text for word in ("alert(", " prompt(", "window.confirm(", "!confirm(")), path


def test_a_database_problem_is_said(admin, monkeypatch):  # noqa: F811
    def broken(*a, **kw):
        raise APIError("57014", "timeout")
    monkeypatch.setattr("admin_people.get_db", broken)
    assert "did not answer" in admin.page("/employers", 503)
