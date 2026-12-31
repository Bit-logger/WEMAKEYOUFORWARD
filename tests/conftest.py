"""Runs before any test module is imported: cuts every connection to real services.

python-dotenv never overrides variables that already exist, so setting them here means a developer's real .env
(live database, Stripe, email, AI) can never be used by the tests. Every Supabase client becomes FakeSupabase.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.update({
    "SECRET_KEY": "t" * 40,
    "DATA_ENCRYPTION_KEY": "unit-test-encryption-key-0123456789",
    "SUPABASE_URL": "https://offline.supabase.invalid",
    "SUPABASE_SERVICE_ROLE_KEY": "offline-service-key",
    "SUPABASE_ANON_KEY": "offline-public-key",
    "JOBFLEX_DEMO_MODE": "", "JOBFLEX_LOCAL": "1", "SESSION_COOKIE_SECURE": "0", "ADMIN_ENV": "", "WEBSITE_SITE_NAME": "",
    "JOBFLEX_SEED_DEMO": "", "NEXORA_SEED_DEMO": "", "PUBLIC_BASE_URL": "", "ALLOWED_HOSTS": "",
    "SUPABASE_PASSWORD_RESET_REDIRECT_URL": "", "SUPABASE_EMPLOYER_CONFIRM_REDIRECT_URL": "",
    "GROQ_API_KEY": "", "SMTP_HOST": "", "STRIPE_SECRET_KEY": "", "STRIPE_WEBHOOK_SECRET": "",
    "APPLICATIONINSIGHTS_CONNECTION_STRING": "", "ADMIN_ALLOWED_IPS": "", "ADMIN_URL_PATH": "",
    "AUTH_RATE_LIMIT_PER_MINUTE": "1000",        # test_cybersecurity checks the limiter with its own value
    "PAGE_RATE_LIMIT_PER_MINUTE": "1000000", "ALERT_EMAIL": "",
})

import supabase  # noqa: E402

from tests.fake_supabase import FakeSupabase  # noqa: E402

if os.environ.get("JF_TEST_DATABASE") == "postgres":
    from tests.real_database import RealDatabase
    FAKE = RealDatabase()                                    # the same tests on a real PostgreSQL: see real_database.py
else:
    FAKE = FakeSupabase()
supabase.create_client = lambda url, key, *a, **k: FAKE      # must happen before `import db`

import app as app_module  # noqa: E402  (also copies the sample job board into FAKE, as a first local run does)
import auth_common  # noqa: E402
import employer_auth  # noqa: E402
import job_alerts  # noqa: E402
import job_store  # noqa: E402
import price_plans  # noqa: E402
import security  # noqa: E402
import settings_store  # noqa: E402
import seeker_auth  # noqa: E402



class RunNow:
    """Emails and alerts normally run in the background. In the tests they run at once, in order."""

    def submit(self, work):
        work()


auth_common._background = RunNow()
job_alerts.CHECK_EVERY = float("inf")       # page views start no alerts; the tests call run_due() themselves

with app_module.app.app_context():
    assert employer_auth.seed_demo("OfflineDemo123") == 1    # the older tests sign in as employer 1 / seeker 1
    assert seeker_auth.seed_demo("OfflineDemo123") == 1


def pytest_configure(config):
    config.addinivalue_line("markers", "case: details of a numbered test case (tests/test_module9_applicants.py)")


# These prepare rows that a real database refuses (fixed ids, a person that does not exist) or compare the fake's memory.
FAKE_ONLY = {"test_every_change_needs_the_token_and_a_json_object", "test_profile_before_and_after_the_migration", "test_copy_tool",
             "test_hiding_a_profile_works_after_the_copy"} | {f"test_module9_applicants.py::test_{n}" for n in ("n19", "n20", "n22", "r08")} \
            | {"test_module12_reviews.py::test_p01"}


def pytest_collection_modifyitems(items):
    if os.environ.get("JF_TEST_DATABASE") == "postgres":
        for item in items:
            name = item.nodeid.split("/")[-1].split("[")[0]
            if name in FAKE_ONLY or name.split("::")[-1] in FAKE_ONLY:
                item.add_marker(pytest.mark.skip(reason="only for the fake database"))


@pytest.fixture(autouse=True)
def _clean_state():
    """Every test starts from the same data, whatever the test before it changed or deleted."""
    state = FAKE.snapshot()
    hosts = os.environ.get("ALLOWED_HOSTS", "")
    yield
    FAKE.restore(state)
    os.environ["ALLOWED_HOSTS"] = hosts
    job_store._cache.update(at=-1e9, jobs=None)
    security._hits.clear()
    price_plans.clear_cache()
    settings_store._cache.clear()


@pytest.fixture
def fake_db():
    return FAKE
