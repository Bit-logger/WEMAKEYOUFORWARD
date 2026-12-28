"""Going live with Stripe: dead payment pages, payments whose webhook never came, and a webhook that is not set up."""
import pytest

import app as app_module
import job_store
import payments
from tests.control_helpers import job, stripe_on, webhook  # noqa: F401

SITE = "https://jobs.test"
OWNER = {"id": 1, "email": "owner@bread.test"}


class Stripe:
    """The parts of Stripe's API that payments.py calls."""
    def __init__(self, sessions=(), endpoints=(), refunded=0):
        self.sessions, self.endpoints, self.refunded = list(sessions), list(endpoints), refunded
        self.asked, self.keys, self.expired = [], [], []
        self.checkout = type("C", (), {"Session": self})
        self.WebhookEndpoint = type("W", (), {"list": lambda **k: self._page(self.endpoints)})
        self.PaymentIntent = type("P", (), {"retrieve": lambda pi, **k: {"id": pi, "latest_charge": {"amount_refunded": self.refunded}}})

    @staticmethod
    def _page(rows):
        return type("L", (), {"auto_paging_iter": lambda _: iter(rows)})()

    def list(self, **query):
        self.asked.append(query)
        return self._page(self.sessions)

    def expire(self, sid):
        self.expired.append(sid)

    def create(self, **values):
        self.keys.append(values["idempotency_key"])
        return type("S", (), {"url": "https://pay.test/new"})()


@pytest.fixture
def ask(monkeypatch, stripe_on, fake_db):  # noqa: F811
    """ask(stripe, job_id) -> the address the employer is sent to."""
    def run(stripe, job_id):
        monkeypatch.setattr(payments, "_stripe", lambda: stripe)
        with app_module.app.test_request_context("/"):
            pkg = payments.package()
            return payments._payment_page(OWNER, [job_id], pkg, lambda closed: payments.create_job_session(OWNER, job_id, pkg, closed))
    return run


def page(sid, job_id, **over):
    terms = payments._terms(payments.KIND_JOB, payments.package(), "aud", employer_id=1, job_id=job_id)
    return {"id": sid, "status": "open", "payment_status": "unpaid", "url": f"https://pay.test/{sid}", "metadata": terms,
            "currency": "aud", "amount_total": 2900, "payment_intent": f"pi_{sid}", **over}


def test_an_expired_page_is_not_handed_out_again(ask):
    ad = job()
    first, again = Stripe(), Stripe([page("cs_old", ad, status="expired")])
    assert ask(first, ad) == ask(again, ad) == "https://pay.test/new"
    assert first.keys != again.keys                 # the same key would make Stripe repeat the address of the dead page
    assert again.expired == []                      # Stripe refuses to close a closed page


def test_only_this_customers_pages_are_read(ask):
    stripe = Stripe()
    ask(stripe, job())
    assert [q["customer_details"] for q in stripe.asked] == [{"email": OWNER["email"]}]


def test_a_payment_without_a_webhook_is_applied_instead_of_charged_again(ask, fake_db):
    ad = job()
    stripe = Stripe([page("cs_paid", ad, status="complete", payment_status="paid")])
    assert ask(stripe, ad) == "/dashboard/employer" and stripe.keys == []
    assert job_store.is_live(job_store.get_job(ad))
    assert [o["job_id"] for o in fake_db.rows["job_orders"] if o["job_id"] == ad] == [ad]
    assert ask(stripe, ad) == "https://pay.test/new"        # already applied: more time can be bought


def test_a_refunded_payment_does_not_publish_a_job(ask):
    ad = job()
    assert ask(Stripe([page("cs_back", ad, status="complete", payment_status="paid")], refunded=2900), ad) == "https://pay.test/new"
    assert not job_store.is_live(job_store.get_job(ad))


def test_an_earlier_payment_that_cannot_be_applied_is_not_charged_again(ask):
    ad = job()
    stripe = Stripe([page("cs_odd", ad, status="complete", payment_status="paid", amount_total=1)])
    with pytest.raises(payments.NotApplied):
        ask(stripe, ad)
    assert stripe.keys == []


@pytest.mark.parametrize("endpoints, text", [
    ([], "no active webhook"),
    ([{"url": SITE + "/stripe/webhook", "status": "disabled", "enabled_events": ["*"]}], "no active webhook"),
    ([{"url": SITE + "/stripe/webhook", "status": "enabled", "enabled_events": list(payments.WEBHOOK_EVENTS[:5])}],
     "charge.dispute.created, charge.dispute.closed"),
    ([{"url": SITE + "/stripe/webhook", "status": "enabled", "enabled_events": ["*"]}], None),
    ([{"url": SITE + "/stripe/webhook", "status": "enabled", "enabled_events": list(payments.WEBHOOK_EVENTS)}], None)])
def test_the_webhook_is_read_from_stripe(monkeypatch, stripe_on, endpoints, text):  # noqa: F811
    monkeypatch.setattr(payments, "_stripe", lambda: Stripe(endpoints=endpoints))
    problem = payments.webhook_problem(SITE)
    assert (problem is None) == (text is None) and (text or "") in (problem or "")


def test_a_message_signed_with_another_secret_is_refused_and_logged(stripe_on, caplog):  # noqa: F811
    assert webhook("checkout.session.completed", {}, secret="whsec_other_mode").status_code == 400
    assert "STRIPE_WEBHOOK_SECRET belongs to another webhook" in caplog.text


def test_stripe_cannot_block_a_request_for_minutes(stripe_on):  # noqa: F811
    client = payments._stripe().default_http_client
    assert client._timeout == payments.STRIPE_TIMEOUT and payments._stripe().default_http_client is client
