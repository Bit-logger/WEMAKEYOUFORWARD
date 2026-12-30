"""Module 2, the job seeker's account: deleting it, coming back, wrong passwords, and friendly profile checks."""
import re
from types import SimpleNamespace

import httpx
import pytest

import auth_common
import db
import employer_auth
import job_store
import seeker_store
from tests import conftest

APP, PASSWORD, MAIL = conftest.app_module.app, "Good12345", "nina@mail.test"


@pytest.fixture(autouse=True)
def _no_lockouts():
    auth_common.failed_logins.clear()
    yield
    auth_common.failed_logins.clear()


def token(client, page="/seeker/login"):
    html = client.get(page, follow_redirects=True).get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)', html)[1]


def post(client, url, **fields):
    return client.post(url, data={**fields, "csrf_token": token(client)})


def api(client, url, body):
    return client.post(url, json=body, headers={"X-CSRF-Token": token(client)})


def register(mail=MAIL, password=PASSWORD, name="Nina Lee"):
    return post(APP.test_client(), "/seeker/register", full_name=name, email=mail, password=password,
                password_confirm=password)


def login(password=PASSWORD, mail=MAIL, role="seeker"):
    client = APP.test_client()
    res = post(client, f"/{role}/login", email=mail, password=password)
    return client, res.status_code == 302, res.get_data(as_text=True)


# ------------------------------------------------------------ deleting --
def test_deleting_the_account_removes_the_login(fake_db):
    register()
    client, ok, _ = login()
    assert ok and MAIL in fake_db.users
    assert api(client, "/api/seeker/delete-account", {}).status_code == 400 and MAIL in fake_db.users
    assert api(client, "/api/seeker/delete-account", {"confirm": "DELETE"}).get_json()["ok"]
    assert MAIL not in fake_db.users and not [s for s in fake_db.rows["seekers"] if s["email"] == MAIL]
    assert not login()[1]
    register(password="Another123")                 # the same person can come back with a new password
    assert login("Another123")[1] and not login()[1]


def test_the_login_stays_while_the_other_account_uses_it(fake_db):
    mail = employer_auth.DEMO_EMAIL
    fake_db.users[mail] = PASSWORD
    with APP.app_context():
        assert seeker_store.delete_seeker_account(seeker_store.create_seeker(mail, "Two Hats"))
        assert mail in fake_db.users
        employer = db.get_employer_by_email(mail)
        assert job_store.delete_employer_account(employer["id"])[0]
        assert mail not in fake_db.users


def test_a_login_on_a_later_page_is_found(fake_db, monkeypatch):
    users = [SimpleNamespace(id=str(n), email=f"p{n}@mail.test") for n in range(120)]
    gone = []
    admin = SimpleNamespace(list_users=lambda page, per_page: users[(page - 1) * 50:page * 50], delete_user=gone.append)
    monkeypatch.setattr(fake_db, "auth", SimpleNamespace(admin=admin))
    with APP.app_context():
        assert db.delete_login("P119@mail.test") and gone == ["119"]
        assert db.delete_login("nobody@mail.test") and gone == ["119"]


def test_supabase_trouble_does_not_undo_the_deletion(fake_db, monkeypatch, caplog):
    register()
    monkeypatch.setattr(fake_db, "auth", SimpleNamespace())
    with APP.app_context():
        assert seeker_store.delete_seeker_account(next(s["id"] for s in fake_db.rows["seekers"] if s["email"] == MAIL))
    assert "could not be removed" in caplog.text and MAIL not in caplog.text


# ------------------------------------------------------ register, login --
def test_an_employer_can_also_be_a_job_seeker(fake_db):
    fake_db.users["two@firm.test"] = PASSWORD
    res = register("two@firm.test", "Different123")
    assert "already has a JOBFLEX password" in res.get_data(as_text=True)      # not "check your email": none is sent
    assert login(mail="two@firm.test")[1] and not login("Different123", "two@firm.test")[1]


@pytest.mark.parametrize("role", ["seeker", "employer"])
def test_an_outage_is_not_a_wrong_password(role, fake_db, monkeypatch):
    def down(_body):
        raise httpx.ConnectError("no route")
    mail = MAIL if role == "seeker" else employer_auth.DEMO_EMAIL
    if role == "seeker":
        register()
    fake_db.users[mail] = PASSWORD
    with monkeypatch.context() as m:
        m.setattr(fake_db.auth, "sign_in_with_password", down)
        for _ in range(8):
            assert "not available right now" in login(mail=mail, role=role)[2]
    assert login(mail=mail, role=role)[1]                                      # nobody was locked out
    for _ in range(6):
        login("wrong1234", mail, role)
    assert "Too many failed attempts" in login(mail=mail, role=role)[2]        # real guesses still are


