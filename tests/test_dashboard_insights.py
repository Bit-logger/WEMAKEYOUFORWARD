"""The extra cards on both dashboards: recommended candidates, invitations, ad performance, skills, closing dates."""
import re
from datetime import date, timedelta

import pytest

import insights
import job_store
import seeker_store
from tests import conftest

APP = conftest.app_module.app


@pytest.fixture
def boss():
    client = APP.test_client()
    client.get("/employer/skip")
    return client


@pytest.fixture
def nina(fake_db):
    """A job seeker who agreed to be found and who fits the demo employer's first live job."""
    with APP.app_context():
        job = my_job(fake_db)
        sid = seeker_store.create_seeker("nina@mail.test", "Nina Lee")
        seeker_store.save_profile_fields(sid, headline=job["title"], skills=job["tags"], work_rights="Citizen",
                                         visible_to_employers=True, phone="0412345678")
    return sid


def my_job(db):
    return next(j for j in db.rows["jobs"] if j["company"] == job_store.DEMO_COMPANY and j["status"] == "Approved")


def as_seeker(sid):
    client = APP.test_client()
    client.get("/seeker/skip")
    with client.session_transaction() as s:
        s["seeker_id"] = sid
    return client


def post(client, url, body, token=None):
    page = "/dashboard/employer"
    token = token or re.search(r'name="csrf-token" content="([^"]+)', client.get(page, follow_redirects=True).text)[1]
    return client.post(url, json=body, headers={"X-CSRF-Token": token})


def invites(db):
    return [n for n in db.rows["notifications"] if n["kind"] == "invite"]


# ----------------------------------------------- employer: candidates --
def test_a_matching_candidate_is_recommended_without_contact_details(boss, nina):
    res = boss.get("/api/employer/recommended")
    person = next(c for c in res.json["candidates"] if c["id"] == nina)
    assert person["name"] == "Nina Lee" and person["score"] >= 40 and not person["invited"]
    assert "nina@mail.test" not in res.text and "0412345678" not in res.text


def test_people_who_did_not_agree_are_never_shown_or_invited(boss, nina, fake_db):
    with APP.app_context():
        seeker_store.save_profile_fields(nina, visible_to_employers=False)
    assert nina not in [c["id"] for c in boss.get("/api/employer/recommended").json["candidates"]]
    assert post(boss, f"/api/employer/jobs/{my_job(fake_db)['id']}/invite", {"candidate_id": nina}).status_code == 404
    assert not invites(fake_db)


def test_invitation_reaches_the_job_seeker_once(boss, nina, fake_db):
    job = my_job(fake_db)
    url = f"/api/employer/jobs/{job['id']}/invite"
    assert post(boss, url, {"candidate_id": nina}).status_code == 201
    assert post(boss, url, {"candidate_id": nina}).json["message"] == "Already invited."
    assert len(invites(fake_db)) == 1 and "Nina" not in str(invites(fake_db))       # stored without names
    assert next(c for c in boss.get("/api/employer/recommended").json["candidates"] if c["id"] == nina)["invited"]
    seeker = as_seeker(nina)
    html = seeker.get("/dashboard/seeker").text
    assert 'id="invitations"' in html and "You are invited to apply" in seeker.get("/seeker/notifications").text
    with APP.app_context():
        seeker_store.add_application(nina, job["id"])
    assert 'id="invitations"' not in seeker.get("/dashboard/seeker").text           # applied: nothing left to do
    assert nina not in [c["id"] for c in boss.get("/api/employer/recommended").json["candidates"] if c["job_id"] == job["id"]]


def test_who_may_invite(boss, nina, fake_db):
    job = my_job(fake_db)
    url = f"/api/employer/jobs/{job['id']}/invite"
    body = {"candidate_id": nina}
    assert boss.post(url, json=body).status_code == 403                             # no CSRF token
    assert APP.test_client().get("/api/employer/recommended").status_code == 401
    assert as_seeker(nina).get("/api/employer/recommended").status_code == 401
    other = next(j for j in fake_db.rows["jobs"] if j["company"] != job["company"])
    assert post(boss, f"/api/employer/jobs/{other['id']}/invite", body).status_code == 404
    for bad in ({}, [], {"candidate_id": "1"}, {"candidate_id": True}, {"candidate_id": None}):
        assert post(boss, url, bad).status_code == 400
    assert post(boss, url, {"candidate_id": 999999}).status_code == 404
    with APP.app_context():
        seeker_store.add_application(nina, job["id"])
    assert post(boss, url, body).status_code == 409
    assert not invites(fake_db)


def test_daily_limit(boss, nina, fake_db, monkeypatch):
    monkeypatch.setattr(insights, "INVITES_PER_DAY", 0)
    res = post(boss, f"/api/employer/jobs/{my_job(fake_db)['id']}/invite", {"candidate_id": nina})
    assert res.status_code == 429 and not invites(fake_db)


