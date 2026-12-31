"""Company logo and description, changing the email address, two-step login and team members (migration_015)."""
import io
import json
import re
import struct
import time

import pyotp
import pytest

import account
import admin_crypto
import auth_common as ac
import company_logo
import db
import encryption
import job_store
import two_step
import validators as v
from tests.conftest import FAKE, app_module
from tests.fake_supabase import MIGRATION_015, MIGRATION_015_COLUMNS

APP = app_module.app
PASSWORD = "Blue-Harbour-42"
OWNER, SEEKER = 1, 1


def png(width=64, height=64):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x02\0\0\0" + b"x" * 40


def client_for(role=None, account_id=1):
    client = APP.test_client()
    with client.session_transaction() as s:
        s["_csrf"] = "tok"
        if role:
            s.update({f"{role}_id": account_id, "auth_at": time.time()})
    return client


def post(client, url, **form):
    with client.session_transaction() as s:
        s["_csrf"] = "tok"
    return client.post(url, data={"csrf_token": "tok", **form}, content_type="multipart/form-data" if "logo" in form else None)


def row(table, row_id):
    return next(r for r in FAKE.rows[table] if r["id"] == row_id)


def person(role, email, **fields):
    """A job seeker or an employer with a password."""
    base = {"employer": {"onboarding_complete": True}, "seeker": {"full_name": "Sam Lee"}}[role]
    made = FAKE.table(f"{role}s").insert({"email": email, **base, **fields}).execute().data[0]
    FAKE.users[email] = PASSWORD
    return made["id"]


def owner(email="owner@harbour.example", name="Harbour Works"):
    boss = person("employer", email)
    FAKE.table("companies").insert({"employer_id": boss, "name": name, "country": "AU", "registered_name": name,
                                    "contact_first": "Ann", "contact_last": "Lee", "phone_country": "AU",
                                    "phone": "412345678"}).execute()
    return boss


def add_job(employer_id, company="Harbour Works", **fields):
    source = {k: x for k, x in FAKE.rows["jobs"][0].items() if k != "id"}
    made = FAKE.table("jobs").insert({**source, "employer_id": employer_id, "company": company, "is_demo": False,
                                      "status": "Approved", "about_company": "", **fields}).execute().data[0]
    job_store.refresh()
    return made["id"]


