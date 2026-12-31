"""Confirm password, a search with a typing mistake, a real job title for interview practice, and copying a job."""
import json
import re
import time
from pathlib import Path

import pytest

import auth_common
import data
import job_alerts
import job_store
import validators
from tests import conftest

APP, FAKE, PASSWORD = conftest.app_module.app, conftest.FAKE, "Good12345"
ROOT = Path(__file__).resolve().parent.parent


def client_for(role="", account=1):
    client = APP.test_client()
    with client.session_transaction() as s:
        s["_csrf"] = "tok"
        if role:
            s.update({f"{role}_id": account, "auth_at": time.time()})
    return client


def html(res):
    return res.get_data(as_text=True)


# ------------------------------------------------------------ confirm password --
@pytest.mark.parametrize("role,mail", [("seeker", "two@mail.test"), ("employer", "two@acme-tools.com")])
def test_a_new_account_needs_the_same_password_twice(role, mail):
    c = client_for()
    page = html(c.get(f"/{role}/register"))
    assert 'name="password_confirm"' in page and "Password *" in page and "Confirm password *" in page
    form = {"csrf_token": "tok", "full_name": "Two Times", "email": mail, "password": PASSWORD}
    for again, message in (("Other12345", "The two passwords are not the same."), ("", "Enter the password again.")):
        page = html(c.post(f"/{role}/register", data={**form, "password_confirm": again}))
        assert message in page and mail not in FAKE.users
    assert c.post(f"/{role}/register", data=form).status_code == 200 and mail not in FAKE.users      # field left out
    assert c.post(f"/{role}/register", data={**form, "password_confirm": PASSWORD}).status_code == 302
    assert mail in FAKE.users


@pytest.mark.parametrize("role", ["seeker", "employer"])
def test_a_reset_password_is_typed_twice(role, monkeypatch):
    saved = []
    monkeypatch.setattr(auth_common, "complete_password_reset", lambda password, *a: saved.append(password))
    c = client_for()
    form = {"csrf_token": "tok", "access_token": "a", "password": PASSWORD}
    page = html(c.post(f"/{role}/reset", data={**form, "password_confirm": "Other12345"}))
    assert "The two passwords are not the same." in page and 'value="a"' in page and not saved
    assert c.post(f"/{role}/reset", data={**form, "password_confirm": PASSWORD}).status_code == 302 and saved == [PASSWORD]


@pytest.mark.parametrize("role", ["seeker", "employer"])
def test_the_json_api_checks_the_second_password_when_it_is_sent(role):
    c = client_for()
    body = {"full_name": "Two Times", "email": "json@acme-tools.com", "password": PASSWORD, "password_confirm": "no"}
    res = c.post(f"/api/{role}/register", json=body, headers={"X-CSRF-Token": "tok"})
    assert res.status_code == 422 and "password_confirm" in res.get_json()["errors"]
    body.pop("password_confirm")
    assert c.post(f"/api/{role}/register", json=body, headers={"X-CSRF-Token": "tok"}).status_code == 201


def test_the_employer_pages_speak_to_employers():
    c = client_for()
    assert "Find your next great hire" in html(c.get("/employer/register"))
    assert "Your next career awaits</p>" in html(c.get("/seeker/register"))


# ---------------------------------------------------------- interview practice --
@pytest.mark.parametrize("role,fine", [(".", 0), ("12345", 0), ("a", 0), ("aaaa", 0), ("asdfgh", 0), ("qwerty", 0),
                                       ("HR", 1), ("CNC Operator", 1), ("Nurse", 1), ("C++ developer", 1), ("Poet", 1)])
def test_interview_practice_wants_a_job_title(role, fine):
    assert (validators.validate_job_role(role) is None) == bool(fine)
    if not fine:
        res = client_for("seeker").post("/api/seeker/interview/generate", json={"job_role": role, "days": 7},
                                        headers={"X-CSRF-Token": "tok"})
        assert res.status_code == 400 and "real job title" in res.get_json()["error"]


# ------------------------------------------------------------- typing mistakes --
MISTAKES = ["pyhton", "enginer", "sofware enginer", "devloper", "marketng", "Pyhton Developer", "engineer", "python", "nurze",
            "zzzzqq", "jav", "cok", "", "!!", "warehose leader", "acountant", "react", "bright retial"]


def test_a_search_with_a_typing_mistake_finds_the_jobs():
    c = client_for()
    right, wrong = (c.get(f"/api/jobs?q={q}").get_json() for q in ("engineer", "enginer"))
    assert right["total"] > 0 and right["corrected_to"] is None
    assert wrong["corrected_to"] == "engineer" and wrong["total"] == right["total"]
    nothing = c.get("/api/jobs?q=zzzzqq").get_json()
    assert nothing["total"] == 0 and nothing["corrected_to"] is None


def test_a_right_or_short_word_is_never_changed():
    jobs = [{"title": t, "company": "Acme", "tags": []} for t in ("Book Binder", "Cook", "Java Developer")]
    assert job_alerts.corrected("cook", jobs) == "" and job_alerts.corrected("jva", jobs) == ""
    assert job_alerts.corrected("bok binder", jobs) == ""            # "bok" is too short to guess
    assert job_alerts.corrected("jaav devloper", jobs) == "java developer"
    assert job_alerts.corrected("nurse", jobs) == ""


def test_every_wrong_word_leads_to_jobs_or_stays():
    live = data.live_jobs()
    better = [job_alerts.corrected(m, live) for m in MISTAKES]
    assert "python" in better and "engineer" in better
    assert all(not b or any(job_alerts.keywords_match(b, j) for j in live) for b in better)


# ------------------------------------------------------------------ copy a job --
def employer_job(**changes):
    with APP.app_context():
        job = {**FAKE.rows["jobs"][0], "employer_id": 1, "is_demo": False, **changes}
        job.pop("id")
        saved = FAKE.table("jobs").insert(job).execute().data[0]
        job_store._invalidate()
    return saved


def test_an_old_job_is_copied_into_a_new_one():
    old = employer_job(title="Night Baker", status="Closed", closing_date="2020-01-01", tags=["Bread"],
                       questions=[{"text": "Can you start at 4 am?", "kind": "yesno", "want": "Yes"}])
    c, before = client_for("employer"), len(FAKE.rows["jobs"])
    page = html(c.get(f"/post-job?copy={old['id']}"))
    assert "Copy a job" in page and "Night Baker" in page and "Can you start at 4 am?" in page and "data-copied" in page
    draft = json.loads(re.search(r"data-draft='([^']*)'", page)[1].replace("&#34;", '"').replace("&amp;", "&"))
    assert draft["id"] is None and draft["closing_date"] == "" and draft["skills"] == ["Bread"]
    assert len(FAKE.rows["jobs"]) == before                             # nothing is saved by looking at it
    assert f"/post-job?copy={old['id']}" in html(c.get("/dashboard/employer"))


def test_only_an_own_job_can_be_copied():
    theirs = employer_job(employer_id=None)
    c = client_for("employer")
    assert c.get(f"/post-job?copy={theirs['id']}").status_code == 404
    assert c.get("/post-job?copy=abc").status_code == 404
    assert client_for().get(f"/post-job?copy={theirs['id']}").status_code == 302