# ------------------------------------------------------------- profile --
@pytest.fixture
def nina():
    register()
    return login()[0]


@pytest.mark.parametrize("typed, saved", [("linkedin.com/in/nina", "https://linkedin.com/in/nina"),
                                          ("https://nina.example/x", "https://nina.example/x"), ("", ""),
                                          ("javascript:alert(1)", None), ("nina", None), ("ftp://a.test", None)])
def test_links_are_completed(nina, typed, saved):
    res = api(nina, "/api/seeker/profile/additional", {"work_rights": "Citizen", "pref_job_type": "Full-time", "linkedin": typed})
    assert (res.status_code == 422) == (saved is None)
    if saved is not None:
        html = nina.get("/seeker/profile").get_data(as_text=True)
        assert f'name="linkedin" type="text" inputmode="url" value="{saved}"' in html


@pytest.mark.parametrize("start, end, ok", [("2024", "2019", False), ("Jan 2023", "Mar 2022", False), ("2020", "2020", True),
                                            ("Jan 2023", "Present", True), ("", "", True)])
def test_a_role_cannot_end_before_it_starts(nina, start, end, ok):
    row = {"title": "Nurse", "company": "RPA", "start": start, "end": end}
    assert (api(nina, "/api/seeker/profile/experience", {"experience": [row]}).status_code != 422) == ok


def test_labels_belong_to_their_boxes(nina):
    html = nina.get("/seeker/resume").get_data(as_text=True)
    assert 'for="target-role"' in html and 'for="resume-paste"' in html


def test_the_year_message_gives_the_range(nina):
    row = {"qualification": "Bachelor", "institution": "RMIT", "year": "2099"}
    res = api(nina, "/api/seeker/profile/education", {"education": [row]})
    assert res.status_code == 422 and "between 1950 and" in res.get_data(as_text=True)


# ------------------------------------------------------------- privacy --
def test_one_job_seeker_cannot_reach_another(nina, fake_db):
    job = next(j["id"] for j in fake_db.rows["jobs"] if j["status"] == "Approved")
    with APP.app_context():
        mine = seeker_store.get_seeker_by_email(MAIL)["id"]
        assert seeker_store.add_application(mine, job)
        application = next(a["id"] for a in fake_db.rows["applications"] if a["seeker_id"] == mine)
    register("other@mail.test", name="Omar Haddad")
    other = login(mail="other@mail.test")[0]
    before = [dict(a) for a in fake_db.rows["applications"]]
    assert nina.get(f"/api/seeker/messages/{application}").status_code == 200
    assert other.get(f"/api/seeker/messages/{application}").status_code == 404
    assert other.get(f"/seeker/messages/{application}").status_code in (302, 404)
    assert api(other, f"/api/seeker/messages/{application}", {"body": "hi"}).status_code == 404
    assert api(other, f"/api/seeker/applications/{application}/remove", {}).status_code in (400, 404, 409)
    assert fake_db.rows["applications"] == before
    for page in ("/seeker/profile", "/seeker/resume", "/seeker/applications", "/seeker/account"):
        html = other.get(page).get_data(as_text=True)
        assert "Omar Haddad" in html, page
        assert MAIL not in html, page
        assert "Nina Lee" not in html, page


def test_employers_see_only_people_who_agreed(nina, fake_db):
    api(nina, "/api/seeker/profile/skills", {"skills": "Phlebotomy, Triage, Wound care"})
    boss = APP.test_client()
    boss.get("/employer/skip")
    for visible in (True, False):
        api(nina, "/api/seeker/profile/additional", {"work_rights": "Citizen", "pref_job_type": "Full-time",
                                                     "visible_to_employers": visible})
        found = boss.get("/api/employer/candidates?q=Phlebotomy")
        assert found.status_code == 200 and ("Phlebotomy" in found.get_data(as_text=True)) == visible
        assert MAIL not in found.get_data(as_text=True)


def test_forgot_password_never_tells_who_has_an_account(fake_db, monkeypatch):
    register()
    asked = []
    monkeypatch.setattr(auth_common, "request_password_reset", lambda email, _page: asked.append(email))
    pages = [re.sub(r'(csrf|nonce)[^>]*|' + mail, "", post(APP.test_client(), "/seeker/forgot", email=mail).get_data(as_text=True))
             for mail in (MAIL, "nobody@mail.test")]
    assert pages[0] == pages[1] and "If an account exists" in pages[0] and len(asked) == 2


@pytest.mark.parametrize("query", ["", "?error=access_denied", "?code=x&state=wrong"])
def test_google_problems_go_back_to_the_login_page(query):
    client = APP.test_client()
    res = client.get("/seeker/google/callback" + query)
    assert res.status_code == 302 and "/seeker/login" in res.location
    assert client.get("/dashboard/seeker").status_code == 302
