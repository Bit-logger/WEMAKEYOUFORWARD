"""The launch check on the admin's Services page, the test email, and emails that are tried again."""
import pathlib
import smtplib

import httpx
import pytest

import app as app_module
import auth_common
import launch_check
import payments
import security
from tests import conftest
from tests.control_helpers import BASE, admin  # noqa: F401

LIVE = {"STRIPE_SECRET_KEY": "sk_live_unit", "STRIPE_WEBHOOK_SECRET": "whsec_unit", "SMTP_HOST": "mail.test", "SMTP_USER": "u-secret",
        "SMTP_PASSWORD": "p-secret", "PUBLIC_BASE_URL": "https://jobs.test", "SEARCH_INDEXING": "1", "JOBFLEX_DEMO_MODE": "0",
        "APPLICATIONINSIGHTS_CONNECTION_STRING": "c-secret", "GROQ_API_KEY": "g-secret"}


def state(name):
    with app_module.app.test_request_context("/"):
        return next(r for r in launch_check.rows() if r["name"] == name)


@pytest.fixture(autouse=True)
def webhook_in_stripe(monkeypatch):
    """Stripe itself is not asked here; see test_stripe_live_readiness.py."""
    monkeypatch.setattr(payments, "webhook_problem", lambda base: None)


def test_a_webhook_problem_is_shown(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_unit")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_unit")
    assert state("Payment messages from Stripe")["state"] == launch_check.DONE
    monkeypatch.setattr(payments, "webhook_problem", lambda base: "Stripe has no active webhook")
    row = state("Payment messages from Stripe")
    assert row["state"] == launch_check.TODO and row["text"] == "Stripe has no active webhook"


@pytest.fixture
def no_payments(fake_db):
    fake_db.rows["payments"][:] = []


def test_a_test_site_sees_what_is_missing(admin, monkeypatch, no_payments):
    for name in LIVE:
        monkeypatch.delenv(name, raising=False)
    assert "STRIPE_SECRET_KEY is not set" in state("Real payments")["text"]
    assert "SMTP_HOST, SMTP_USER, SMTP_PASSWORD" in state("Emails")["text"]
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_unit")
    assert "test mode" in state("Real payments")["text"]
    html = admin.page("/services")
    assert "still needed" in html and "SEARCH_INDEXING" in html and "Send me a test email" in html


def test_a_finished_site_is_all_done_and_shows_no_values(admin, monkeypatch, no_payments):
    for name, value in LIVE.items():
        monkeypatch.setenv(name, value)
    html = admin.client.get(BASE + "/services", environ_overrides={"REMOTE_ADDR": "173.245.48.5"}).get_data(as_text=True)
    assert "Everything the website can check is done." in html and "Visitors come through Cloudflare." in html
    assert not any(value in html for value in LIVE.values() if len(value) > 1)


def test_payments_with_test_cards_are_counted(fake_db, no_payments):
    assert state("Test payments in the lists")["state"] == launch_check.DONE
    for sid in ("cs_test_1", "cs_live_1"):
        fake_db.table("payments").insert({"stripe_session_id": sid, "kind": "job_package", "amount": 29, "status": "paid"}).execute()
    assert state("Test payments in the lists")["text"].startswith("1 payment with")


def test_a_missing_database_file_is_named_and_an_outage_is_not_missing(admin, monkeypatch, no_payments):
    assert state("Database files")["state"] == launch_check.DONE
    real = launch_check.get_db

    class Without:
        def table(self, name):
            if name == "messages":
                raise type("Missing", (Exception,), {"code": "PGRST205"})()
            return real().table(name)
    monkeypatch.setattr(launch_check, "get_db", Without)
    assert "migration_008_messages_alerts" in state("Database files")["text"]

    def down():
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(launch_check, "get_db", down)
    admin.page("/services", 503)


# ------------------------------------------------------------- email --
@pytest.fixture
def mail(monkeypatch):
    """A mail server that answers with the errors in `mail.errors`, one after the other, and then works."""
    class Server:
        errors, sent = [], []

        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def starttls(self, **_):
            pass

        def login(self, *_):
            pass

        def send_message(self, msg):
            if Server.errors:
                raise Server.errors.pop(0)
            Server.sent.append(msg)
    monkeypatch.setenv("SMTP_HOST", "mail.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setattr(smtplib, "SMTP", Server)
    return Server


@pytest.mark.parametrize("error, said", [
    (None, None), (OSError("down"), "did not answer"), (smtplib.SMTPAuthenticationError(535, b"no"), "user name or password"),
    (smtplib.SMTPRecipientsRefused({"x": (550, b"no")}), "refused this email")])
def test_the_test_email_goes_to_the_admin_and_says_what_is_wrong(admin, monkeypatch, mail, error, said):
    monkeypatch.setattr(security, "too_often", lambda *a, **k: False)
    mail.errors[:] = [error] if error else []
    answer = admin.post("/services/test-email", {"to": "stranger@example.test"}, status=400 if said else 200)
    if said:
        assert said in answer["error"] and not mail.sent
    else:
        assert mail.sent.pop()["To"] == "boss@jobflex.test"


@pytest.mark.parametrize("errors, tries", [
    ([OSError("down"), smtplib.SMTPDataError(451, b"later")], 3), ([OSError("down")] * 5, 3),
    ([smtplib.SMTPAuthenticationError(535, b"no")], 1)])
def test_an_email_is_tried_again_only_when_that_can_help(monkeypatch, mail, errors, tries):
    waits = []

    class Timer:                                            # runs at once instead of after minutes
        def __init__(self, seconds, work):
            waits.append(seconds)
            self.start = work
    mail.errors[:], mail.sent[:] = list(errors), []
    conftest.FAKE.missing_tables = {"waiting_emails"}       # migration_016 has not been run
    monkeypatch.setattr(auth_common.threading, "Timer", Timer)
    monkeypatch.setattr(auth_common, "in_background", lambda work, *args: work(*args))
    with app_module.app.app_context():
        auth_common.in_background(auth_common.email_with_retry, "ada@example.test", "Hello", "Body")
    assert waits == [60, 900][:tries - 1]
    assert len(mail.sent) == (1 if len(errors) < tries else 0)


def test_the_site_is_checked_every_quarter_of_an_hour():
    file = (pathlib.Path(__file__).parent.parent / ".github/workflows/site-check.yml").read_text("utf8")
    assert "schedule:" in file and "permissions: {}" in file and "/readyz" in file
