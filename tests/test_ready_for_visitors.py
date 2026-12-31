"""Request limits, account lock, clear error pages, error alerts, waiting emails and the automatic roll back."""
import json
import logging
import pathlib
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

import auth_common
import db
import employer_auth
import login_throttle
import monitoring
import security
import seeker_auth
from tests.conftest import FAKE, app_module

app = app_module.app
ROOT = pathlib.Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def fresh():
    security._pages["count"].clear()
    login_throttle.memory.clear()
    monitoring._errors.clear()
    monitoring._alert["sent"] = -1e9
    yield
    login_throttle.memory.clear()


def client(role=None, number=1):
    c = app.test_client()
    if role:
        with c.session_transaction() as s:
            s.update({"_csrf": "tok", "auth_at": time.time(), f"{role}_id": number})
    return c


# ------------------------------------------------------------ request limits --
def test_one_address_is_limited_on_every_page_but_not_on_files_and_checks(monkeypatch):
    monkeypatch.setenv("PAGE_RATE_LIMIT_PER_MINUTE", "4")
    monkeypatch.setattr(security.time, "time", lambda: 6000.0)          # one and the same minute
    c = client()
    assert [c.get(p).status_code for p in ("/privacy", "/api/jobs", "/terms", "/contact", "/privacy")] == [200] * 4 + [429]
    assert c.get("/api/jobs").get_json()["error"].startswith("Too many requests")
    assert [c.get(p).status_code for p in ("/healthz", "/static/css/custom.css")] == [200, 200]
    assert c.post("/stripe/webhook").status_code != 429
    assert c.get("/privacy", environ_base={"REMOTE_ADDR": "203.0.113.9"}).status_code == 200
    monkeypatch.setattr(security.time, "time", lambda: 6060.0)
    assert c.get("/privacy").status_code == 200                         # the next minute


def test_an_office_shares_an_address_so_accounts_are_counted_on_their_own(monkeypatch):
    monkeypatch.setenv("PAGE_RATE_LIMIT_PER_MINUTE", "4")
    one, other = client("seeker", 1), client("employer", 1)
    monkeypatch.setattr(security, "time", type("T", (), {"time": staticmethod(lambda: 6000.0)}))
    assert [one.get("/privacy").status_code for _ in range(3)] == [200, 200, 429]
    assert other.get("/privacy").status_code == 200 and client().get("/privacy").status_code == 200


# -------------------------------------------------------------- account lock --
@pytest.mark.parametrize("role, module, email", [("seeker", seeker_auth, "ada@people.example"),
                                                 ("employer", employer_auth, "ada@harbour.example")])
def test_guessing_from_many_addresses_locks_the_account(role, module, email, monkeypatch):
    class Wrong:
        class auth:
            @staticmethod
            def sign_in_with_password(_body):
                raise ValueError("invalid credentials")
    monkeypatch.setattr(db, "get_auth_client", lambda: Wrong)

    def guess(address, who=email):
        with app.test_request_context(environ_base={"REMOTE_ADDR": address}):
            return module.sign_in(who, "wrong-password1")[1]["form"]
    assert {guess(f"203.0.113.{n}") for n in range(auth_common.MAX_FAILED_ANYWHERE)} == {"Incorrect email or password."}
    assert guess("198.51.100.7") == auth_common.LOCKED                  # an address that never tried before
    assert guess("198.51.100.7", "x" + email) != auth_common.LOCKED      # other accounts are not locked
    with app.test_request_context():                                    # a new password opens it again
        auth_common.clear_failures(role, email, everybody=True)
    assert guess("198.51.100.8") != auth_common.LOCKED


def test_a_correct_password_does_not_reset_the_count_of_the_others():
    with app.test_request_context(environ_base={"REMOTE_ADDR": "203.0.113.5"}):
        for _ in range(4):
            auth_common.record_failure("seeker", "ada@people.example")
        auth_common.clear_failures("seeker", "ada@people.example")
        mine, everybody = auth_common._lock_keys("seeker", "ada@people.example")
    assert not login_throttle.is_locked(mine, 1) and login_throttle.is_locked(everybody, 4)