@pytest.fixture
def emails(monkeypatch):
    sent = []
    monkeypatch.setattr(ac, "send_email", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def before_the_migration():
    FAKE.missing_tables, FAKE.missing_columns = set(MIGRATION_015), set(MIGRATION_015_COLUMNS)
    for table, column in MIGRATION_015_COLUMNS:
        for r in FAKE.rows[table]:
            r.pop(column, None)


COMPANY = {"company_name": "Harbour Works", "country": "AU", "registered_name": "Harbour Works Pty Ltd",
           "is_registered": "yes", "abn": "", "contact_first": "Ann", "contact_last": "Lee", "phone_country": "AU",
           "phone": "412 345 678"}


# ------------------------------------------------------------ company profile --
def test_the_logo_description_and_website_are_saved_and_shown_to_job_seekers():
    boss = owner()
    job = add_job(boss)
    client = client_for("employer", boss)
    done = post(client, "/employer/setup", **COMPANY, about="We build jetties.\n\n\n\nSince 1980. <b>x</b>",
                website="www.harbour.example", logo=(io.BytesIO(png()), "logo.png"))
    assert done.status_code == 302
    saved = FAKE.table("companies").select("*").eq("employer_id", boss).execute().data[0]
    assert saved["about"] == "We build jetties.\n\nSince 1980. <b>x</b>" and saved["website"] == "https://www.harbour.example"
    assert FAKE.files[("company-logos", saved["logo_path"])][1]["content-type"] == "image/png"
    address = f"https://offline.supabase.invalid/storage/v1/object/public/company-logos/{saved['logo_path']}"
    guest = client_for()
    for page in (f"/jobs/{job}", "/companies/harbour-works", "/companies"):
        html = guest.get(page).get_data(as_text=True)
        assert address in html and "We build jetties." in html and "<b>x</b>" not in html, page
    assert 'href="https://www.harbour.example"' in guest.get(f"/jobs/{job}").get_data(as_text=True)
    listed = next(j for j in guest.get("/api/jobs?q=&per_page=100").get_json()["jobs"] if j["id"] == job)
    assert listed["company_logo"] == address
    assert address in client.get("/dashboard/employer").get_data(as_text=True)
    assert address in client.get("/employer/setup").get_data(as_text=True)


def test_a_new_logo_replaces_the_old_file_and_it_can_be_removed():
    boss = owner()
    client = client_for("employer", boss)
    post(client, "/employer/setup", **COMPANY, logo=(io.BytesIO(png()), "a.png"))
    first = list(FAKE.files)
    post(client, "/employer/setup", **COMPANY, logo=(io.BytesIO(png(65)), "a.png"))
    assert len(FAKE.files) == 1 and list(FAKE.files) != first
    post(client, "/employer/setup", **COMPANY)                  # saving without a choice keeps it
    assert len(FAKE.files) == 1
    post(client, "/employer/setup", **COMPANY, remove_logo="1")
    assert not FAKE.files
    assert FAKE.table("companies").select("*").eq("employer_id", boss).execute().data[0]["logo_path"] is None


@pytest.mark.parametrize("raw", [b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", b"GIF89a" + b"x" * 60,
                                 b"MZ" + b"\0" * 90, b"", png(5000), png(0), png() + b"x" * company_logo.MAX_BYTES,
                                 b"\xff\xd8\xff\xe0", b"RIFF\0\0\0\0WEBPVP8 "])
def test_files_that_are_no_proper_picture_are_refused(raw):
    boss = owner()
    answer = post(client_for("employer", boss), "/employer/setup", **COMPANY, logo=(io.BytesIO(raw), "logo.png"))
    assert answer.status_code == 200 and not FAKE.files and 'id="logo-error"' in answer.get_data(as_text=True)


def test_jpeg_and_webp_pictures_are_recognised():
    jpeg = b"\xff\xd8\xff\xe0\x00\x10" + b"J" * 14 + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 120, 90) + b"\x03" * 12
    lossless = b"RIFF\0\0\0\0WEBPVP8L\0\0\0\0\x2f" + struct.pack("<I", 99 | 49 << 14) + b"\0" * 9
    extended = b"RIFF\0\0\0\0WEBPVP8X\0\0\0\0\0\0\0\0" + (299).to_bytes(3, "little") + (199).to_bytes(3, "little") + b"\0" * 9
    assert company_logo._jpeg_size(jpeg) == (90, 120) and company_logo.kind_of(jpeg) == "jpg"
    assert company_logo._webp_size(lossless) == (100, 50) and company_logo.kind_of(lossless) == "webp"
    assert company_logo._webp_size(extended) == (300, 200) and company_logo.kind_of(extended) == "webp"


@pytest.mark.parametrize("typed, kept", [
    ("", ""), ("company.com", "https://company.com"), ("http://company.com/jobs", "http://company.com/jobs"),
    ("javascript:alert(1)", None), ("https://user:pw@company.com", None), ("ftp://company.com", None), ("nothing", None),
    ('https://a.com/"onclick=', None), ("https://a.com:x", None), ("https://" + "a" * 200 + ".com", None)])
def test_only_real_website_addresses_are_kept(typed, kept):
    url, problem = v.clean_website(typed)
    assert (url == kept and problem is None) if kept is not None else problem


def test_another_company_name_on_an_ad_does_not_get_this_logo():
    """An admin can publish an ad for somebody else under one account."""
    boss = owner()
    FAKE.table("companies").update({"logo_path": "x.png"}).eq("employer_id", boss).execute()
    other = add_job(boss, company="Somebody Else")
    assert job_store.get_job(other)["company_logo"] == ""


def test_the_company_profile_still_saves_before_the_migration(before_the_migration):
    boss = owner()
    job = add_job(boss)
    client = client_for("employer", boss)
    done = post(client, "/employer/setup", **{**COMPANY, "company_name": "Harbour Works 2"}, about="New text",
                logo=(io.BytesIO(png()), "a.png"))
    assert done.status_code == 302 and not FAKE.files           # no file that nobody can find
    assert FAKE.table("companies").select("*").eq("employer_id", boss).execute().data[0]["name"] == "Harbour Works 2"
    with client.session_transaction() as s:
        assert any("can't be saved yet" in text for _kind, text in s["_flashes"])
    for page in (f"/jobs/{job}", "/companies", "/jobs", "/dashboard/employer", "/employer/account"):
        assert client.get(page).status_code == 200, page


