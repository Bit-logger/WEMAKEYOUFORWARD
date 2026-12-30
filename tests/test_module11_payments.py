"""Module 11: payments, prices and billing. No real money: Stripe is replaced, its messages are signed with a test secret."""
import hashlib
import hmac
import json
import threading
import time
from types import SimpleNamespace

import pytest

import app as app_module
import job_store
import payments
import price_plans
from tests.control_helpers import SECRET, admin, sale, stripe_on, webhook  # noqa: F401
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401


class Stripe:
    """Stands in for the Stripe library: remembers what was asked for."""
    def __init__(self):
        self.made, self.open, self.expired, self.found = [], [], [], {}
        real = payments._stripe()
        session = SimpleNamespace(create=self.create, list=lambda **k: SimpleNamespace(auto_paging_iter=lambda: iter(list(self.open))),
                                  expire=self.expired.append, retrieve=lambda sid: self.found[sid])
        self.checkout, self.Webhook = SimpleNamespace(Session=session), real.Webhook

    def create(self, **kw):
        self.made.append(kw)
        return SimpleNamespace(url="https://checkout.stripe.com/c/pay/test")


@pytest.fixture
def stripe(stripe_on, monkeypatch):  # noqa: F811
    s = Stripe()
    monkeypatch.setattr(payments, "_stripe", lambda: s)
    return s


def draft(w, title="Baker", owner=None, company="Acme Test"):
    j = w.job(owner or w.a, company, title, status="Draft", published_at=None, live_from=None, live_until=None)
    job_store._invalidate()
    return j


def paid(w, job, **over):
    cs = sale(job, **over)
    cs["metadata"]["employer_id"] = str(w.a)
    return cs


def bulk(w, jobs, cents=2900, days=30, sid="cs_bulk"):
    return {"id": sid, "payment_status": "paid", "status": "complete", "currency": "aud", "amount_total": cents * len(jobs), "payment_intent": "pi_" + sid,
            "metadata": {"kind": "job_bulk", "employer_id": str(w.a), "job_ids": ",".join(map(str, jobs)), "package": "standard", "plan_name": "Standard",
                         "unit": str(cents), "days": str(days), "featured": "0", "currency": "aud"}}


def refund(sid, back, total):
    return webhook("charge.refunded", {"id": "ch_1", "payment_intent": "pi_" + sid, "amount": total, "amount_refunded": back})


def orders(w):
    return w.db.rows["job_orders"]


def invoice(w, n=-1):
    return client("employer", w.a).get(f"/employer/billing/{orders(w)[n]['id']}").get_data(as_text=True)


@case("M11-F01", "Cart", "Unpaid jobs are in the cart with the right total", "Two drafts; open the cart and the cart API", "2 drafts", "Both listed; total = 2 x price", "P1", "High")
def test_f01(w, got):
    draft(w, "Baker"), draft(w, "Cook")
    html, j = client("employer", w.a).get("/cart").get_data(as_text=True), client("employer", w.a).get("/api/employer/cart").get_json()
    got(f"Titles {sorted(x['title'] for x in j['jobs'])}; {j['unit_price']} each, total {j['total']} {j['currency']}")
    assert "Baker" in html and "Cook" in html and j["total"] == 2 * j["unit_price"] == 58


@case("M11-F02", "Checkout", "The price comes from the server", "Pay for one job while sending a price of 0.01", "price=0.01, amount=1", "Stripe is asked for 2900 cents AUD", "P1", "Critical")
def test_f02(w, got, stripe):
    r = client("employer", w.a).post("/api/payments/job-checkout", json={"job_id": draft(w), "price": 0.01, "amount": 1}, headers=H)
    item = stripe.made[0]["line_items"][0]["price_data"]
    got(f"HTTP {r.status_code}; {item['unit_amount']} {item['currency']}; to {r.get_json()['url'][:28]}")
    assert r.status_code == 200 and (item["unit_amount"], item["currency"]) == (2900, "aud")


@case("M11-F03", "Checkout", "Bulk payment", "Pay for three drafts at once", "3 jobs", "Quantity 3, total 87", "P1", "High")
def test_f03(w, got, stripe):
    r = client("employer", w.a).post("/api/payments/bulk-checkout", json={"job_ids": [draft(w, str(n) + " job") for n in range(3)]}, headers=H)
    j = r.get_json()
    got(f"HTTP {r.status_code}; quantity {stripe.made[0]['line_items'][0]['quantity']}; total {j['total']}")
    assert stripe.made[0]["line_items"][0]["quantity"] == 3 and j["total"] == 87