# --------------------------------------------------------------- error pages --
def test_every_error_has_a_page_with_a_next_step(monkeypatch):
    monkeypatch.setitem(app.config, "PROPAGATE_EXCEPTIONS", False)
    monkeypatch.setattr(app_module, "render_template", lambda *a, **k: 1 / 0)
    c = client()
    answers = {500: c.get("/terms"), 405: c.post("/terms"),
               403: c.post("/seeker/forgot", headers={"Sec-Fetch-Site": "cross-site"}),
               413: c.post("/seeker/login", data={"email": "x" * 17_000_000})}
    monkeypatch.setenv("PAGE_RATE_LIMIT_PER_MINUTE", "0")
    answers[429] = c.get("/terms")
    for code, answer in answers.items():
        page = answer.get_data(as_text=True)
        assert answer.status_code == code and app_module.ERROR_PAGES[code][0].replace("'", "&#39;") in page
        assert str(code) not in page.split("<main")[1] and "home page" in page and "ZeroDivisionError" not in page
    assert answers[405].headers["Allow"]


def test_redirects_and_api_errors_stay_as_they_are():
    c = client()
    assert c.post("/api/jobs").get_json()["ok"] is False
    assert c.get("/admin-nothing").status_code == 404


# -------------------------------------------------------------- error alerts --
def test_many_errors_send_one_email_without_details(monkeypatch):
    sent = []
    monkeypatch.setenv("ALERT_EMAIL", "team@jobflex.example")
    monkeypatch.setattr(auth_common, "send_email", lambda *mail: sent.append(mail))
    log = logging.getLogger("shop")
    for n in range(monitoring.ERRORS - 1):
        log.error("password=hunter2 of ada@people.example failed %s", n)
    log.warning("only a warning")
    assert not sent
    for _ in range(30):
        log.error("again")
    (to, subject, body), = sent
    assert to == "team@jobflex.example" and "10 errors" in body and "test_ready_for_visitors: 10" in body
    assert "hunter2" not in body + subject and "ada@" not in body