# ------------------------------------------------------------- two-step login --
def turn_on(role, account_id):
    """Turn two-step login on through the page. Returns (secret, recovery codes)."""
    client = client_for(role, account_id)
    client.get(f"/{role}/account/two-step")
    with client.session_transaction() as s:
        secret = encryption.decrypt(s["new_totp"])
        assert secret not in json.dumps(dict(s), default=str)
    page = post(client, f"/{role}/account/two-step", code=pyotp.TOTP(secret).now()).get_data(as_text=True)
    return secret, re.findall(r"<li>(\w{4}-\w{4}-\w{4})</li>", page)


def code_in(secret, steps):
    return pyotp.TOTP(secret).at(time.time() + 30 * steps)


@pytest.mark.parametrize("role, email", [("seeker", "sam@people.example"), ("employer", "boss@harbour.example")])
def test_two_step_login_from_start_to_end(role, email, emails):
    who = person(role, email) if role == "seeker" else owner(email)
    home = "/dashboard/" + role
    secret, codes = turn_on(role, who)
    stored = row(f"{role}s", who)
    assert len(codes) == two_step.RECOVERY_CODES and stored["totp_secret"].startswith("enc:") and secret not in str(stored)
    assert not any(c in str(stored) for c in codes) and emails[-1][:2] == (email, "Two-step login is on")

    client = client_for()
    after = post(client, f"/{role}/login", email=email, password=PASSWORD)
    assert after.headers["Location"].startswith(f"/{role}/login/code")
    assert client.get(home).status_code == 302                                 # the password alone opens nothing
    assert client.get("/api/session").get_json()["signed_in_as"] is None
    assert post(client, f"/{role}/login/code", code="000000").status_code == 422
    good = code_in(secret, 1)
    assert post(client, f"/{role}/login/code", code=good).status_code == 302 and client.get(home).status_code == 200

    again = client_for()
    post(again, f"/{role}/login", email=email, password=PASSWORD)
    assert post(again, f"/{role}/login/code", code=good).status_code == 422       # a code works once
    assert post(again, f"/{role}/login/code", code=codes[0]).status_code == 302   # a recovery code instead
    third = client_for()
    post(third, f"/{role}/login", email=email, password=PASSWORD)
    assert post(third, f"/{role}/login/code", code=codes[0]).status_code == 422   # that works once too

    assert post(again, f"/{role}/account/two-step", code="123").status_code == 422
    assert two_step.enabled(row(f"{role}s", who))
    assert post(again, f"/{role}/account/two-step", code=codes[1]).status_code == 302
    assert not two_step.enabled(row(f"{role}s", who)) and emails[-1][1] == "Two-step login is off"
    plain = client_for()
    post(plain, f"/{role}/login", email=email, password=PASSWORD)
    assert plain.get(home).status_code == 200


def test_wrong_codes_lock_the_second_step_from_every_address():
    who = person("seeker", "sam@people.example")
    secret, _codes = turn_on("seeker", who)
    for n in range(5):
        client = client_for()
        post(client, "/seeker/login", email="sam@people.example", password=PASSWORD)
        client.environ_base["REMOTE_ADDR"] = f"203.0.113.{n}"
        assert post(client, "/seeker/login/code", code="000000").status_code == 422
    html = post(client, "/seeker/login/code", code=code_in(secret, 1)).get_data(as_text=True)
    assert "Too many wrong codes" in html and client.get("/dashboard/seeker").status_code == 302


def test_the_second_step_cannot_be_reached_or_kept_without_the_password():
    who = person("seeker", "sam@people.example")
    secret, _codes = turn_on("seeker", who)
    client = client_for()
    assert post(client, "/seeker/login/code", code=code_in(secret, 1)).headers["Location"] == "/seeker/login"
    post(client, "/seeker/login", email="sam@people.example", password=PASSWORD)
    assert post(client, "/employer/login/code", code=code_in(secret, 1)).headers["Location"] == "/employer/login"
    with client.session_transaction() as s:
        s["two_step"] = {**s["two_step"], "at": time.time() - two_step.WAIT - 1}
    assert post(client, "/seeker/login/code", code=code_in(secret, 1)).headers["Location"] == "/seeker/login"
    assert client.get("/dashboard/seeker").status_code == 302


