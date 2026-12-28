"""The refund policy, the terms next to every pay button, and the company details the admin can add."""
import pytest

import billing
import price_plans
import site_content
from tests.control_helpers import admin, app_module, job, sale, stripe_on, webhook  # noqa: F401


def public(path, client=None):
    r = (client or app_module.app.test_client()).get(path)
    assert r.status_code == 200, path
    return r.get_data(as_text=True)


@pytest.fixture
def employer():
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        s["employer_id"] = 1
    return c


def test_the_policy_shows_todays_price_and_keeps_the_legal_rights():
    html, plan = public("/refund-policy"), price_plans.job_plan()
    assert f"A${price_plans.money(plan['price'])}" in html and price_plans.period(plan["days"]) in html
    assert "Nothing in this policy limits these rights." in html and "mailto:" in html and "{job" not in html
    assert "48 hours" in html
    terms = public("/terms")
    assert "without refund" not in terms and "Victoria" in terms and "New South Wales" not in terms


@pytest.mark.parametrize("price, gst", [(29, 2.64), (49.5, 4.5), (0, 0), (1290, 117.27)])
def test_gst_is_one_eleventh_of_the_price(price, gst):
    assert billing.gst_in(price) == gst


def test_an_invoice_is_a_tax_invoice_only_with_gst(admin, employer, stripe_on, fake_db):  # noqa: F811
    ad = job()
    assert webhook("checkout.session.completed", sale(ad)).status_code == 200
    path = f"/employer/billing/{next(o['id'] for o in fake_db.rows['job_orders'] if o['job_id'] == ad)}"
    html = public(path, employer)
    assert "3 Heyfield Drive, Truganina VIC 3029" in html and "3 Heyfield Drive" in public("/contact")
    assert "Tax invoice JF-" in html and "ABN 31 704 224 877" in html and "A$2.64" in html and "not a tax invoice" not in html
    admin.post("/content/contact", {**site_content.values("contact"), "gst": False})
    html = public(path, employer)
    assert "Tax invoice JF-" not in html and "GST included" not in html and "not a tax invoice" in html


def test_it_is_in_the_sitemap_and_the_admin_can_change_it(admin):  # noqa: F811
    assert "/refund-policy</loc>" in public("/sitemap.xml")
    admin.post("/content/refunds", {"subtitle": "New", "section_title": ["1. Always"], "section_body": ["Ask us."]})
    assert "Ask us." in public("/refund-policy") and "major failure" not in public("/refund-policy")
    admin.post("/content/refunds/reset")
    assert "major failure" in public("/refund-policy")


def test_company_details_are_shown_only_when_they_are_filled_in(admin):  # noqa: F811
    hidden = {**site_content.values("contact"), "abn": "", "phone": "", "address": "", "gst": False}
    admin.post("/content/contact", hidden)
    assert "ABN" not in public("/contact") and "Phone:" not in public("/contact") and "Address:" not in public("/contact")
    assert admin.post("/content/contact", {**hidden, "gst": True}, 400)["field"] == "abn"
    form = {**site_content.values("contact"), "abn": "51824753556", "phone": "03 9000 0000", "address": "1 Test St, Melbourne"}
    admin.post("/content/contact", form)
    html = public("/contact")
    assert "ABN 51 824 753 556" in html and "03 9000 0000" in html and "1 Test St" in html
    assert admin.post("/content/contact", {**form, "abn": "11111111111"}, 400)["field"] == "abn"


@pytest.mark.parametrize("path", ["/seeker/register", "/employer/register"])
def test_sign_up_names_the_terms(path):
    html = public(path)
    assert "By creating an account you agree" in html and 'href="/privacy"' in html


@pytest.mark.parametrize("path", ["/cart", "/checkout?package=standard", "/post-job", "/dashboard/employer"])
def test_every_pay_button_names_the_terms(employer, stripe_on, path):  # noqa: F811
    job()
    html = public(path, employer)
    assert "By paying you agree" in html and 'href="/refund-policy"' in html and "Apple Pay" not in html
