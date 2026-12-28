"""The JSON API, the company email rule, the message limit, deleting with confirmation, and news for employers."""
import json
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

import app as app_module
import data
import inbox
import job_alerts
import job_store
import validators
from tests import conftest

COLLECTION = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "postman",
                          "JOBFLEX.postman_collection.json")
HEADERS = {"X-CSRF-Token": "tok"}
JOB = {"title": "Java Developer", "description": "Build services.", "location": "Sydney, New South Wales, Australia",
       "industry": "Technology", "type": "Full-time", "mode": "Hybrid", "experience": "1-3 years",
       "salary_min": 90000, "salary_max": 120000,
       "responsibilities": "Write code", "requirements": "Java"}


def signed_in(role, account_id=1):
    client = app_module.app.test_client()
    with client.session_transaction() as s:
        s.update({f"{role}_id": account_id, "_csrf": "tok", "login_at": 9e9})
    return client


def post(client, path, body=None, method="post"):
    return getattr(client, method)(path, json=body or {}, headers=HEADERS)


@pytest.fixture
def seeker():
    return signed_in("seeker")


@pytest.fixture
def employer():
    return signed_in("employer")


@pytest.fixture
def application(seeker, employer):
    """A job of employer 1 that seeker 1 applied to: (job id, application id)."""
    job_id = post(employer, "/api/post-job", JOB).get_json()["job_id"]
    with app_module.app.app_context():
        job_store.go_live(job_store.get_job(job_id), 30)
    assert post(seeker, f"/api/jobs/{job_id}/apply").status_code == 201
    found = [a for a in seeker.get("/api/seeker/applications").get_json()["applications"] if a["job"]["id"] == job_id]
    return job_id, found[0]["id"]


# ------------------------------------------------------------- Postman --
def test_the_whole_postman_collection_works_from_top_to_bottom():
    """Sends every request of the collection, in order, with its variables, and expects the status it promises."""
    with open(COLLECTION, encoding="utf-8") as f:
        collection = json.load(f)
    values = {x["key"]: x["value"] for x in collection["variable"]}
    assert not any(values[k] for k in ("seeker_password", "employer_password", "csrf_token"))
    values.update(base_url="", seeker_email=conftest.seeker_auth.DEMO_EMAIL, seeker_password="OfflineDemo123",
                  employer_email=conftest.employer_auth.DEMO_EMAIL, employer_password="OfflineDemo123")
    conftest.FAKE.users.update({values["seeker_email"]: "OfflineDemo123", values["employer_email"]: "OfflineDemo123"})
    os.environ["JOBFLEX_DEMO_MODE"] = "1"

    def fill(text):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values[m[1]]), text)

    client = app_module.app.test_client()
    try:
        for folder in collection["item"]:
            for item in folder["item"]:
                r, script = item["request"], "\n".join(item["event"][0]["script"]["exec"])
                resp = client.open(fill(r["url"]["raw"]), method=r["method"],
                                   headers={h["key"]: fill(h["value"]) for h in r["header"]},
                                   data=fill(r["body"]["raw"]) if "body" in r else None)
                expected = json.loads(re.search(r"oneOf\((\[.*?\])\)", script)[1])
                assert resp.status_code in expected, (folder["name"], item["name"], resp.get_data(as_text=True)[:300])
                answer = resp.get_json()
                values["csrf_token"] = answer.get("csrf_token") or values["csrf_token"]
                for path, key in re.findall(r"const id = b\.(\S+?);.*?set\('(\w+)'", script):
                    for part in path.replace("?.[0]?", "").split("."):
                        answer = answer[0] if isinstance(answer, list) else answer
                        answer = answer[part]
                    values[key] = answer
    finally:
        os.environ["JOBFLEX_DEMO_MODE"] = ""


# ------------------------------------------------------------ profile --
def test_profile_section_is_saved_and_read_back(seeker):
    rows = [{"qualification": "BSc", "institution": "RMIT", "year": "2024"}]
    assert post(seeker, "/api/seeker/profile/education", {"education": rows}).status_code == 201
    assert seeker.get("/api/seeker/profile/education").get_json()["values"] == {"education": rows}


@pytest.mark.parametrize("section, body, field", [
    ("basic", {}, "full_name"), ("skills", {"skills": ["Java"]}, "skills"), ("experience", {}, "experience"),
    ("education", {"education": [{"qualification": "BSc"}]}, "education"), ("additional", {}, "additional"),
    ("education", {"education": [{"qualification": "a", "institution": "b", "year": "²024"}]}, "education")])