def test_two_step_login_through_the_api():
    who = person("seeker", "sam@people.example")
    secret, _codes = turn_on("seeker", who)
    client = client_for()
    token = client.get("/api/session").get_json()["csrf_token"]
    first = client.post("/api/seeker/login", json={"email": "sam@people.example", "password": PASSWORD}, headers={"X-CSRF-Token": token})
    assert first.status_code == 401 and first.get_json()["two_step"] is True
    headers = {"X-CSRF-Token": first.get_json()["csrf_token"]}
    assert client.get("/api/seeker/profile").status_code == 401
    assert client.post("/api/seeker/login/code", json={"code": 123456}, headers=headers).status_code == 401
    assert client.post("/api/seeker/login/code", json={"code": code_in(secret, 1)}).status_code == 403       # no form token
    done = client.post("/api/seeker/login/code", json={"code": code_in(secret, 1)}, headers=headers)
    assert done.get_json()["signed_in_as"] == "seeker" and client.get("/api/seeker/profile").status_code == 200


def test_an_unreadable_secret_never_skips_the_second_step():
    who = person("seeker", "sam@people.example", totp_secret="enc:v1:broken")
    client = client_for()
    post(client, "/seeker/login", email="sam@people.example", password=PASSWORD)
    assert client.get("/dashboard/seeker").status_code == 302
    assert post(client, "/seeker/login/code", code="000000").status_code == 422 and two_step.enabled(row("seekers", who))


def test_the_command_for_somebody_who_lost_everything(emails):
    person("seeker", "sam@people.example", totp_secret="enc:v1:broken", recovery_codes=["x"])
    runner = APP.test_cli_runner()
    assert "off" in runner.invoke(args=["two-step-off", "--email", "Sam@people.example"]).output
    assert not two_step.enabled(next(r for r in FAKE.rows["seekers"] if r["email"] == "sam@people.example"))
    assert emails[-1][0] == "sam@people.example"
    assert runner.invoke(args=["two-step-off", "--email", "sam@people.example"]).exit_code == 1


def test_secrets_are_not_in_the_download_and_not_on_the_settings_page():
    who = person("seeker", "sam@people.example")
    secret, _codes = turn_on("seeker", who)
    client = client_for("seeker", who)
    text = client.get("/seeker/account/data").get_data(as_text=True) + client.get("/seeker/account").get_data(as_text=True)
    assert secret not in text and "totp" not in text and "scrypt" not in text and "recovery_codes" not in text


# -------------------------------------------------------------- email address --
@pytest.fixture
def supabase_mail(monkeypatch):
    """Records the requests for a new address. The address changes when the test opens the links (FAKE.auth.change_email)."""
    asked = []
    monkeypatch.setattr(ac, "_auth_api", lambda method, path, body, token=None: asked.append((method, path, body, token)) or {})
    return asked


def test_changing_the_email_address_from_start_to_end(supabase_mail, emails):
    who = person("seeker", "old@people.example")
    client = client_for("seeker", who)
    assert post(client, "/seeker/account/email", new_email="New@People.example", password=PASSWORD).status_code == 302
    method, path, body, token = supabase_mail[0]
    assert (method, body, token) == ("PUT", {"email": "new@people.example"}, "t") and path.startswith("user?redirect_to=")
    assert emails[-1][0] == "old@people.example" and row("seekers", who)["email"] == "old@people.example"
    assert "Waiting for" in client.get("/seeker/account").get_data(as_text=True)     # not confirmed yet
    FAKE.auth.change_email("old@people.example", "new@people.example")
    assert client.get("/seeker/login").headers["Location"] == "/seeker/account"        # where the link in the email leads
    assert client.get("/seeker/account").status_code == 302
    assert row("seekers", who)["email"] == "new@people.example" and row("seekers", who)["new_email"] is None
    assert "Waiting for" not in client.get("/seeker/account").get_data(as_text=True)