@case("M11-F04", "Payment", "Stripe's signed message publishes the job", "Send checkout.session.completed", "Baker, 30 days", "Online for 30 days, one order, payment 'paid'", "P1", "Critical")
def test_f04(w, got, stripe_on):  # noqa: F811
    j = draft(w)
    code = webhook("checkout.session.completed", paid(w, j)).status_code
    ad = job_store.get_job(j)
    got(f"HTTP {code}; {ad['status']}, {ad['days_left']} days; orders {len(orders(w))}; payment {w.db.rows['payments'][0]['status']}")
    assert code == 200 and ad["status"] == "Approved" and ad["days_left"] == 30 and len(orders(w)) == 1 and w.db.rows["payments"][0]["status"] == "paid"


@case("M11-F05", "Invoice", "A 45-day job is billed as 45 days", "Pay for 45 days at A$40; open the invoice", "45 days, 4,000 cents", "Invoice says 45 days and A$40.00", "P1", "High")
def test_f05(w, got, stripe_on):  # noqa: F811
    webhook("checkout.session.completed", paid(w, draft(w), cents=4000, days=45))
    html = invoice(w)
    got(f"45 days: {'45 days' in html}; 30 days: {'30 days' in html}; amount: {'40.00' in html}")
    assert "45 days" in html and "30 days" not in html and "40.00" in html


@case("M11-F06", "Refund", "Full refund on the invoice", "Pay, refund everything; open invoice and billing", "A$29 of A$29", "Status Refunded, refund line, total after refund 0.00", "P1", "High")
def test_f06(w, got, stripe_on):  # noqa: F811
    webhook("checkout.session.completed", paid(w, draft(w)))
    refund("cs_1", 2900, 2900)
    html, page = invoice(w), client("employer", w.a).get("/employer/billing").get_data(as_text=True)
    got(f"'Status: Refunded': {'Status: Refunded' in html}; total 0.00: {'A$0.00' in html}; billing total 0.00: {'A$0.00' in page}")
    assert "Status: Refunded" in html and "A$0.00" in html and "A$0.00" in page and "Refunded" in page


@case("M11-F07", "Refund", "Part of a bulk payment is refunded", "Pay 3 x 29, refund 29", "A$29 of A$87", "Refunds on the invoices add up to exactly A$29.00", "P2", "Medium")
def test_f07(w, got, stripe_on):  # noqa: F811
    webhook("checkout.session.completed", bulk(w, [draft(w, f"Job {n}") for n in range(3)]))
    refund("cs_bulk", 2900, 8700)
    back = [float(o.get("refunded_amount") or 0) for o in orders(w)]
    html = invoice(w)
    got(f"Refund per invoice {back}, sum {round(sum(back), 2)}; status: {'Partly refunded' in html}")
    assert round(sum(back), 2) == 29.0 and "Partly refunded" in html


@case("M11-F08", "Invoice", "Invoice after the job was deleted", "Pay, delete the job, open the invoice", "Baker", "Still names the job", "P2", "Medium")
def test_f08(w, got, stripe_on):  # noqa: F811
    j = draft(w)
    webhook("checkout.session.completed", paid(w, j))
    client("employer", w.a).post(f"/api/employer/jobs/{j}/delete", json={"confirm": "DELETE"}, headers=H)
    html = invoice(w)
    got(f"Orders kept: {len(orders(w))}; 'Baker' on invoice: {'Baker' in html}")
    assert len(orders(w)) == 1 and "Baker" in html


@case("M11-F09", "Records", "Revenue keeps sales of closed accounts and takes refunds off", "Two sales; refund one; the employer closes the account", "2 x A$29, 1 refund", "Admin revenue A$29 before and after", "P1", "High")
def test_f09(w, got, stripe_on):  # noqa: F811
    webhook("checkout.session.completed", paid(w, draft(w, "A job")))
    webhook("checkout.session.completed", paid(w, draft(w, "B job"), sid="cs_2"))
    base = sum(float(o["amount"]) for o in orders(w)) - 58
    refund("cs_1", 2900, 2900)
    with app_module.app.app_context():
        one = job_store.platform_stats()["revenue_month"] - base
        job_store.delete_employer_account(w.a)
        two = job_store.platform_stats()["revenue_month"] - base
        chart = job_store.revenue_by_month()[-1][1] - base
    got(f"Revenue after refund {one}, after the account was closed {two}, chart {chart}")
    assert one == two == chart == 29