def test_profile_mistakes_are_named(seeker, section, body, field):
    resp = post(seeker, f"/api/seeker/profile/{section}", body)
    assert resp.status_code == 422 and field in resp.get_json()["errors"]


@pytest.mark.parametrize("body", [{"education": "x"}, {"education": [1, None, {"year": []}]}, None])
def test_profile_survives_strange_json(seeker, body):
    assert post(seeker, "/api/seeker/profile/education", body).status_code in (201, 422)
    assert post(seeker, "/api/seeker/profile/experience", body).status_code == 422


def test_unknown_section_missing_token_and_wrong_account(seeker, employer):
    assert post(seeker, "/api/seeker/profile/nothing").status_code == 404
    assert seeker.get("/api/seeker/profile/nothing").status_code == 404
    assert seeker.post("/api/seeker/profile/skills", json={}).status_code == 403
    assert employer.get("/api/seeker/profile").status_code == 403
    assert app_module.app.test_client().get("/api/employer/applicants").status_code == 401


def test_profile_form_without_javascript(seeker):
    url = "/seeker/profile/skills"
    assert seeker.post(url, data={"csrf_token": "tok", "skills": "Java, SQL, Go"}).status_code == 302
    assert seeker.get("/api/seeker/profile/skills").get_json()["values"]["skills"] == ["Java", "SQL", "Go"]
    assert seeker.post(url, data={"csrf_token": "tok", "skills": "Java"}).status_code == 422


def test_api_errors_are_json(seeker):
    for resp, status in ((seeker.get("/api/seeker/profile/skills/x"), 404), (seeker.put("/api/session"), 405),
                         (seeker.post("/api/logout"), 403)):
        assert resp.status_code == status and resp.get_json()["ok"] is False


# ------------------------------------------------------ every address --
def api_changes():
    """Every API address that changes something, also the ones added later. (The admin ones have their own tests.)"""
    ids = {"int": "1", "any(seeker,employer)": "seeker"}
    for rule in app_module.app.url_map.iter_rules():
        if rule.rule.startswith("/api/") and not rule.rule.startswith("/api/admin/"):
            path = re.sub(r"<(?:(.+?):)?\w+>", lambda m: ids.get(m[1], "basic"), rule.rule)
            for method in sorted(rule.methods & {"POST", "PUT", "PATCH", "DELETE"}):
                yield method, path


@pytest.mark.parametrize("role", ["seeker", "employer"])
def test_every_change_needs_the_token_and_a_json_object(role, fake_db, monkeypatch):
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "1")            # the demo switcher is checked as well
    before, changes = fake_db.snapshot()[0], list(api_changes())
    assert len(changes) >= 40
    client = signed_in(role)
    for method, path in changes:
        for body in ({}, {"confirm": "DELETE", "reason": "x"}):
            assert client.open(path, method=method, json=body).status_code == 403, (method, path)
        for body in ("text", 5, ["x"], [], True):
            resp = client.open(path, method=method, json=body, headers=HEADERS)
            assert resp.status_code == 400 and resp.get_json()["ok"] is False, (method, path, body)
    assert fake_db.rows == before


@pytest.mark.parametrize("role, path, fields", [
    ("seeker", "/api/jobs/1000/apply", ["cover_note"]), ("seeker", "/api/jobs/1000/report", ["reason", "details"]),
    ("seeker", "/api/seeker/searches", ["keywords", "location", "filters", "frequency"]),
    ("seeker", "/api/seeker/interview/generate", ["job_role", "job_description", "company_requirements", "target_days"]),
    ("seeker", "/api/seeker/interview/answer", ["day", "question", "choice"]),
    ("seeker", "/api/seeker/interview/ask", ["topic", "question"]),
    ("seeker", "/api/seeker/resume/generate", ["resume_text", "target_role", "job_ad", "use_profile"]),
    ("seeker", "/api/seeker/resume/word", ["resume", "template"]), ("seeker", "/api/seeker/resume", ["content", "summary"]),
    ("seeker", "/api/seeker/resume/apply-to-profile", ["summary", "skills"]), ("seeker", "/api/chat", ["message", "history"]),
    ("employer", "/api/applicants/1/stage", ["stage", "interview_at", "feedback"]),
    ("employer", "/api/checkout", ["job_id", "package"]), ("employer", "/api/payments/bulk-checkout", ["job_ids"]),
    ("employer", "/api/employer/jobs/bulk-upload", ["jobs"]), ("employer", "/api/demo-role", ["role"])])