def test_a_confirmed_address_works_at_the_next_login_for_both_accounts(supabase_mail):
    seeker, boss = person("seeker", "ann@harbour.example"), owner("ann@harbour.example")
    client = client_for("seeker", seeker)
    refused = post(client, "/seeker/account/email", new_email="ann@gmail.com", password=PASSWORD)
    assert refused.status_code == 422 and not supabase_mail            # the employer account needs a company address
    post(client, "/seeker/account/email", new_email="ann.lee@harbour.example", password=PASSWORD)
    FAKE.auth.change_email("ann@harbour.example", "ann.lee@harbour.example")
    fresh = client_for()
    post(fresh, "/employer/login", email="ann.lee@harbour.example", password=PASSWORD)
    assert fresh.get("/dashboard/employer").status_code == 200
    assert {row("seekers", seeker)["email"], row("employers", boss)["email"]} == {"ann.lee@harbour.example"}


def test_nobody_gets_an_account_by_registering_the_address_it_waits_for(supabase_mail):
    victim = person("seeker", "old@people.example")
    post(client_for("seeker", victim), "/seeker/account/email", new_email="new@people.example", password=PASSWORD)
    FAKE.users["new@people.example"] = "Another-Pass-77"                # a different person, a different login
    stranger = client_for()
    page = post(stranger, "/seeker/login", email="new@people.example", password="Another-Pass-77")
    assert page.status_code == 200 and stranger.get("/dashboard/seeker").status_code == 302
    assert row("seekers", victim)["email"] == "old@people.example"


@pytest.mark.parametrize("new, password, field", [
    ("nonsense", PASSWORD, "new_email"), ("old@people.example", PASSWORD, "new_email"),
    ("taken@people.example", PASSWORD, "new_email"), ("x@mailinator.com", PASSWORD, "new_email"),
    ("new@people.example", "Wrong-Pass-11", "password"), ("new@people.example", "", "password")])
def test_a_wrong_new_address_or_password_changes_nothing(new, password, field, supabase_mail):
    who = person("seeker", "old@people.example")
    person("employer", "taken@people.example")
    answer = post(client_for("seeker", who), "/seeker/account/email", new_email=new, password=password)
    assert answer.status_code == 422 and f'id="{field}-error"' in answer.get_data(as_text=True)
    assert not supabase_mail and row("seekers", who)["new_email"] is None


def test_answers_of_supabase_are_explained(monkeypatch):
    import urllib.error
    who = person("seeker", "old@people.example")
    for status, code, text in ((422, "email_exists", "Another account"), (429, "over_email_send_rate_limit", "wait a few"),
                               (400, "email_address_invalid", "can&#39;t be used"), (500, "", "right now")):
        def refuse(*_a, status=status, code=code):
            raise urllib.error.HTTPError("u", status, "m", {}, io.BytesIO(json.dumps({"error_code": code}).encode()))
        monkeypatch.setattr(ac, "_auth_api", refuse)
        html = post(client_for("seeker", who), "/seeker/account/email", new_email="new@people.example", password=PASSWORD)
        assert text in html.get_data(as_text=True).replace("’", "&#39;"), code
    assert row("seekers", who)["new_email"] is None


# --------------------------------------------------------------------- team --
def invite(boss, email="mia@harbour.example"):
    client = client_for("employer", boss)
    post(client, "/employer/team/invite", email=email)
    html = client.get("/employer/team").get_data(as_text=True)
    link = re.search(r'data-copy-link="http://localhost([^"]+)"', html)
    return link and link[1]


def member(boss, email="mia@harbour.example"):
    link = invite(boss, email)
    assert post(client_for(), link, password=PASSWORD, password_confirm=PASSWORD).status_code == 302
    return next(r["id"] for r in FAKE.rows["employers"] if r["email"] == email)