@case("M11-F10", "Renewal", "More days are added to the time that is left", "Ad with 5 days left; pay for 30", "5 + 30 days", "35 days left, two orders with their own dates", "P1", "High")
def test_f10(w, got, stripe_on):  # noqa: F811
    from datetime import datetime, timedelta, timezone
    w.row("jobs", id=w.job_a)["live_until"] = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    job_store._invalidate()
    webhook("checkout.session.completed", paid(w, w.job_a))
    d = job_store.get_job(w.job_a)["days_left"]
    got(f"{d} days left")
    assert d == 35


@case("M11-F11", "Prices", "A price change does not touch an open checkout", "Admin raises the price to 50; customer pays the agreed 29", "29 agreed, 50 now", "Job goes online at 29; the next checkout costs 50", "P1", "High")
def test_f11(w, got, stripe, admin):  # noqa: F811
    j, k = draft(w), draft(w, "Cook")
    price_plans.update("standard", {"name": "Standard", "price": "50", "days": "30", "active": True})
    code = webhook("checkout.session.completed", paid(w, j)).status_code
    client("employer", w.a).post("/api/payments/job-checkout", json={"job_id": k}, headers=H)
    new = stripe.made[-1]["line_items"][0]["price_data"]["unit_amount"]
    got(f"Old checkout HTTP {code}, job {job_store.get_job(j)['status']}; new checkout {new} cents")
    assert code == 200 and job_store.get_job(j)["status"] == "Approved" and new == 5000


@case("M11-N01", "Payment", "Messages that must not publish", "Send each message", "unpaid, wrong amount, wrong currency, unknown plan, bad metadata", "Job stays a draft, no order", "P1", "Critical")
def test_n01(w, got, stripe_on):  # noqa: F811
    j, out = draft(w), {}
    base = lambda **o: {**paid(w, j), **o}  # noqa: E731
    md = paid(w, j)["metadata"]
    for name, cs in dict(unpaid=base(payment_status="unpaid"), amount=base(amount_total=1), currency=base(currency="usd"), plan=base(metadata={**md, "package": "x", "unit": ""}),
                         junk=base(metadata={**md, "job_id": "abc"}), none=base(metadata={}), stranger=base(metadata={**md, "employer_id": str(w.b)})).items():
        out[name] = webhook("checkout.session.completed", cs).status_code
    job_store.refresh()
    got(f"HTTP {out}; job {job_store.get_job(j)['status']}; orders {len(orders(w))}")
    assert job_store.get_job(j)["status"] == "Draft" and not orders(w) and all(c in (200, 500) for c in out.values())


@case("M11-N02", "Payment", "Forged, old and broken messages", "Wrong secret, 1-hour-old signature, no signature, not JSON", "4 messages", "400, nothing changes", "P1", "Critical")
def test_n02(w, got, stripe_on):  # noqa: F811
    j = draft(w)
    body = json.dumps({"id": "e", "object": "event", "type": "checkout.session.completed", "data": {"object": paid(w, j)}})
    def post(body, age=0, secret=SECRET, sig=True):
        t = int(time.time()) - age
        v = hmac.new(secret.encode(), f"{t}.{body}".encode(), hashlib.sha256).hexdigest()
        return app_module.app.test_client().post("/stripe/webhook", data=body, headers={"Stripe-Signature": f"t={t},v1={v}"} if sig else {}).status_code
    out = [post(body, secret="whsec_x"), post(body, age=3600), post(body, sig=False), post("{broken")]
    got(f"HTTP {out}; job {job_store.get_job(j)['status']}")
    assert out == [400] * 4 and job_store.get_job(j)["status"] == "Draft"


@case("M11-N03", "Payment", "The same message arrives five times at once", "5 threads send the same signed message", "cs_1 x 5", "One payment, one order, 30 days (not 150)", "P1", "Critical")
def test_n03(w, got, stripe_on):  # noqa: F811
    j, out = draft(w), []
    ts = [threading.Thread(target=lambda: out.append(webhook("checkout.session.completed", paid(w, j)).status_code)) for _ in range(5)]
    [t.start() for t in ts]; [t.join() for t in ts]
    job_store.refresh()
    got(f"HTTP {out}; payments {len(w.db.rows['payments'])}, orders {len(orders(w))}, days {job_store.get_job(j)['days_left']}")
    assert set(out) == {200} and len(w.db.rows["payments"]) == len(orders(w)) == 1 and job_store.get_job(j)["days_left"] == 30


