"""The whole site with the offline test database: for Postman and for trying things out.

    python tools/offline_server.py        then open http://127.0.0.1:5050

Nothing here can reach the live database, Stripe, email or the AI service, and everything is gone when it stops.
(`python app.py` uses the database in .env, which may be the live one.)

Test accounts, password OfflineDemo123:  job seeker jordan@jobflex-demo.com.au, employer demo@northlane.com.au
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import conftest  # noqa: E402  (this import cuts every connection to real services)

if __name__ == "__main__":
    os.environ["JOBFLEX_DEMO_MODE"] = "1"       # publish without payment
    for email in (conftest.seeker_auth.DEMO_EMAIL, conftest.employer_auth.DEMO_EMAIL):
        conftest.FAKE.users[email] = "OfflineDemo123"
    conftest.app_module.app.run(host="127.0.0.1", port=5050, threaded=True)