def test_a_colleague_joins_and_works_on_the_same_jobs(monkeypatch, emails):
    monkeypatch.setenv("SMTP_HOST", "mail.example")
    boss = owner()
    job = add_job(boss)
    link = invite(boss)
    assert emails[-1][0] == "mia@harbour.example" and link in emails[-1][2] and "Harbour Works" in emails[-1][2]
    guest = client_for()
    assert "Join the team of Harbour Works" in guest.get(link).get_data(as_text=True)
    assert post(guest, link, password=PASSWORD, password_confirm="Other-Pass-11").status_code == 422
    assert post(guest, link, password=PASSWORD, password_confirm=PASSWORD).headers["Location"] == "/employer/login"
    assert guest.get(link).status_code == 404 and not FAKE.rows["company_invites"]          # a link works once
    post(guest, "/employer/login", email="mia@harbour.example", password=PASSWORD)
    page = guest.get("/dashboard/employer")
    assert page.status_code == 200 and "Harbour Works" in page.get_data(as_text=True)
    assert [j["id"] for j in guest.get("/api/employer/jobs").get_json()["jobs"]] == [job]
    assert guest.get("/api/employer/company").get_json()["email"] == "mia@harbour.example"
    assert guest.get(f"/post-job?copy={job}").status_code == 200


def test_a_colleague_cannot_do_what_belongs_to_the_owner():
    boss = owner()
    mia = member(boss)
    client = client_for("employer", mia)
    for url in ("/employer/setup", "/employer/team"):
        assert client.get(url).headers["Location"] == "/dashboard/employer", url
    post(client, "/employer/setup", **{**COMPANY, "company_name": "Stolen Name"})
    post(client, "/employer/team/invite", email="friend@harbour.example")
    post(client, f"/employer/team/{boss}/remove")
    assert FAKE.table("companies").select("*").eq("employer_id", boss).execute().data[0]["name"] == "Harbour Works"
    assert not FAKE.rows["company_invites"] and row("employers", boss)
    settings = client.get("/employer/account").get_data(as_text=True)
    assert "mia@harbour.example" in settings and "This removes your own login" in settings and 'href="/employer/setup"' not in settings
    data = client.get("/employer/account/data").get_json()
    assert data["account"]["email"] == "mia@harbour.example" and not data["companies"] and not data["jobs"]


def test_a_colleague_who_deletes_their_account_leaves_the_company_alone():
    boss = owner()
    job, mia = add_job(boss), member(boss)
    client = client_for("employer", mia)
    answer = client.post("/api/employer/delete-account", json={"confirm": "DELETE"}, headers={"X-CSRF-Token": "tok"})
    assert answer.get_json()["ok"] and "mia@harbour.example" not in FAKE.users
    assert row("employers", boss) and row("jobs", job) and not any(r["id"] == mia for r in FAKE.rows["employers"])


def test_the_owner_removes_a_colleague_and_only_from_the_own_team():
    boss, other = owner(), owner("other@quay.example", "Quay Side")
    mia = member(boss)
    signed_in = client_for("employer", mia)
    assert signed_in.get("/dashboard/employer").status_code == 200
    post(client_for("employer", other), f"/employer/team/{mia}/remove")
    assert row("employers", mia)
    post(client_for("employer", boss), f"/employer/team/{mia}/remove")
    assert signed_in.get("/dashboard/employer").status_code == 302 and "mia@harbour.example" not in FAKE.users


def test_deleting_the_company_removes_the_team_the_logins_and_the_logo():
    boss = owner()
    member(boss)
    post(client_for("employer", boss), "/employer/setup", **COMPANY, logo=(io.BytesIO(png()), "a.png"))
    invite(boss, "leo@harbour.example")
    with APP.test_request_context():
        assert job_store.delete_employer_account(boss)[0]
    assert not {"mia@harbour.example", "owner@harbour.example"} & set(FAKE.users)
    assert not FAKE.files and not FAKE.rows["company_invites"]
    assert not any(r.get("owner_id") for r in FAKE.rows["employers"])


def test_old_changed_and_withdrawn_invitations_do_not_work():
    boss, other = owner(), owner("other@quay.example", "Quay Side")
    link = invite(boss)
    number = FAKE.rows["company_invites"][0]["id"]
    assert client_for().get(link[:-3] + "abc").status_code == 404
    FAKE.rows["company_invites"][0]["created_at"] = "2026-01-01T00:00:00+00:00"
    assert client_for().get(link).status_code == 404
    link = invite(boss)                                                    # inviting again makes it new
    assert len(FAKE.rows["company_invites"]) == 1 and client_for().get(link).status_code == 200
    post(client_for("employer", other), f"/employer/team/invitations/{number}/withdraw")
    assert client_for().get(link).status_code == 200                       # another company can't withdraw it
    post(client_for("employer", boss), f"/employer/team/invitations/{number}/withdraw")
    assert client_for().get(link).status_code == 404
    assert post(client_for(), link, password=PASSWORD, password_confirm=PASSWORD).status_code == 404
    assert "mia@harbour.example" not in FAKE.users