def test_a_few_errors_over_a_long_time_or_no_address_send_nothing(monkeypatch):
    sent, clock = [], [0.0]
    monkeypatch.setattr(auth_common, "send_email", lambda *mail: sent.append(mail))
    monkeypatch.setattr(monitoring, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
    for _ in range(20):
        monitoring._count_error("app")
    monkeypatch.setenv("ALERT_EMAIL", "team@jobflex.example")
    monitoring._errors.clear()
    for _ in range(20):
        clock[0] += monitoring.WINDOW / 8
        monitoring._count_error("app")
    assert not sent


# ------------------------------------------------------------ waiting emails --
@pytest.fixture
def mail(monkeypatch):
    """What the mail server answers, one after the other; then it takes everything."""
    box = type("Box", (), {"answers": [], "sent": []})()
    box.answers, box.sent = [], []

    def send(*email):
        answer = box.answers.pop(0) if box.answers else None
        if answer is None:
            box.sent.append(email)
        return answer
    monkeypatch.setattr(auth_common, "send_email", send)
    with app.app_context():
        yield box


def make_due():
    FAKE.table("waiting_emails").update({"next_try": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}) \
        .gte("id", 0).execute()


def test_an_email_waits_encrypted_in_the_database_and_is_sent_once(mail):
    mail.answers = [auth_common.MAIL_DOWN, auth_common.MAIL_DOWN]
    auth_common.email_with_retry("ada@people.example", "Hello", "Secret text")
    row, = FAKE.rows["waiting_emails"]
    assert "ada@" not in str(row) and "Secret" not in str(row)
    auth_common.send_waiting_emails()                                   # not due yet
    assert len(mail.answers) == 1
    make_due()
    auth_common.send_waiting_emails()                                   # still down: it stays, for later
    assert FAKE.rows["waiting_emails"][0]["tries"] == 2 and not mail.sent
    make_due()
    auth_common.send_waiting_emails()
    auth_common.send_waiting_emails()
    assert mail.sent == [("ada@people.example", "Hello", "Secret text")] and not FAKE.rows["waiting_emails"]


def test_two_servers_do_not_send_the_same_email_twice(mail, monkeypatch):
    mail.answers = [auth_common.MAIL_DOWN]
    auth_common.email_with_retry("ada@people.example", "Hello", "Text")
    make_due()
    real = db.enc.decrypt_row

    def other_server_first(table, row):
        if table == "waiting_emails":
            monkeypatch.setattr(db.enc, "decrypt_row", real)
            make_due()
            stale = [dict(row)]
            changed = FAKE.table("waiting_emails").update({"tries": 9}).eq("id", row["id"]).eq("tries", row["tries"]).execute().data
            assert stale and not changed                                # this server has moved it already
        return real(table, row)
    monkeypatch.setattr(db.enc, "decrypt_row", other_server_first)
    auth_common.send_waiting_emails()
    assert len(mail.sent) == 1


def test_an_email_is_given_up_after_the_last_try(mail):
    mail.answers = [auth_common.MAIL_DOWN] * 50
    auth_common.email_with_retry("ada@people.example", "Hello", "Text")
    for _ in range(len(auth_common.RETRY_AFTER)):
        make_due()
        auth_common.send_waiting_emails()
    assert not FAKE.rows["waiting_emails"] and len(mail.answers) == 50 - 1 - len(auth_common.RETRY_AFTER)


def test_without_the_table_nothing_breaks(mail, monkeypatch):
    FAKE.missing_tables = {"waiting_emails"}
    waits = []
    monkeypatch.setattr(auth_common.threading, "Timer", lambda seconds, work: waits.append(seconds) or type(
        "T", (), {"daemon": True, "start": lambda self: None})())
    mail.answers = [auth_common.MAIL_DOWN]
    auth_common.email_with_retry("ada@people.example", "Hello", "Text")
    auth_common.send_waiting_emails()
    assert waits == [60]


# ------------------------------------------------------ database and deployment --
def test_the_database_has_a_short_time_limit(monkeypatch):
    seen = []
    monkeypatch.setattr(db, "create_client", lambda url, key, options: seen.append(options))
    db._client_cached.__wrapped__("https://x.supabase.invalid", "key")
    http = seen[0].httpx_client
    assert isinstance(http, db.DatabaseHTTP) and http.timeout.read <= 10 and http.timeout.connect <= 5


def test_a_version_that_does_not_answer_is_rolled_back():
    file = (ROOT / ".github/workflows/ci-deploy.yml").read_text("utf8")
    check, fetch, back = (file.index(x) for x in ("name: The site answers", "name: Fetch the last version", "name: Roll back"))
    assert check < fetch < back and "previous/app.zip" in file[back:] and "actions: read" in file
    assert file.count("failure() &&") == 3 and "--status success" in file[fetch:back]


# ---------------------------------------------------------------- long lists --
def add_jobs(number, **values):
    """Copies of one live seed job."""
    seed = next(j for j in FAKE.rows["jobs"] if j["status"] == "Approved")
    top = max(j["id"] for j in FAKE.rows["jobs"])
    FAKE.rows["jobs"] += [{**seed, "id": top + n + 1, **values} for n in range(number)]
    app_module.job_store._invalidate()
    return [top + n + 1 for n in range(number)]


def first_page(html):
    return json.loads(re.search(r'"first": (\{.*\}),\s*"saved"', html)[1])


def test_the_job_page_sends_25_jobs_and_the_rest_comes_page_by_page():
    add_jobs(60, title="Beekeeper", tags=[], featured=False)
    page = first_page(client().get("/jobs?q=beekeeper").get_data(as_text=True))
    assert (page["total"], len(page["jobs"]), page["per_page"]) == (60, 25, 25)
    seen = [j["id"] for n in (1, 2, 3, 4) for j in client().get(f"/api/jobs?q=beekeeper&page={n}").get_json()["jobs"]]
    assert len(seen) == len(set(seen)) == 60
    assert client().get("/api/jobs?page=-5").get_json()["page"] == client().get("/api/jobs?page=x").get_json()["page"] == 1


def test_the_server_sorts_like_the_page_did():
    add_jobs(1, title="Assistant to the Beekeeper", salary_max=999_000)
    add_jobs(1, title="Beekeeper", salary_max=70_000)
    add_jobs(1, title="Farm Hand", tags=["Beekeeper"], salary_max=80_000)

    def titles(sort=""):
        return [j["title"] for j in client().get(f"/api/jobs?q=beekeeper&sort={sort}").get_json()["jobs"]]
    assert titles() == ["Beekeeper", "Assistant to the Beekeeper", "Farm Hand"]
    assert titles("salary") == ["Assistant to the Beekeeper", "Farm Hand", "Beekeeper"]
    days = [j["posted_days_ago"] for j in client().get("/api/jobs?sort=newest").get_json()["jobs"]]
    assert days == sorted(days)


@pytest.fixture
def busy_seeker():
    ids = add_jobs(60, title="Beekeeper")
    seeker = FAKE.rows["seekers"][0]["id"]
    FAKE.rows["applications"] = [a for a in FAKE.rows["applications"] if a["seeker_id"] != seeker]
    FAKE.rows["saved_jobs"] = [a for a in FAKE.rows["saved_jobs"] if a["seeker_id"] != seeker]
    FAKE.table("applications").insert([{"seeker_id": seeker, "job_id": j, "status": "Applied" if n else "Rejected"}
                                       for n, j in enumerate(ids)]).execute()
    FAKE.table("saved_jobs").insert([{"seeker_id": seeker, "job_id": j} for j in ids]).execute()
    return client("seeker", seeker)


def test_my_applications_and_saved_jobs_come_in_pages(busy_seeker):
    def rows(address, mark):
        return len(re.findall(mark, busy_seeker.get(address).get_data(as_text=True)))
    row = r'id="application-\d+"'
    assert [rows(f"/seeker/applications?page={n}", row) for n in (1, 2, 3, 99)] == [25, 25, 10, 10]
    assert [rows(f"/seeker/applications?q={q}", row) for q in ("beekeeper", "not selected", "zzz")] == [25, 1, 0]
    assert [rows(f"/seeker/saved?page={n}", "data-remove-saved=") for n in (1, 3)] == [25, 10]
    answer = busy_seeker.get("/api/seeker/applications?page=3").get_json()
    assert (answer["total"], answer["pages"], len(answer["applications"])) == (60, 3, 10)
    for a in [a for a in FAKE.rows["applications"]][-60::29]:              # a notification opens the right page
        assert f'id="application-{a["id"]}"' in busy_seeker.get(f"/seeker/applications?application={a['id']}").get_data(as_text=True)


def test_the_employer_dashboard_lists_25_jobs_at_a_time():
    boss = FAKE.rows["employers"][0]["id"]
    add_jobs(60, employer_id=boss)
    c = client("employer", boss)
    first, second = (len(re.findall(r'id="job-row-', c.get(f"/dashboard/employer?page={n}").get_data(as_text=True))) for n in (1, 2))
    assert (first, second) == (25, 25)


# --------------------------------------------------- empty lists, images, colours --
@pytest.fixture
def newcomer():
    """A signed-in person who has done nothing yet: newcomer(role) gives the client."""
    made = []

    def sign_in(role):
        row = {k: v for k, v in FAKE.rows[role + "s"][0].items() if k not in ("id", "auth_user_id")}
        row = FAKE.table(role + "s").insert({**row, "email": "newcomer@empty.test", "is_demo": False}).execute().data[0]
        made.append((role + "s", row["id"]))
        return client(role, row["id"])
    yield sign_in
    for table, number in made:
        FAKE.rows[table][:] = [r for r in FAKE.rows[table] if r["id"] != number]


@pytest.mark.parametrize("role, path, text, button", [
    ("seeker", "/dashboard/seeker", "status will be tracked here", "Find a job to apply for"),
    ("seeker", "/seeker/saved", "No saved roles yet", "Discover Jobs"),
    ("seeker", "/seeker/applications", "applied to any jobs yet", "Discover jobs"),
    ("employer", "/applicants", "No applicants yet", "Find people to invite"),
    ("employer", "/dashboard/employer", "No applicants yet", "Find people to invite"),
    ("employer", "/employer/notifications", "Nothing new", "Post a job"),
])
def test_an_empty_list_says_what_belongs_there_and_has_a_button(newcomer, role, path, text, button):
    html = newcomer(role).get(path).get_data(as_text=True)
    after = html[html.index(text):]
    assert re.search(r"<(a|button)[^>]*>\s*(<i [^>]*></i>)?\s*" + re.escape(button), after[:900]), path


def test_no_light_box_under_the_light_text():
    for page in (ROOT / "templates").rglob("*.html"):
        assert not re.search(r"bg-white/[5-9]0", page.read_text("utf8")), page.name


def test_every_image_keeps_its_place_and_the_logos_are_small():
    for page in (ROOT / "templates").rglob("*.html"):
        for tag in re.findall(r"<img [^>]*url_for\([^>]*>", page.read_text("utf8")):
            assert "width=" in tag and "height=" in tag, f"{page.name}: {tag[:90]}"
    assert all((ROOT / "static/images" / name).stat().st_size < 35_000 for name in ("jobflex-logo.webp", "jobflex-logo-horizontal.webp"))