def test_a_failed_invitation_is_not_called_sent(boss, nina, fake_db, monkeypatch):
    monkeypatch.setattr(insights.inbox, "notify", lambda *a, **k: None)
    assert post(boss, f"/api/employer/jobs/{my_job(fake_db)['id']}/invite", {"candidate_id": nina}).status_code == 503


# ---------------------------------------------- employer: performance --
def ad(**values):
    return {"id": 1, "status": "Approved", "views": 0, "applications_count": 0, "days_left": 20, "posted_days_ago": 5,
            "title": "Nurse", "tags": [], **values}


@pytest.mark.parametrize("values, tip", [(dict(days_left=3), "Ends soon"), (dict(views=50), "nobody applies"),
                                         (dict(views=2), "Few people"), (dict(views=2, posted_days_ago=0), ""),
                                         (dict(views=50, applications_count=5), "")])
def test_tips(values, tip):
    text = insights._tip(ad(**values))
    assert tip in text and bool(text) == bool(tip)


def test_average_needs_enough_ads(monkeypatch):
    jobs = [ad(id=i, views=100, applications_count=i) for i in range(4)]
    monkeypatch.setattr(insights.data, "live_jobs", lambda: jobs)
    assert insights.ad_performance(jobs)["average"] is None
    jobs.append(ad(id=9, views=100, applications_count=4))
    result = insights.ad_performance([*jobs, ad(id=10, views=3), ad(id=11, status="Draft")], count=9)
    assert result["average"] == 2 and len(result["ads"]) == 6
    assert next(a for a in result["ads"] if a["job"]["id"] == 10)["rate"] is None


def test_waiting_applicants():
    old, new = str(date.today() - timedelta(days=5)), str(date.today())
    rows = [dict(id=1, stage="New", applied_date=new), dict(id=2, stage="New", applied_date=old),
            dict(id=3, stage="Interview", applied_date=old), dict(id=4, stage="New", applied_date="")]
    assert [c["id"] for c in insights.waiting(rows)] == [2]


def test_employer_page(boss):
    html = boss.get("/dashboard/employer").text
    assert all(part in html for part in ('data-recommended="/api/employer/recommended"', 'id="ad-performance"', 'id="waiting"'))


# --------------------------------------------------------- job seekers --
def test_wanted_skills_leaves_out_what_the_person_has():
    matches = [{"job": ad(tags=["Python", "Node.js", "SQL"]), "matched": ["Python"]},
               {"job": ad(tags=["SQL", "node js"]), "matched": []}]
    assert insights.wanted_skills(matches, {"skills": ["nodejs"]}) == [("SQL", 2)]


def test_closing_soon():
    saved = [ad(id=1, days_left=6), ad(id=2, days_left=2), ad(id=3, days_left=2, status=job_store.EXPIRED),
             ad(id=4, days_left=None), ad(id=5, days_left=8)]
    matches = [{"job": ad(id=2, days_left=2)}, {"job": ad(id=6, days_left=1)}]
    assert [j["id"] for j in insights.closing_soon(saved, matches, {6})] == [2, 1]


def test_recently_viewed_belongs_to_the_session(nina, fake_db):
    job, seeker = my_job(fake_db), as_seeker(nina)
    card = lambda c: c.get("/dashboard/seeker").text.split("Recently viewed")[1].split("</section>")[0]     # noqa: E731
    assert "appear here until you log out" in card(seeker)
    for _ in range(2):
        seeker.get(f"/jobs/{job['id']}")
    assert card(seeker).count(f'href="/jobs/{job["id"]}"') == 1
    assert "appear here until you log out" in card(as_seeker(nina))                 # another device or person
    guest = APP.test_client()
    guest.get(f"/jobs/{job['id']}")
    with guest.session_transaction() as s:
        assert "viewed" not in s


def test_an_empty_profile_still_gets_a_page(fake_db):
    with APP.app_context():
        sid = seeker_store.create_seeker("new@mail.test", "New Person")
    html = as_seeker(sid).get("/dashboard/seeker").text
    assert "Add your headline and skills to see this." in html and 'id="invitations"' not in html


def test_closing_date_of_a_real_job_is_shown(nina, fake_db):
    job = my_job(fake_db)                           # sample jobs never end, so make it a normal one
    soon = str(date.today() + timedelta(days=2))
    job.update(is_demo=False, closing_date=soon, live_until=f"{soon}T00:00:00+00:00")
    job_store.refresh()
    try:
        card = as_seeker(nina).get("/dashboard/seeker").text.split("Closing soon")[1].split("</section>")[0]
    finally:
        job_store.refresh()
    assert f'href="/jobs/{job["id"]}"' in card and "days left" in card