def test_who_can_be_invited():
    boss = owner()
    owner("other@quay.example", "Quay Side")
    for wrong in ("mia@gmail.com", "nonsense", "owner@harbour.example", "other@quay.example"):
        assert invite(boss, wrong) is None, wrong
    for n in range(20):
        FAKE.table("company_invites").insert({"employer_id": boss, "email": f"p{n}@harbour.example"}).execute()
    invite(boss)
    assert len(FAKE.rows["company_invites"]) == 20


def test_somebody_who_registered_without_a_company_joins_with_that_account():
    boss = owner()
    mia = person("employer", "mia@harbour.example", onboarding_complete=False)
    link = invite(boss)
    client = client_for()
    assert "Log in and join" in client.get(link).get_data(as_text=True)
    assert post(client, link, password="Taken-Over-99", password_confirm="Taken-Over-99").status_code == 200
    assert row("employers", mia)["owner_id"] is None and FAKE.users["mia@harbour.example"] == PASSWORD
    after = post(client, "/employer/login", email="mia@harbour.example", password=PASSWORD, next=link)
    assert after.headers["Location"] == link
    assert post(client, link).headers["Location"] == "/dashboard/employer"
    assert row("employers", mia)["owner_id"] == boss and client.get("/dashboard/employer").status_code == 200


def test_a_job_seeker_joins_with_the_password_they_have():
    boss = owner()
    person("seeker", "mia@harbour.example")
    client = client_for()
    post(client, invite(boss), password="Another-Pass-77", password_confirm="Another-Pass-77")
    assert FAKE.users["mia@harbour.example"] == PASSWORD
    assert "already has a JOBFLEX password" in client.get("/employer/login").get_data(as_text=True)
    post(client, "/employer/login", email="mia@harbour.example", password=PASSWORD)
    assert client.get("/dashboard/employer").status_code == 200


def test_a_job_seeker_can_also_register_as_an_employer():
    """It ended with "try logging in", and then "this is not an employer account"."""
    person("seeker", "ann@harbour.example")
    client = client_for()
    html = post(client, "/employer/register", email="ann@harbour.example", password="Another-Pass-77", password_confirm="Another-Pass-77")
    assert "already has a JOBFLEX password" in html.get_data(as_text=True)
    post(client, "/employer/login", email="ann@harbour.example", password=PASSWORD)
    assert client.get("/dashboard/employer").headers["Location"].startswith("/employer/setup")


def test_everybody_in_the_team_hears_about_news(emails):
    import inbox
    boss = owner()
    mia, leo = member(boss), member(boss, "leo@harbour.example")
    post(client_for("employer", leo), "/employer/account/emails")            # Leo turns his emails off, not the company's
    assert row("employers", boss)["email_notifications"] is True
    emails.clear()
    with APP.test_request_context():
        inbox.notify("employer", boss, "application", "New applicant", link="/x")
    assert sorted(e[0] for e in emails) == ["mia@harbour.example", "owner@harbour.example"]
    assert client_for("employer", mia).get("/employer/notifications").get_data(as_text=True).count("New applicant") >= 1


def test_the_numbers_of_the_admin_count_companies_not_colleagues():
    boss = owner()
    before = job_store.platform_stats()["employers"]
    mia = member(boss)
    assert job_store.platform_stats()["employers"] == before
    import admin_records
    assert mia not in [c[0] for c in admin_records.employer_choices()] and boss in [c[0] for c in admin_records.employer_choices()]


def test_new_pages_say_so_before_the_migration(before_the_migration):
    boss = owner()
    client = client_for("employer", boss)
    assert client.get("/employer/team").headers["Location"] == "/dashboard/employer"
    assert client.get("/employer/account/two-step").headers["Location"] == "/employer/account"
    assert post(client, "/employer/account/email", new_email="n@harbour.example", password=PASSWORD).status_code == 302
    assert client.get("/employer/team/join/abc").status_code == 404
    fresh = client_for()
    post(fresh, "/employer/login", email="owner@harbour.example", password=PASSWORD)
    assert fresh.get("/dashboard/employer").status_code == 200
    with APP.test_request_context():
        assert job_store.delete_employer_account(boss)[0]