def test_fields_of_the_wrong_type_are_no_server_error(role, path, fields, monkeypatch):
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "1")
    monkeypatch.setattr("groq_service.call_groq", lambda *a, **k: ("Fine.", None))      # also the code behind the AI key
    monkeypatch.setattr("groq_service.get_api_key", lambda: "key")
    good = {"reason": "Something else", "job_role": "Nurse", "question": "Why?", "message": "Hi", "resume_text": "Java",
            "keywords": "java", "stage": "Interview", "day": 1, "choice": 0}
    client = signed_in(role)
    for field in fields:
        for wrong in (None, 5, True, float("inf"), ["x"], [None], {"a": 1}, [{"a": None}]):
            body = {**{f: good[f] for f in fields if f in good}, field: wrong}
            assert post(client, path, body).status_code != 500, (path, field, wrong)
            with client.session_transaction() as s:                                     # the demo switcher signs out
                s.update({f"{role}_id": 1, "_csrf": "tok", "login_at": 9e9})


def test_guests_are_asked_to_log_in_and_pages_send_the_token():
    guest = app_module.app.test_client()
    assert guest.post("/api/jobs/1000/apply", json={}).status_code == 401       # the page then opens the login
    page = guest.get("/jobs").get_data(as_text=True)
    assert page.index("headers.set('X-CSRF-Token'") < page.index("js/app.js")


# ------------------------------------------------------- company email --
@pytest.mark.parametrize("email, ok", [
    ("hr@acme.com.au", True), ("a@northlane.com.au", True), ("a@gmail.com", False), ("a@GMAIL.com", False),
    ("a@yahoo.co.in", False), ("a@outlook.com.au", False), ("a@proton.me", False), ("a@bigpond.com", False)])
def test_company_email(email, ok):
    assert (validators.validate_company_email(email) is None) is ok


def test_personal_email_can_not_register_or_post(employer, fake_db):
    body = {"email": "boss@gmail.com", "password": "Passw0rd99"}
    assert "email" in post(employer, "/api/employer/register", body).get_json()["errors"]
    with app_module.app.app_context():
        app_module.db.get_db().table("employers").update({"email": app_module.db.enc.encrypt_row(
            "employers", {"email": "boss@gmail.com"})["email"]}).eq("id", 1).execute()
    for path in ("/api/post-job", "/api/checkout", "/api/employer/jobs/bulk-upload", "/api/payments/job-checkout",
                 "/api/payments/bulk-checkout"):
        resp = post(employer, path, JOB)
        assert resp.status_code == 403 and "company email" in resp.get_json()["error"], path
    assert employer.get("/post-job").status_code == 302
    assert employer.get("/dashboard/employer").status_code == 200


# ------------------------------------------------------------ messages --
def test_each_side_can_send_25_messages(seeker, employer, application, monkeypatch):
    monkeypatch.setattr(inbox.security, "too_often", lambda *a: False)      # there is also a limit per minute
    assert inbox.MESSAGE_LIMIT == 25
    url = f"/messages/{application[1]}"
    for n in range(inbox.MESSAGE_LIMIT):
        resp = post(seeker, "/api/seeker" + url, {"body": f"m{n}"})
        assert resp.status_code == 201 and resp.get_json()["left"] == inbox.MESSAGE_LIMIT - n - 1
    assert post(seeker, "/api/seeker" + url, {"body": "one more"}).status_code == 409
    assert seeker.post("/seeker" + url, data={"csrf_token": "tok", "body": "one more"}).status_code == 200
    page = seeker.get("/seeker" + url).get_data(as_text=True)
    assert "You have sent all 25 messages" in page and "<textarea" not in page
    assert post(employer, "/api/employer" + url, {"body": "reply"}).status_code == 201
    assert len(employer.get("/api/employer" + url).get_json()["messages"]) == inbox.MESSAGE_LIMIT + 1


def test_messages_of_other_people_are_not_found(application):
    assert signed_in("seeker", 999).get(f"/api/seeker/messages/{application[1]}").status_code == 401
    assert signed_in("seeker").get("/api/seeker/messages/99999").status_code == 404


