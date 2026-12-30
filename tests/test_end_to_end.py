"""One story through modules 9 to 16, only with the pages and addresses that people use. Stripe's messages are signed with a test
secret; no real money, email or account is involved."""
import io

import app as app_module
import job_store
import session_end
from tests.control_helpers import admin, sale, stripe_on, webhook  # noqa: F401
from tests.test_module9_applicants import case, got  # noqa: F401

PASSWORD = "green-river-77-boat"


class Person:
    """A browser that signs in and sends the form token, like the real pages."""

    def __init__(self, role, email):
        self.role, self.email, self.c = role, email, app_module.app.test_client()
        self.token = self.c.get("/api/session").get_json()["csrf_token"]

    def send(self, path, body=None, want=(200, 201), method="post"):
        r = getattr(self.c, method)(path, json=body or {}, headers={"X-CSRF-Token": self.token})
        assert r.status_code in want, (path, r.status_code, r.get_data(as_text=True)[:300])
        self.token = r.get_json().get("csrf_token") or self.token
        return r.get_json()

    def get(self, path, want=200):
        r = self.c.get(path)
        assert r.status_code == want, (path, r.status_code)
        return r.get_json() if r.is_json else r.get_data(as_text=True)

    def join(self, **more):
        self.send(f"/api/{self.role}/register", {"email": self.email, "password": PASSWORD, **more})
        self.send(f"/api/{self.role}/login", {"email": self.email, "password": PASSWORD})


@case("E2E-01", "All modules", "From registration to deleted accounts", "Employer registers, posts and pays; admin rejects, employer corrects, admin approves; job seeker applies; messages with a file; private note; "
      "interview and hiring; review and reply; refund; Excel; sign out; accounts deleted", "New accounts", "Every step works and everybody sees the right things", "P1", "Critical")
def test_story(fake_db, admin, stripe_on, got):  # noqa: F811
    done = []
    boss = Person("employer", "boss@story-company.example")
    boss.join()
    r = boss.c.post("/employer/setup", data={"csrf_token": boss.token, "company_name": "Story Company", "country": "AU", "registered_name": "Story Company Pty Ltd", "is_registered": "yes", "abn": "51824753556",
                                             "contact_first": "Sam", "contact_last": "Carter", "phone_country": "AU", "phone": "412345678"})
    assert r.status_code == 302, [x for x in r.get_data(as_text=True).split("\n") if "is-invalid" in x or "error" in x.lower()][:4]
    job = {"title": "Story Writer", "description": "Write good stories for children. " * 3, "location": "Perth, Western Australia, Australia", "industry": "Technology", "type": "Full-time",
           "mode": "On-site", "experience": "1-3 years", "salary_min": 60000, "salary_max": 70000, "responsibilities": "Write", "requirements": "Patience", "skills": "Writing, Editing"}
    job_id = boss.send("/api/post-job", job)["job_id"]
    anybody = Person("seeker", "")
    anybody.get(f"/api/jobs/{job_id}", want=404)
    paid = sale(job_id)
    paid["metadata"]["employer_id"] = str(next(e["id"] for e in fake_db.rows["employers"] if e["email"] == boss.email))
    assert webhook("checkout.session.completed", paid).status_code == 200
    job_store.refresh()
    anybody.get(f"/api/jobs/{job_id}")
    done.append("posted, paid, online")

    admin.post(f"/jobs/{job_id}/moderate", {"action": "reject", "reason": "Please say who the readers are"})
    anybody.get(f"/api/jobs/{job_id}", want=404)
    boss.send(f"/api/employer/jobs/{job_id}", {**job, "description": "Write good stories for readers aged 6 to 10. " * 2}, method="put")
    admin.post(f"/jobs/{job_id}/moderate", {"action": "approve"})
    assert "aged 6 to 10" in anybody.get(f"/api/jobs/{job_id}")["job"]["about_role"]
    done.append("rejected, corrected, approved")

    ann = Person("seeker", "ann@story-people.example")
    ann.join(full_name="Ann Story")
    ann.send("/api/seeker/profile/skills", {"skills": ["Writing", "Editing", "Reading"], "interests": []})
    ann.send(f"/api/jobs/{job_id}/apply", {"cover_note": "I write every day"})
    application = ann.get("/api/seeker/applications")["applications"][0]["id"]
    assert "Ann Story" in boss.get("/applicants") and boss.get("/api/unread")["bell"] >= 1
    boss.send(f"/api/applicants/{application}/note", {"note": "Strong writer, call Monday"})
    r = boss.c.post(f"/employer/messages/{application}", data={"csrf_token": boss.token, "body": "Can we talk on Monday?", "file": (io.BytesIO(b"%PDF-1.4\n%%EOF"), "plan.pdf")}, content_type="multipart/form-data")
    assert r.status_code == 302
    thread = ann.get(f"/api/seeker/messages/{application}")["messages"]
    assert thread[-1]["body"] == "Can we talk on Monday?" and thread[-1]["file"]["name"] == "plan.pdf" and "Strong writer" not in str(ann.get("/api/seeker/applications"))
    ann.send(f"/api/seeker/messages/{application}", {"body": "Yes, Monday is good."})
    boss.send(f"/api/applicants/{application}/stage", {"stage": "Shortlisted"})
    boss.send(f"/api/applicants/{application}/stage", {"stage": "Hired"})
    assert "Hired" in ann.get("/seeker/applications")
    done.append("applied, wrote, hired")

    ann.send("/api/companies/story-company/review", {"rating": 5, "title": "Kind people", "body": "They answered quickly and were friendly to me."})
    review = next(r["id"] for r in fake_db.rows["company_reviews"] if r["title"] == "Kind people")
    assert "Kind people" not in anybody.get("/companies/story-company")
    admin.post(f"/reviews/{review}/status", {"status": "Published"})
    boss.send(f"/api/reviews/{review}/reply", {"reply": "Thank you, Ann. Welcome to the team."})
    admin.post(f"/reviews/{review}/reply", {"status": "Published"})
    page = anybody.get("/companies/story-company")
    assert "Kind people" in page and "Welcome to the team" in page
    done.append("review and reply online")

    webhook("charge.refunded", {"id": "ch_1", "payment_intent": paid["payment_intent"], "amount": 2900, "amount_refunded": 2900})
    order = next(o["id"] for o in fake_db.rows["job_orders"] if o["job_id"] == job_id)
    assert "Refunded" in boss.get(f"/employer/billing/{order}")
    assert boss.c.get("/applicants/export.xlsx").data[:2] == b"PK"
    done.append("refund on the invoice, Excel")

    copy = app_module.app.test_client()
    copy.set_cookie("session", ann.c.get_cookie("session").value)
    ann.send("/api/logout")
    session_end._checked.clear()
    assert copy.get("/api/seeker/profile").status_code == 401
    ann.token = ann.c.get("/api/session").get_json()["csrf_token"]
    ann.send("/api/seeker/login", {"email": ann.email, "password": PASSWORD})
    ann.send("/api/seeker/delete-account", {"confirm": "DELETE"})
    boss.send("/api/employer/delete-account", {"confirm": "DELETE"})
    left = [t for t in ("applications", "messages", "company_reviews", "companies") if any("tory" in str(dict(r)) for r in fake_db.rows[t])]
    orders = [dict(o) for o in fake_db.rows["job_orders"] if o["id"] == order]
    assert not left and not fake_db.files and ann.email not in fake_db.users and orders and orders[0]["employer_id"] is None
    done.append("signed out everywhere, accounts deleted, order kept for the books")
    got("; ".join(done))