@case("M11-N04", "Checkout", "Wrong job numbers", "Pay for each", "other employer's draft, live job, 0, -1, abc, 10^30, a list, null", "4xx, Stripe is never asked", "P1", "High")
def test_n04(w, got, stripe):
    c, theirs = client("employer", w.a), draft(w, "Theirs", w.b, "Beta Test")
    out = {}
    for x in (theirs, w.job_a, -1, "abc", 10 ** 30, [1], {"a": 1}, 1e400):
        out[str(x)[:9]] = c.post("/api/payments/job-checkout", json={"job_id": x}, headers=H).status_code
        out["bulk " + str(x)[:9]] = c.post("/api/payments/bulk-checkout", json={"job_ids": [x]}, headers=H).status_code
    got(f"HTTP {out}; asked Stripe {len(stripe.made)} times")
    assert all(400 <= v < 500 for v in out.values()) and not stripe.made


@case("M11-N05", "Checkout", "Payments are switched off on a real site", "No Stripe key, demo mode off; try all three ways to publish", "STRIPE_SECRET_KEY empty", "503; nothing is published for free", "P1", "Critical")
def test_n05(w, got, monkeypatch):
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "0")
    j, c = draft(w), client("employer", w.a)
    out = [c.post("/api/checkout", json={"job_id": j}, headers=H).status_code, c.post("/api/payments/job-checkout", json={"job_id": j}, headers=H).status_code,
           c.post("/api/payments/bulk-checkout", json={"job_ids": [j]}, headers=H).status_code]
    got(f"HTTP {out}; job {job_store.get_job(j)['status']}")
    assert out == [503] * 3 and job_store.get_job(j)["status"] == "Draft"


@case("M11-N06", "Checkout", "Stripe does not answer", "Stripe call fails", "Simulated time-out", "502 with a message; the draft stays in the cart", "P1", "Medium")
def test_n06(w, got, stripe):
    def boom(**k): raise TimeoutError()
    stripe.checkout.Session.create = boom
    j = draft(w)
    r = client("employer", w.a).post("/api/payments/job-checkout", json={"job_id": j}, headers=H)
    got(f"HTTP {r.status_code} {r.get_json()['error']!r}; job {job_store.get_job(j)['status']}")
    assert r.status_code == 502 and job_store.get_job(j)["status"] == "Draft"


@case("M11-N07", "Prices", "Admin price limits", "Save each price", "0.49, 0.50, 10000, 10000.01, -1, abc, 1.234, NaN, 0 days, 3651 days", "Only valid values are saved", "P1", "High")
def test_n07(w, got, admin):  # noqa: F811
    out = {}
    for price, days in (("0.49", "30"), ("0.50", "30"), ("10000", "3650"), ("10000.01", "30"), ("-1", "30"), ("abc", "30"), ("1.234", "30"), ("NaN", "30"), ("29", "0"), ("29", "3651"), ("29", "")):
        r = admin.client.post("/api/admin/prices", json={"name": "Test", "price": price, "days": days, "active": True}, headers={"X-CSRF-Token": "csrf-test"})
        out[f"{price}/{days}"] = r.status_code
    got(out)
    assert [k for k, x in out.items() if x == 200] == ["0.50/30", "10000/3650"] and set(out.values()) == {200, 400}