@pytest.mark.parametrize("url", ["/employer/team/invite", "/employer/team/5/remove", "/employer/team/invitations/1/withdraw",
                                 "/employer/account/email", "/seeker/account/email", "/seeker/account/two-step"])
def test_changes_need_a_login_and_the_form_token(url):
    role = url.split("/")[1]
    assert post(client_for(), url).headers["Location"].startswith(f"/{role}/login")
    before = json.dumps(dict(FAKE.rows.items()), sort_keys=True)
    assert client_for(role, 1).post(url, data={"email": "a@b.example"}).status_code in (302, 400, 403)
    assert json.dumps(dict(FAKE.rows.items()), sort_keys=True) == before


def test_recovery_codes_are_only_compared_as_hashes():
    codes, hashes = admin_crypto.new_recovery_codes(2)
    assert admin_crypto.check_recovery_code(hashes[0], codes[0].upper()) and not admin_crypto.check_recovery_code(hashes[0], codes[1])
    assert "recovery_codes" in account.INTERNAL


# ----------------------------------------------------- Continue with Google --
def google(monkeypatch, role, email, sub="g-1", user_id="id-x", **asked):
    """Come back from Google, with what Supabase says about the person."""
    monkeypatch.setattr(ac, "supabase_exchange_oauth_code", lambda code: {
        "id": user_id, "email": email, "user_metadata": {"full_name": "Sam Lee"},
        "identities": [{"provider": "google", "provider_id": sub}]})
    client = client_for()
    with client.session_transaction() as s:
        s.update(supabase_oauth_role=role, supabase_oauth_next="")
    return client, client.get(f"/{role}/google/callback", query_string=asked or {"code": "abc"})


@pytest.mark.parametrize("role, email", [("seeker", "sam@people.example"), ("employer", "sam@harbour.example")])
def test_google_makes_an_account_once_and_logs_in(role, email, monkeypatch):
    for _time in range(2):
        client, answer = google(monkeypatch, role, email)
        assert answer.headers["Location"] == ("/dashboard/seeker" if role == "seeker" else "/employer/setup")
        assert client.get("/api/session").get_json()["signed_in_as"] == role
    assert [r["google_sub"] for r in FAKE.rows[f"{role}s"] if r["email"] == email] == ["g-1"]


def test_google_finds_the_account_with_a_password_and_a_changed_address(monkeypatch):
    who = person("seeker", "sam@people.example", new_email="sam.lee@people.example", new_email_user="id-sam")
    google(monkeypatch, "seeker", "sam.lee@people.example", user_id="id-sam")
    assert row("seekers", who)["email"] == "sam.lee@people.example" and row("seekers", who)["google_sub"] == "g-1"
    google(monkeypatch, "seeker", "someone@people.example", sub="g-2", user_id="id-other")
    assert row("seekers", who)["google_sub"] == "g-1"


@pytest.mark.parametrize("role", ["seeker", "employer"])
def test_google_does_not_skip_the_second_step(role, monkeypatch):
    who = person(role, "sam@harbour.example", google_sub="g-1")
    secret, _codes = turn_on(role, who)
    client, answer = google(monkeypatch, role, "sam@harbour.example")
    assert answer.headers["Location"] == f"/{role}/login/code"
    assert client.get("/api/session").get_json()["signed_in_as"] is None
    post(client, f"/{role}/login/code", code=code_in(secret, 1))
    assert client.get("/api/session").get_json()["signed_in_as"] == role


@pytest.mark.parametrize("role, email, asked", [
    ("employer", "sam@gmail.com", {}), ("seeker", "x@mailinator.com", {}), ("seeker", "", {}),
    ("seeker", "sam@people.example", {"error": "access_denied"}), ("employer", "sam@harbour.example", {"code": ""})])
def test_google_logins_that_are_refused(role, email, asked, monkeypatch):
    before = len(FAKE.rows[f"{role}s"])
    client, answer = google(monkeypatch, role, email, **asked)
    assert answer.headers["Location"] == f"/{role}/login" and len(FAKE.rows[f"{role}s"]) == before
    assert client.get("/api/session").get_json()["signed_in_as"] is None