# -------------------------------------------------------- role search --
@pytest.mark.parametrize("words, title, found", [
    ("python developer", "Python Developer", True), ("java dev", "Senior Java Developer", True),
    ("java", "JavaScript Developer", True), ("java developer", "JavaScript Developer", False),
    ("front-end", "Front End Developer", True), ("python", "Data Analyst", False),
    ("java developer", "Java Engineer", True), ("", "Nurse", True), ("c++", "C++ Developer", True)])
def test_role_search(words, title, found):
    assert job_alerts.title_matches(words, title) is found


# -------------------------------------------------------------- drafts --
def test_only_an_own_draft_can_be_changed(employer, application):
    job_id = post(employer, "/api/post-job", JOB).get_json()["job_id"]
    url = f"/api/employer/jobs/{job_id}"
    assert post(employer, url, {**JOB, "title": "Java Lead"}, "put").status_code == 200
    assert employer.get(url).get_json()["job"]["title"] == "Java Lead"
    assert "Java Lead" in employer.get(f"/post-job?job={job_id}").get_data(as_text=True)
    assert post(employer, url, {**JOB, "experience": ""}, "put").status_code == 400
    assert post(employer, f"/api/employer/jobs/{application[0]}", JOB, "put").status_code == 200    # online: a correction
    assert employer.get(f"/post-job?job={application[0]}").status_code == 200
    assert post(employer, "/api/employer/jobs/1005", JOB, "put").status_code == 404                 # not theirs


# ------------------------------------------------------------ deleting --
def test_deleting_needs_the_word_and_is_recorded(seeker, employer, application):
    url = f"/api/employer/jobs/{application[0]}/delete"
    assert post(employer, url).status_code == 400
    assert employer.post(url, json={"confirm": "DELETE"}).status_code == 403                        # no token
    assert post(seeker, "/api/seeker/delete-account").status_code == 400
    assert post(employer, "/api/employer/delete-account", {"confirm": "delete"}).status_code == 400
    assert post(employer, url, {"confirm": "DELETE"}).status_code == 200
    assert post(seeker, "/api/seeker/delete-account", {"confirm": "DELETE"}).status_code == 200
    with app_module.app.app_context():
        log = job_store.deletions()
    assert [(d["entity"], d["actor_role"]) for d in log[:2]] == [("seeker", "seeker"), ("job", "employer")]
    assert "@" not in json.dumps(log[:2]) and "Java Developer" in log[1]["detail"]


def test_delete_options_are_only_in_account_settings(seeker, employer):
    for client, pages in ((seeker, ("/seeker/profile", "/dashboard/seeker")),
                          (employer, ("/employer/setup", "/dashboard/employer"))):
        for page in pages:
            html = client.get(page).get_data(as_text=True).lower()
            assert "delete account" not in html and "danger zone" not in html and "delete-account" not in html
    html = employer.get("/employer/account").get_data(as_text=True)
    assert 'id="delete-options"' in html and 'id="delete-job"' in html
    assert 'id="delete-job"' not in seeker.get("/seeker/account").get_data(as_text=True)


# --------------------------------------------------- news for employers --
def test_one_warning_before_a_job_ends(employer, application, fake_db):
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    with app_module.app.app_context():
        job_store.update_job(application[0], closing_date=soon)
        inbox.job_end_notices()
        inbox.job_end_notices()
    rows = [n for n in fake_db.rows["notifications"] if n["kind"] == "ending" and "Java Developer" in n["title"]]
    assert len(rows) == 1


def test_employer_hears_what_the_admin_did(application, fake_db):
    with app_module.app.app_context():
        inbox.job_moderated(job_store.get_job(application[0]), "Rejected", "No salary given")
    news = fake_db.rows["notifications"][-1]
    assert news["kind"] == "job" and "No salary given" in news["body"]


def test_admin_page_shows_the_deletion_history(employer, application, monkeypatch):
    assert post(employer, f"/api/employer/jobs/{application[0]}/delete", {"confirm": "DELETE"}).status_code == 200
    admin = {"id": "a", "email": "a@jobflex.test", "name": "A", "role": "super_admin", "permissions": [], "status": "active"}
    monkeypatch.setattr(app_module.admin_auth, "current_admin", lambda: admin)
    page = app_module.app.test_client().get(f"/{app_module.ADMIN_PATH}").get_data(as_text=True)
    history = page[page.index('id="deletion-history"'):][:4000]
    assert f"Job #{application[0]}" in history and "Java Developer" in history and "Employer #1" in history