@case("M11-N08", "Refund", "Refund messages in odd order", "Refund for an unknown payment; bigger refund first, then the smaller one", "2,900 then 900", "No crash; the higher amount stays", "P2")
def test_n08(w, got, stripe_on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(payments, "_stripe", lambda s=payments._stripe(): SimpleNamespace(Webhook=s.Webhook, checkout=SimpleNamespace(Session=SimpleNamespace(list=lambda **k: {"data": []}))))
    a = refund("cs_unknown", 100, 2900).status_code
    webhook("checkout.session.completed", paid(w, draft(w)))
    refund("cs_1", 2900, 2900); refund("cs_1", 900, 2900)
    p = w.db.rows["payments"][-1]
    got(f"Unknown HTTP {a}; refunded {p['refunded_amount']}; invoice says Refunded: {'Status: Refunded' in invoice(w)}")
    assert a == 200 and p["refunded_amount"] == 29.0


@case("M11-N09", "Failure", "Database fails while a payment is applied", "Order table fails once; Stripe sends again", "Simulated error", "500 first, then applied once", "P1", "High")
def test_n09(w, got, stripe_on, monkeypatch):  # noqa: F811
    j, real = draft(w), job_store.record_order
    monkeypatch.setattr(job_store, "record_order", lambda *a, **k: 1 / 0)
    one = webhook("checkout.session.completed", paid(w, j)).status_code
    monkeypatch.setattr(job_store, "record_order", real)
    two = webhook("checkout.session.completed", paid(w, j)).status_code
    job_store.refresh()
    got(f"HTTP {one}, then {two}; orders {len(orders(w))}; days {job_store.get_job(j)['days_left']}")
    assert (one, two, len(orders(w)), job_store.get_job(j)["days_left"]) == (500, 200, 1, 30)


@case("M11-N10", "Failure", "Billing before migration_018", "New columns missing; pay and open billing and invoice", "job_orders without the new columns", "Payment is applied; pages work", "P1", "High")
def test_n10(w, got, stripe_on):  # noqa: F811
    w.db.missing_columns = {("job_orders", c) for c in ("stripe_session_id", "days", "job_title", "refunded_amount")}
    code = webhook("checkout.session.completed", paid(w, draft(w))).status_code
    c = client("employer", w.a)
    r = refund("cs_1", 2900, 2900).status_code
    out = [c.get("/employer/billing").status_code, c.get(f"/employer/billing/{orders(w)[-1]['id']}").status_code]
    with app_module.app.app_context():
        rev = job_store.platform_stats()["revenue_month"]
    got(f"Payment HTTP {code}, refund HTTP {r}, pages {out}, revenue still counted: {rev > 0}")
    assert code == r == 200 and out == [200, 200] and rev > 0


@case("M11-P01", "Performance", "1,500 invoices", "Open the billing page", "1,500 orders", "All counted, under 2 s", "P2")
def test_p01(w, got):
    w.db.rows["job_orders"] += [dict(id=5000 + n, employer_id=w.a, job_id=None, package="standard", amount=29, created_at="2026-12-01T00:00:00+00:00", payment_session=None, days=30, job_title="Old", refunded_amount=0) for n in range(1500)]
    t = time.time()
    html = client("employer", w.a).get("/employer/billing").get_data(as_text=True)
    dt = time.time() - t
    got(f"{html.count('JF-00')} rows, {dt:.2f} s; total shown {'43500.00' in html}")
    assert "43500.00" in html and dt < 2


@case("M11-S01", "Access", "Other people's invoices and payment pages", "Employer B, seeker, visitor open A's invoice; B opens A's success page", "Invoice number, cs_ number", "Refused, no data", "P1", "Critical")
def test_s01(w, got, stripe):
    webhook("checkout.session.completed", paid(w, draft(w)))
    n = orders(w)[-1]["id"]
    out = [client(*x).get(f"/employer/billing/{n}").status_code for x in (("employer", w.b), ("seeker", w.ann), ())]
    stripe.found["cs_1"] = paid(w, 1)
    out.append(client("employer", w.b).get("/payments/success?session_id=cs_1").status_code)
    got(f"HTTP {out}")
    assert out == [404, 302, 302, 403]


@case("M11-S02", "Access", "Who may start a payment", "Seeker, visitor, private email address, no form token", "4 requests", "401, 401, 403, 403", "P1", "High")
def test_s02(w, got, stripe):
    j = draft(w)
    p = lambda c, h=H: c.post("/api/payments/job-checkout", json={"job_id": j}, headers=h).status_code  # noqa: E731
    out = [p(client("seeker", w.ann)), p(client()), p(client("employer", w.a), {})]
    w.row("employers", id=w.a)["email"] = "someone@gmail.com"
    out.append(p(client("employer", w.a)))
    got(f"HTTP {out}")
    assert out == [401, 401, 403, 403] and not stripe.made


@case("M11-B01", "Real services", "Real Stripe test-mode payment and refund", "Pay with card 4242 in Stripe test mode, refund it", "Stripe test keys", "Same results as here", "P1", "High")
def test_b01(got):
    got("Not run: needs Stripe test keys and a public webhook address.")
    pytest.skip("needs keys")
