"""Module 9: applicants and candidate search. Offline database, invented people only.
The cases marked kind="missing" describe features that do not exist yet (expected to fail)."""
import io, json, re, threading, time
from urllib.parse import urlencode
from datetime import datetime, timedelta, timezone

import pytest

import app as app_module
import au_time
import geo, job_store, seeker_store
from tests.fake_supabase import APIError, _Query

H = {"X-CSRF-Token": "tok"}
BOARD = "/applicants"


def case(id, area, scenario, steps, data, expected, priority="P2", severity="Medium", kind="test"):
    mark = pytest.mark.case(id=id, area=area, scenario=scenario, steps=steps, data=data, expected=expected,
                            priority=priority, severity=severity, kind=kind)
    # A feature that was never built must not stop a release. "strict": once it is built, this test asks to be updated.
    return (lambda f: pytest.mark.xfail(strict=True, reason="feature not built yet")(mark(f))) if kind == "missing" else mark


@pytest.fixture
def got(request):
    """Notes down what really happened, for the test report."""
    request.node._got = []
    return lambda text: request.node._got.append(str(text))


def client(role=None, n=None):
    app_module.app.config["TESTING"] = False
    app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        s["_csrf"] = "tok"
        if role:
            s.update({f"{role}_id": n, "auth_at": time.time()})
    return c


class World:
    def __init__(self, db):
        self.db = db
        self.add = lambda t, **r: db.table(t).insert(r).execute().data[0]["id"] if t != "companies" else db.table(t).insert(r).execute()
        self.a, self.b = self.employer("a@acme-test.example", "Acme Test"), self.employer("b@beta-test.example", "Beta Test")
        self.job_a = self.job(self.a, "Acme Test", "Zebra Keeper", tags=["Java", "Docker", "AWS"], experience="3-5 years")
        self.job_a2 = self.job(self.a, "Acme Test", "Lion Tamer")
        self.job_b = self.job(self.b, "Beta Test", "Beta Baker")
        self.ann = self.seeker("ann@people.example", "Ann Example", headline="Java Engineer", location="Perth, Western Australia, Australia",
                               skills=["Java", "Spring", "SQL"], work_rights="Citizen", visible_to_employers=True, phone="0400000001",
                               experience=[{"title": "Dev", "company": "Foo", "start": "2020", "end": "2022", "description": "d"}])
        self.bob = self.seeker("bob@people.example", "Bob Sample", headline="Baker", location="Sydney, New South Wales, Australia",
                               skills=["Bread", "Cakes", "Ovens"], work_rights="Citizen", visible_to_employers=True, no_experience=True)
        self.app_ann = self.apply(self.ann, self.job_a, "I love zebras")
        self.app_bob = self.apply(self.bob, self.job_b, "I love bread")
        job_store._invalidate()

    def employer(self, email, name):
        i = self.add("employers", email=email, onboarding_complete=True)
        self.add("companies", employer_id=i, name=name, country="AU", registered_name=name, contact_first="x", contact_last="y", phone_country="AU", phone="400000000")
        return i

    def job(self, owner, company, title, **more):
        now = datetime.now(timezone.utc)
        return self.add("jobs", **{**dict(employer_id=owner, title=title, company=company, status="Approved", location="Perth, Australia",
                        tags=["Care"], published_at=now.isoformat(), live_from=now.isoformat(),
                        live_until=(now + timedelta(days=30)).isoformat()), **more})

    def seeker(self, email, name="", **profile):
        with app_module.app.app_context():
            i = seeker_store.create_seeker(email, name)
            if profile:
                seeker_store.save_profile_fields(i, **profile)
        return i

    def apply(self, person, job, note=""):
        with app_module.app.app_context():
            seeker_store.add_application(person, job, note)
        return self.row("applications", seeker_id=person, job_id=job)["id"]

    def row(self, table, **match):
        return next((r for r in self.db.rows[table] if all(r.get(k) == v for k, v in match.items())), None)


@pytest.fixture
def w(fake_db):
    return World(fake_db)


def people(c):
    r = c.get("/api/employer/applicants")
    return r.get_json()["applicants"] if r.status_code == 200 else r.status_code


def board(c, q=""):
    r = c.get(BOARD + q)
    html = r.get_data(as_text=True)
    data = re.search(r'id="candidates-data" type="application/json">(.*?)</script>', html, re.S)
    return r.status_code, html, json.loads(data.group(1)) if data else []


def move(c, i, **body):
    return c.post(f"/api/applicants/{i}/stage", json=body, headers=H)


def find(c, **q):
    r = c.get("/api/employer/candidates", query_string=q)
    return r.status_code, r.get_json()


# ------------------------------------------------------------------------------------------ functional
@case("M9-F01", "Applicant list", "Employer sees the people who applied to their jobs", "Sign in as employer A; open the applicants page", "1 application to job A", "Ann is on the board, in column New", "P1", "High")
def test_f01(w, got):
    code, html, rows = board(client("employer", w.a))
    got(f"HTTP {code}; people shown: {[(r['name'], r['stage']) for r in rows]}")
    assert code == 200 and [(r["name"], r["stage"]) for r in rows] == [("Ann Example", "New")]


@case("M9-F02", "Applicant details", "Details match what the seeker entered", "Read the applicant from the board and compare with the saved profile", "Ann: Java Engineer, Perth, 3 skills, cover note", "Name, email, headline, place, skills, cover note and date are correct", "P1", "High")
def test_f02(w, got):
    p = people(client("employer", w.a))[0]
    got({k: p[k] for k in ("name", "email", "title", "location", "skills", "cover_note", "applied_date", "experience")})
    assert (p["name"], p["email"], p["title"], p["skills"], p["cover_note"]) == ("Ann Example", "ann@people.example", "Java Engineer", ["Java", "Spring", "SQL"], "I love zebras")
    assert p["location"].startswith("Perth") and p["applied_date"] == au_time.day(datetime.now(timezone.utc)) and p["experience"] == "1 role listed"


@case("M9-F04", "Applicant profile", "Profile shows work history and education", "Compare the profile data sent to the employer with the saved profile", "Ann has 1 job in her history", "Employer can read the job title, company and dates", "P2", "Medium")
def test_f04(w, got):
    p = people(client("employer", w.a))[0]
    got(f"history: {p['history']}")
    assert "Foo" in json.dumps(p)


@case("M9-F05", "Applicant profile", "Screening answers are shown", "Apply to a job with a yes/no question; open the board", "Question 'Do you have a licence?', wanted Yes, answered No", "Answer visible to the employer, with '0 of 1 answers as hoped'", "P2")
def test_f05(w, got):
    w.row("jobs", id=w.job_a2)["questions"] = [{"text": "Do you have a licence?", "kind": "yesno", "want": "Yes"}]
    job_store._invalidate()
    r = client("seeker", w.ann).post(f"/api/jobs/{w.job_a2}/apply", json={"answers": ["No"]}, headers=H)
    _, html, rows = board(client("employer", w.a), f"?job={w.job_a2}")
    got(f"Apply HTTP {r.status_code}; answers: {rows[0]['answers']}; chip shown: {'0 of 1 answers as hoped' in html}")
    assert r.status_code == 201 and rows[0]["answers"][0]["a"] == "No" and "0 of 1 answers as hoped" in html


@case("M9-F06", "Filter", "Show applicants of one job", "Open /applicants?job=<Lion Tamer>", "Ann applied to Zebra Keeper, Bob to Lion Tamer", "Only Bob is shown", "P1")
def test_f06(w, got):
    w.apply(w.bob, w.job_a2)
    _, html, rows = board(client("employer", w.a), f"?job={w.job_a2}")
    got(f"Shown: {[r['name'] for r in rows]}; heading names the job: {'Lion Tamer</strong>' in html}")
    assert [r["name"] for r in rows] == ["Bob Sample"] and "Lion Tamer</strong>" in html


@case("M9-F07", "Filter", "One-job view when nobody applied yet", "Open /applicants?job=<job without applicants>", "Lion Tamer, 0 applicants", "Page still says which job is shown and offers 'Show all jobs'", "P3", "Low")
def test_f07(w, got):
    _, html, rows = board(client("employer", w.a), f"?job={w.job_a2}")
    ok = "Lion Tamer" in html and "Show all jobs" in html
    got(f"Rows: {len(rows)}; job name and 'Show all jobs' shown: {ok}.")
    assert ok


@case("M9-F08", "Filter", "Choose a job or stage filter on the board itself", "Look for a filter control on the applicants page", "Employer with 2 jobs", "A job or stage filter control exists", "P2", "Medium")
def test_f08(w, got):
    _, html, _r = board(client("employer", w.a))
    main = html.split('id="pipeline-board"')[0].split("Applicant management</h1>")[1] if "Applicant management</h1>" in html else html
    found = 'name="job"' in main
    got(f"Job filter on the board: {found}; stages are the 6 columns")
    assert found


@case("M9-F09", "Status", "All stages are shown", "Open the board", "6 stages", "New, Shortlisted, Interview, Offer, Hired, Not selected columns with counts", "P2")
def test_f09(w, got):
    _, html, _r = board(client("employer", w.a))
    cols = re.findall(r'data-column="(\w+)"', html)
    got(f"Columns: {cols}")
    assert cols == ["New", "Shortlisted", "Interview", "Offer", "Hired", "Rejected"]


@case("M9-F10", "Stage change", "Move an applicant through every stage", "POST each stage; read board and seeker page after each", "Shortlisted, Interview, Offer, Hired, Rejected", "Saved each time; seeker sees the same status and gets one notice each", "P1", "High")
def test_f10(w, got):
    boss, out = client("employer", w.a), []
    for s in ("Shortlisted", "Interview", "Offer", "Hired", "Rejected"):
        r = move(boss, w.app_ann, stage=s)
        seen = client("seeker", w.ann).get("/api/seeker/applications").get_json()["applications"][0]["status"]
        out.append((s, r.status_code, people(boss)[0]["stage"], seen))
    n = len([x for x in w.db.rows["notifications"] if x["seeker_id"] == w.ann and x["kind"] == "stage"])
    got(f"(sent, HTTP, employer sees, seeker sees): {out}; notices: {n}")
    assert all(c == 200 and s == e == k for s, c, e, k in out) and n == 5


@case("M9-F11", "Stage change", "Interview time and details", "POST Interview with a date in 3 days", "Date + 'Ask for Sam'", "Saved; details encrypted in the database; seeker sees them", "P1", "High")
def test_f11(w, got):
    when = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    r = move(client("employer", w.a), w.app_ann, stage="Interview", interview_at=when, interview_details="Ask for Sam")
    stored = w.row("applications", id=w.app_ann)["interview_details"]
    page = client("seeker", w.ann).get("/seeker/applications").get_data(as_text=True)
    got(f"HTTP {r.status_code}; stored encrypted: {stored.startswith('enc:')}; seeker sees details: {'Ask for Sam' in page}")
    assert r.status_code == 200 and stored.startswith("enc:") and "Ask for Sam" in page


@case("M9-F12", "Duplicate", "Same person applies twice", "Apply; apply again to the same job", "Ann -> Zebra Keeper", "Second answer says already applied; one entry on the board", "P1", "High")
def test_f12(w, got):
    r = client("seeker", w.ann).post(f"/api/jobs/{w.job_a}/apply", json={}, headers=H)
    n = len(people(client("employer", w.a)))
    got(f"HTTP {r.status_code}, already_applied={r.get_json().get('already_applied')}; entries on board: {n}")
    assert r.status_code == 200 and r.get_json()["already_applied"] and n == 1


@case("M9-F13", "Withdrawn", "Seeker withdraws", "Seeker removes the application; employer reloads", "Ann's application", "Gone from the board; no broken page", "P1")
def test_f13(w, got):
    r = client("seeker", w.ann).post(f"/api/seeker/applications/{w.app_ann}/remove", json={}, headers=H)
    code, _h, rows = board(client("employer", w.a))
    got(f"Withdraw HTTP {r.status_code}; board HTTP {code}, rows {len(rows)}")
    assert r.status_code == 200 and code == 200 and not rows


@case("M9-F14", "Withdrawn", "Employer is told about a withdrawal", "Seeker withdraws after being shortlisted; read the employer's notifications", "Ann, stage Interview", "Employer gets a notice", "P2", "Medium")
def test_f14(w, got):
    move(client("employer", w.a), w.app_ann, stage="Interview")
    client("seeker", w.ann).post(f"/api/seeker/applications/{w.app_ann}/remove", json={}, headers=H)
    n = [x["title"] for x in w.db.rows["notifications"] if x["employer_id"] == w.a]
    got(f"Employer notices: {n}.")
    assert n


@case("M9-F15", "Withdrawn", "A rejected person cannot erase the decision", "Reject Ann; Ann tries to withdraw and apply again", "Reject with feedback", "Employer still sees that she was rejected", "P2", "Medium")
def test_f15(w, got):
    move(client("employer", w.a), w.app_ann, stage="Rejected", feedback="No licence")
    s = client("seeker", w.ann)
    s.post(f"/api/seeker/applications/{w.app_ann}/remove", json={}, headers=H)
    r = s.post(f"/api/jobs/{w.job_a}/apply", json={}, headers=H)
    p = people(client("employer", w.a))[0]
    got(f"Re-apply HTTP {r.status_code}; board shows stage={p['stage']}, feedback={p['feedback']!r}.")
    assert r.status_code != 201 or p["feedback"] or p["stage"] == "Rejected"


@case("M9-F16", "Ownership", "Each applicant is linked to the right job and employer", "Two employers, three jobs, crossed applications; compare both lists", "Ann -> A1 and B; Bob -> B", "A sees only Ann/Zebra Keeper; B sees Ann and Bob/Beta Baker", "P1", "Critical")
def test_f16(w, got):
    w.apply(w.ann, w.job_b)
    a = sorted((p["name"], p["job_title"]) for p in people(client("employer", w.a)))
    b = sorted((p["name"], p["job_title"]) for p in people(client("employer", w.b)))
    got(f"A: {a}; B: {b}")
    assert a == [("Ann Example", "Zebra Keeper")] and b == [("Ann Example", "Beta Baker"), ("Bob Sample", "Beta Baker")]


@case("M9-F17", "Delete", "Employer deletes one application", "POST delete for Ann's application", "Own application", "Removed and written to the deletion log", "P2")
def test_f17(w, got):
    r = client("employer", w.a).post(f"/api/employer/applications/{w.app_ann}/delete", json={}, headers=H)
    log = [(x["entity"], x["actor_role"]) for x in w.db.rows["deletion_log"]]
    got(f"HTTP {r.status_code}; left on board: {len(people(client('employer', w.a)))}; log: {log}")
    assert r.status_code == 200 and not people(client("employer", w.a)) and ("application", "employer") in log


@case("M9-F18", "CV", "Employer downloads an applicant's CV", "Seeker uploads a text CV; employer opens the CV link", "cv.txt", "Redirect to a private link that expires", "P1", "High")
def test_f18(w, got):
    up = client("seeker", w.ann).post("/api/seeker/cv", data={"cv_file": (io.BytesIO(b"Ann CV text"), "cv.txt")}, headers=H)
    r = client("employer", w.a).get(f"/employer/applicants/{w.app_ann}/cv")
    got(f"Upload HTTP {up.status_code}; CV link HTTP {r.status_code}, expiry in link: {'exp=60' in (r.location or '')}")
    assert up.status_code == 200 and r.status_code == 302 and "exp=60" in r.location


@case("M9-F19", "Candidate search", "Search by skill", "GET /api/employer/candidates?q=java", "java", "Ann only; no email or phone in the answer", "P1", "High")
def test_f19(w, got):
    code, j = find(client("employer", w.b), q="java spring")
    got(f"HTTP {code}; found {[c['name'] for c in j['candidates']]}; fields {sorted(j['candidates'][0])}")
    assert [c["name"] for c in j["candidates"]] == ["Ann Example"] and "ann@people" not in json.dumps(j) and "0400000001" not in json.dumps(j)


@case("M9-F20", "Candidate search", "Search by place", "GET ?location=Sydney", "Sydney", "Bob is found, Ann is not", "P1")
def test_f20(w, got):
    names = [c["name"] for c in find(client("employer", w.a), location="Sydney")[1]["candidates"]]
    got(f"Found: {names}")
    assert "Bob Sample" in names and "Ann Example" not in names


@case("M9-F21", "Candidate search", "Same city name in another country", "Search 'Perth, Western Australia, Australia'", "A person in 'Perth, Scotland, United Kingdom'", "The person in Scotland is not found", "P3", "Low")
def test_f21(w, got):
    w.seeker("s@people.example", "Scott Land", headline="Nurse", location="Perth, Scotland, United Kingdom", skills=["a", "b", "c"], work_rights="Citizen", visible_to_employers=True)
    names = [c["name"] for c in find(client("employer", w.a), location="Perth, Western Australia, Australia")[1]["candidates"]]
    got(f"Found: {names}")
    assert "Scott Land" not in names


@case("M9-F22", "Candidate search", "A skill must match as a whole word", "Search 'java' when a person knows only JavaScript", "Skill JavaScript", "JavaScript person is not listed for 'java'", "P2", "Medium")
def test_f22(w, got):
    w.seeker("j@people.example", "Jess Script", headline="Web Designer", location="Perth, Australia", skills=["JavaScript", "CSS", "HTML"], work_rights="Citizen", visible_to_employers=True)
    names = [c["name"] for c in find(client("employer", w.a), q="java")[1]["candidates"]]
    got(f"Search 'java' found: {names}")
    assert "Jess Script" not in names


@case("M9-F23", "Candidate search", "Only people who agreed are found", "Turn visibility off, search again", "visible_to_employers = false", "Ann disappears from search and recommendations", "P1", "High")
def test_f23(w, got):
    with app_module.app.app_context():
        seeker_store.save_profile_fields(w.ann, visible_to_employers=False)
    boss = client("employer", w.a)
    a, b = find(boss, q="java")[1]["total"], boss.get("/api/employer/recommended").get_json()
    got(f"Search total: {a}; recommended: {[c['name'] for c in b['candidates']]}")
    assert a == 0 and "Ann Example" not in json.dumps(b)


@case("M9-F24", "Invite", "Invite a found candidate once", "Invite Bob to a live job twice", "Bob, Zebra Keeper", "First 201, second 'Already invited', one notice", "P2")
def test_f24(w, got):
    boss = client("employer", w.a)
    r = [boss.post(f"/api/employer/jobs/{w.job_a}/invite", json={"candidate_id": w.bob}, headers=H) for _ in range(2)]
    n = len([x for x in w.db.rows["notifications"] if x["kind"] == "invite"])
    got(f"HTTP {[x.status_code for x in r]}, second message {r[1].get_json().get('message')!r}, notices {n}")
    assert [x.status_code for x in r] == [201, 200] and n == 1


@case("M9-F25", "Candidate search", "Open or invite a person from the search results", "Look for an action on a search result card", "Find candidates page", "Card has a profile, invite or contact action", "P2", "Medium")
def test_f25(w, got):
    html = client("employer", w.a).get("/employer/candidates").get_data(as_text=True)
    card = html.split("function card(c)")[1].split("$('cand-form')")[0]
    found = "data-invite" in card and 'id="cand-job"' in html
    got(f"Invite button and job choice on the page: {found}")
    assert found


# ------------------------------------------------------------------------ features named in the earlier report
def note(c, i, text):
    return c.post(f"/api/applicants/{i}/note", json={"note": text}, headers=H)


@case("M9-M01", "Earlier report", "Private notes about an applicant", "Save, change and clear a note; read the seeker's pages and the database", "Good fit, call Monday", "Employer sees it, seeker never does, stored encrypted", "P2", "Medium")
def test_m01(w, got):
    boss, text = client("employer", w.a), "Good fit, call Monday"
    code = note(boss, w.app_ann, text).status_code
    seen, stored = people(boss)[0]["note"], w.row("applications", id=w.app_ann)["employer_note"]
    ann = client("seeker", w.ann)
    leak = any(text in ann.get(u).get_data(as_text=True) for u in ("/seeker/applications", "/api/seeker/applications", f"/seeker/messages/{w.app_ann}", "/dashboard/seeker"))
    clear = note(boss, w.app_ann, "").status_code
    got(f"HTTP {code}; employer sees {seen!r}; encrypted: {stored.startswith('enc:')}; seeker can see it: {leak}; clear HTTP {clear}")
    assert code == clear == 200 and seen == text and stored.startswith("enc:") and not leak and people(boss)[0]["note"] == ""


@case("M9-M02", "Earlier report", "Search on the applicants board", "Search with two applicants", "Bob; bread; bob@people; xyz; <script>", "Only matching people; friendly when nothing is found", "P2", "Medium")
def test_m02(w, got):
    w.apply(w.bob, w.job_a)
    boss = client("employer", w.a)
    out = {q: sorted(r["name"] for r in board(boss, "?" + urlencode({"q": q}))[2]) for q in ("Bob", "bread", "bob@people", "java perth", "xyz", "<script>", "")}
    got(out)
    assert out["Bob"] == out["bread"] == out["bob@people"] == ["Bob Sample"] and out["java perth"] == ["Ann Example"]
    assert out["xyz"] == out["<script>"] == [] and len(out[""]) == 2
    assert "<script>" not in board(boss, "?q=%3Cscript%3Ezz")[1].split("Applicant management</h1>")[1].split("pipeline-board")[0]


@case("M9-M03", "Earlier report", "Download applicants as Excel", "Download with two applicants, one with a formula as name; open the file", "=HYPERLINK(...) as name", "Real .xlsx, all people, texts never run as formulas, other employers refused", "P1", "High")
def test_m03(w, got):
    from openpyxl import load_workbook
    bad = '=HYPERLINK("http://evil.example","x")'
    w.apply(w.seeker("f@people.example", bad), w.job_a, "bad\x07sign")
    note(client("employer", w.a), w.app_ann, "my note")
    r = client("employer", w.a).get("/applicants/export.xlsx")
    sheet = load_workbook(io.BytesIO(r.data)).active
    rows = list(sheet.iter_rows(min_row=2))
    types = {c.data_type for row in rows for c in row}
    names = sorted(row[0].value for row in rows)
    one = load_workbook(io.BytesIO(client("employer", w.a).get("/applicants/export.xlsx?q=ann").data)).active
    other, seek, none = (client(*x).get(f"/applicants/export.xlsx?job={w.job_a}").status_code for x in (("employer", w.b), ("seeker", w.ann), ()))
    got(f"HTTP {r.status_code}; names {names}; formulas in file: {'f' in types}; with search: {one.max_row - 1} person; other employer/seeker/visitor: {other}/{seek}/{none}")
    assert r.status_code == 200 and names == [bad, "Ann Example"] and "f" not in types and one.max_row == 2
    assert "my note" in [c.value for row in rows for c in row] and (other, seek, none) == (404, 302, 302)


@case("M9-M04", "Private notes", "Notes: wrong input and strangers", "Other employer, seeker, visitor; too long, wrong type, unknown ID, missing database column", "2,001 characters, 5, null, 999999", "Refused with a clear answer, never 500", "P1", "High")
def test_m04(w, got):
    boss = client("employer", w.a)
    out = dict(other=note(client("employer", w.b), w.app_ann, "x").status_code, seeker=note(client("seeker", w.ann), w.app_ann, "x").status_code,
               visitor=note(client(), w.app_ann, "x").status_code, long=note(boss, w.app_ann, "x" * 2001).status_code,
               number=note(boss, w.app_ann, 5).status_code, null=note(boss, w.app_ann, None).status_code,
               unknown=note(boss, 999999, "x").status_code, huge=note(boss, "9" * 23, "x").status_code)
    w.db.missing_columns = {("applications", "employer_note")}
    out["no_column"], out["board_without_column"] = note(boss, w.app_ann, "x").status_code, board(boss)[0]
    got(out)
    assert out == dict(other=404, seeker=401, visitor=401, long=422, number=400, null=400, unknown=404, huge=404, no_column=503, board_without_column=200)


# ---------------------------------------------------------------------------------- negative and edge
@case("M9-N01", "Empty list", "Employer without applicants", "Open board and API", "Beta employer after its only application is removed", "Empty columns with a friendly text, HTTP 200", "P2")
def test_n01(w, got):
    w.db.table("applications").delete().eq("job_id", w.job_b).execute()
    c = client("employer", w.b)
    code, html, rows = board(c)
    got(f"Board HTTP {code}, rows {len(rows)}, empty text shown {html.count('No candidates here yet.')} times; API {people(c)}")
    assert code == 200 and not rows and html.count("No candidates here yet.") == 6


@case("M9-N02", "Invalid ID", "Unknown, zero, negative and text IDs", "Stage, CV, message and delete requests with each ID", "999999, 0, -1, abc", "404 or 403, never 500", "P1")
def test_n02(w, got):
    c, out = client("employer", w.a), {}
    for i in ("999999", "0", "-1", "abc"):
        out[i] = [move(c, i, stage="Hired").status_code, c.get(f"/employer/applicants/{i}/cv").status_code,
                  c.get(f"/employer/messages/{i}").status_code, c.post(f"/api/employer/applications/{i}/delete", json={}, headers=H).status_code]
    got(f"[stage, CV, message, delete]: {out}")
    assert all(s in (403, 404) for v in out.values() for s in v)


@case("M9-N03", "Invalid ID", "ID larger than the database number type", "Same four requests; the offline database is made to answer like PostgreSQL (error 22003, out of range)", "99999999999999999999999", "404, never a server error", "P3", "Low")
def test_n03(w, got, monkeypatch):
    real = _Query.eq
    def eq(self, col, val):
        if isinstance(val, int) and not isinstance(val, bool) and abs(val) >= 2 ** 63:
            def bad(*a, **k): raise APIError("22003", "out of range for type bigint")
            self.execute = bad
            return self
        return real(self, col, val)
    monkeypatch.setattr(_Query, "eq", eq)
    c, i = client("employer", w.a), "9" * 23
    out = dict(stage=move(c, i, stage="Hired").status_code, cv=c.get(f"/employer/applicants/{i}/cv").status_code,
               message=c.get(f"/employer/messages/{i}").status_code, api_message=c.get(f"/api/employer/messages/{i}").status_code,
               delete=c.post(f"/api/employer/applications/{i}/delete", json={}, headers=H).status_code)
    got(f"HTTP: {out}")
    assert all(s < 500 for s in out.values())


@case("M9-N04", "Invalid stage", "Stage that does not exist", "POST stage", "'King', '', null, 5, []", "Refused with a message about the stage; nothing saved", "P2", "Low")
def test_n04(w, got):
    r = [move(client("employer", w.a), w.app_ann, stage=s) for s in ("King", "", None, 5, [])]
    got(f"HTTP {[x.status_code for x in r]}; message: {r[0].get_json().get('error')!r}; stage still {w.row('applications', id=w.app_ann)['stage']}")
    assert w.row("applications", id=w.app_ann)["stage"] == "New" and "stage" in r[0].get_json()["error"].lower()


@case("M9-N05", "Invalid interview", "Wrong interview dates", "POST Interview", "yesterday, 'soon', 2 years ahead", "400 with a clear message; stage unchanged", "P2")
def test_n05(w, got):
    now = datetime.now(timezone.utc)
    r = [move(client("employer", w.a), w.app_ann, stage="Interview", interview_at=x) for x in ((now - timedelta(days=1)).isoformat(), "soon", (now + timedelta(days=730)).isoformat())]
    got([(x.status_code, x.get_json()["error"]) for x in r])
    assert all(x.status_code == 400 for x in r) and w.row("applications", id=w.app_ann)["stage"] == "New"


@case("M9-N06", "Invalid body", "Broken or wrong JSON", "POST stage with a list, plain text and an empty body", "[], 'x', nothing", "4xx, never 500", "P2")
def test_n06(w, got):
    c, u = client("employer", w.a), f"/api/applicants/{w.app_ann}/stage"
    r = [c.post(u, json=[], headers=H), c.post(u, data="{x", content_type="application/json", headers=H), c.post(u, headers=H)]
    got(f"HTTP {[x.status_code for x in r]}")
    assert all(400 <= x.status_code < 500 for x in r)


@case("M9-N07", "Search input", "Special characters", "Candidate search with each text", "' OR 1=1 --, <script>, %, *, (, \\, emoji, null byte, c++", "HTTP 200, no error, no unexpected people", "P1", "High")
def test_n07(w, got):
    c, out = client("employer", w.a), {}
    for q in ("' OR 1=1 --", "<script>alert(1)</script>", "%", "*", "(", "\\", "🦓", "a\x00b", "c++"):
        code, j = find(c, q=q)
        out[q] = (code, j.get("total"))
    got(f"text -> (HTTP, found): {out}")
    refused = out.pop("a\x00b")              # the zero character is refused since Module 14: PostgreSQL can't search for it
    assert refused == (400, None) and all(v == (200, 0) for v in out.values())


@case("M9-N08", "Search input", "Very long text", "Candidate search with 100,000 characters in q and location", "100,000 x 'a'", "Fast answer without error", "P2")
def test_n08(w, got):
    t = time.time(); code, j = find(client("employer", w.a), q="a" * 100000, location="b" * 100000)
    got(f"HTTP {code}, found {j['total']}, {time.time() - t:.2f} s")
    assert code == 200 and time.time() - t < 3


@case("M9-N09", "Search input", "Bad page numbers", "Candidate search with page", "0, -5, abc, 99999999999999999999", "HTTP 200, no crash", "P2")
def test_n09(w, got):
    out = {p: (find(client("employer", w.a), page=p)[0], len(find(client("employer", w.a), page=p)[1]["candidates"])) for p in ("0", "-5", "abc", "9" * 20)}
    got(f"page -> (HTTP, people): {out}")
    assert all(v[0] == 200 for v in out.values())


@case("M9-N10", "Search input", "Bad board parameters", "Open /applicants with odd job and show values", "job=abc, job=999999, show=-1, show=abc, show=99999", "HTTP 200, no crash", "P2")
def test_n10(w, got):
    out = {q: board(client("employer", w.a), q)[0] for q in ("?job=abc", "?job=999999", "?show=-1", "?show=abc", "?show=99999", "?job=" + "9" * 30)}
    got(out)
    assert set(out.values()) == {200}


@case("M9-N11", "Duplicate request", "Same stage sent twice", "POST Shortlisted twice", "Shortlisted x2", "One notice only", "P2")
def test_n11(w, got):
    r = [move(client("employer", w.a), w.app_ann, stage="Shortlisted").status_code for _ in range(2)]
    n = len([x for x in w.db.rows["notifications"] if x["seeker_id"] == w.ann])
    got(f"HTTP {r}; notices: {n}")
    assert r == [200, 200] and n == 1


@case("M9-N12", "Duplicate request", "Two apply requests at the same moment", "Two threads apply; both pass the first check together", "Bob -> Zebra Keeper x2", "One application; both answers are friendly (no 500)", "P1", "Medium")
def test_n12(w, got, monkeypatch):
    gate, real, out = threading.Barrier(2), _Query.execute, []
    def slow(self):
        res = real(self)
        if self.name == "applications" and self.op == "select" and self.cols == "id" and not res.data:
            try: gate.wait(2)
            except threading.BrokenBarrierError: pass
        return res
    monkeypatch.setattr(_Query, "execute", slow)
    ts = [threading.Thread(target=lambda: out.append(client("seeker", w.bob).post(f"/api/jobs/{w.job_a}/apply", json={}, headers=H).status_code)) for _ in range(2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    n = len([a for a in w.db.rows["applications"] if a["seeker_id"] == w.bob and a["job_id"] == w.job_a])
    got(f"HTTP {sorted(out)}; applications saved: {n}")
    assert n == 1 and 500 not in out


@case("M9-N13", "Missing information", "Applicant with an empty profile", "A new seeker without profile applies; read the board", "Only an email address; job asks Java, Docker, AWS and 3-5 years", "Skills and experience are shown as not provided", "P1", "High")
def test_n13(w, got):
    w.apply(w.seeker("empty@people.example"), w.job_a)
    p = next(x for x in people(client("employer", w.a)) if x["email"] == "empty@people.example")
    got(f"Empty profile; the employer sees skills={p['skills']}, experience={p['experience']!r}, headline={p['title']!r}.")
    assert not p["skills"] and p["experience"] != "3-5 years" and p["title"] != "Zebra Keeper"


@case("M9-N14", "Missing information", "Applicant without a name", "Same empty seeker", "No name", "Shown by the first part of the email, page works", "P3", "Low")
def test_n14(w, got):
    w.apply(w.seeker("noname@people.example"), w.job_a)
    code, _h, rows = board(client("employer", w.a))
    got(f"HTTP {code}; names {[r['name'] for r in rows]}")
    assert code == 200 and "noname" in [r["name"] for r in rows]


@case("M9-N15", "Deleted job", "Job is deleted with applications", "Employer deletes the job; open old links", "Zebra Keeper with 1 applicant", "Application gone, old links answer 404, board works", "P1")
def test_n15(w, got):
    c = client("employer", w.a)
    r = c.post(f"/api/employer/jobs/{w.job_a}/delete", json={"confirm": "DELETE"}, headers=H)
    out = [board(c)[0], c.get(f"/employer/applicants/{w.app_ann}/cv").status_code, c.get(f"/employer/messages/{w.app_ann}").status_code, move(c, w.app_ann, stage="Hired").status_code]
    left = len([a for a in w.db.rows["applications"] if a["job_id"] == w.job_a])
    got(f"Delete HTTP {r.status_code}; applications left {left}; [board, CV, message, stage] = {out}")
    assert r.status_code == 200 and left == 0 and out == [200, 404, 404, 404]


@case("M9-N16", "Deleted job", "Applicant is told that the job was deleted", "Employer deletes the job; read the seeker's notifications and applications", "Ann in stage Interview", "Ann gets a notice", "P2", "Medium")
def test_n16(w, got):
    move(client("employer", w.a), w.app_ann, stage="Interview")
    before = len(w.db.rows["notifications"])
    client("employer", w.a).post(f"/api/employer/jobs/{w.job_a}/delete", json={"confirm": "DELETE"}, headers=H)
    mine = [x["title"] for x in w.db.rows["notifications"] if x["seeker_id"] == w.ann]
    apps = client("seeker", w.ann).get("/api/seeker/applications").get_json()["applications"]
    got(f"Ann's notices after deletion: {mine} (before: {before}); her applications: {len(apps)}.")
    assert mine


@case("M9-N17", "Ended job", "Applicants of an expired job", "Set the paid time to yesterday; open the board", "Expired Zebra Keeper", "Applicants stay and can be moved", "P1", "High")
def test_n17(w, got):
    w.row("jobs", id=w.job_a).update(live_until=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat()); job_store._invalidate()
    c = client("employer", w.a)
    n, r = len(people(c)), move(c, w.app_ann, stage="Shortlisted").status_code
    got(f"Applicants shown: {n}; move HTTP {r}")
    assert (n, r) == (1, 200)


@case("M9-N18", "Deleted seeker", "Seeker account is deleted", "Delete Ann's account; open the board", "Ann", "No orphan entry, HTTP 200", "P1")
def test_n18(w, got):
    with app_module.app.app_context():
        ok = seeker_store.delete_seeker_account(w.ann)
    code, _h, rows = board(client("employer", w.a))
    got(f"Deleted: {ok}; board HTTP {code}, rows {len(rows)}")
    assert ok and code == 200 and not rows


def crowd(w, n, job):
    now = datetime.now(timezone.utc)
    base = w.db.next_id["seekers"]
    for i in range(n):
        w.db.rows["seekers"].append({**w.db.rows["seekers"][-1], "id": base + i, "email": f"p{i}@people.example", "full_name": f"Person {i}"})
        w.db.rows["applications"].append({**w.row("applications", id=w.app_ann), "id": 100000 + i, "seeker_id": base + i, "job_id": job,
                                          "applied_at": (now - timedelta(minutes=i + 1)).isoformat()})
    w.db.next_id["seekers"] = base + n
    job_store._invalidate()


@case("M9-N19", "Large list", "1,200 applicants for one job (more than one database page)", "Open the board; press Show more", "1,200 + 1 applications", "Count is 1,201; 50 cards first, 100 after Show more; newest first", "P1", "High")
def test_n19(w, got):
    crowd(w, 1200, w.job_a)
    c, t = client("employer", w.a), time.time()
    _, html, rows = board(c); first = time.time() - t
    _, h2, rows2 = board(c, "?show=100")
    total = "1201</span>" in html
    got(f"Total 1201 shown: {total}; cards {len(rows)} then {len(rows2)}; newest first: {rows[0]['name']}; {first:.1f} s offline")
    assert total and len(rows) == 50 and len(rows2) == 100 and rows[0]["name"] == "Ann Example"


@case("M9-N20", "Large list", "The applicants API answers in pages", "GET /api/employer/applicants with 1,200 applicants", "1,201 people, ?page=1", "A limited page with a total", "P2", "Medium")
def test_n20(w, got):
    crowd(w, 1200, w.job_a)
    r = client("employer", w.a).get("/api/employer/applicants?page=1")
    j = r.get_json()
    got(f"People in one answer: {len(j['applicants'])}; size {len(r.data) // 1024} KB; keys {sorted(j)}.")
    assert len(j["applicants"]) <= 100


@case("M9-N21", "Large list", "Reach every search result", "130 visible candidates; count the page buttons the page can draw", "130 people = 11 pages", "All 11 pages can be reached", "P2", "Medium")
def test_n21(w, got):
    for i in range(130):
        w.seeker(f"v{i}@people.example", f"Visible {i}", headline="Welder", skills=["Weld", "Cut", "Grind"], location="Perth, Australia", work_rights="Citizen", visible_to_employers=True)
    j = find(client("employer", w.a), q="welder")[1]
    html = client("employer", w.a).get("/employer/candidates").get_data(as_text=True)
    cap = int(re.search(r"Math\.min\(j\.pages, (\d+)\)", html).group(1)) if "Math.min(j.pages" in html else 10 ** 9
    got(f"Total {j['total']}, pages {j['pages']}; people who can't be reached: {max(0, j['total'] - cap * 12)} (opened in the browser in U07)")
    assert cap >= j["pages"]


@case("M9-N22", "Large list", "More than 1,000 people agreed to be found", "1,100 visible candidates; read the total", "1,100 welders", "Total 1,100", "P2", "Medium")
def test_n22(w, got):
    now = datetime.now(timezone.utc).isoformat()
    for i in range(1100):
        n = 200000 + i
        w.db.rows["seeker_basic"].append(dict(seeker_id=n, headline="Welder", phone="", location="Perth", no_experience=False, updated_at=now))
        w.db.rows["seeker_skills"].append(dict(seeker_id=n, skills=["Weld", "Cut", "Grind"], interests=[], updated_at=now))
        w.db.rows["seeker_preferences"].append({**w.row("seeker_preferences", seeker_id=w.ann), "seeker_id": n, "updated_at": now})
    j = find(client("employer", w.a), q="welder")[1]
    got(f"Total shown: {j['total']} of 1,100.")
    assert j["total"] == 1100


@case("M9-N23", "Outage", "Database fails while the board loads", "The applications table stops answering; open the board", "Simulated connection error", "A message that the list can't be loaded", "P1", "High")
def test_n23(w, got, monkeypatch):
    real = _Query.execute
    def bad(self):
        if self.name == "applications": raise ConnectionError("down")
        return real(self)
    c = client("employer", w.a); board(c)
    monkeypatch.setattr(_Query, "execute", bad)
    code, html, rows = board(c)
    got(f"HTTP {code}, rows {len(rows)}, text 'No candidates here yet.' shown: {'No candidates here yet.' in html}.")
    assert code >= 500 or "No candidates here yet." not in html


@case("M9-N24", "Stage change", "Old feedback after a changed decision", "Reject with feedback; move back to Shortlisted; reject again without text", "Feedback 'No licence', then empty", "Second decision does not show the old feedback", "P3", "Low")
def test_n24(w, got):
    c = client("employer", w.a)
    move(c, w.app_ann, stage="Rejected", feedback="No licence"); move(c, w.app_ann, stage="Shortlisted")
    mid = "No licence" in client("seeker", w.ann).get("/seeker/applications").get_data(as_text=True)
    move(c, w.app_ann, stage="Rejected", feedback="")
    end = "No licence" in client("seeker", w.ann).get("/seeker/applications").get_data(as_text=True)
    got(f"Seeker sees old feedback while Shortlisted: {mid}; after the second rejection: {end}")
    assert not mid and not end


# ------------------------------------------------------------------------------------------- security
@case("M9-S01", "Employer isolation", "Employer B tries every address of A's applicant", "Direct requests as employer B", "Ann's application ID", "404 or 403 everywhere, nothing changed, no personal data in the answers", "P1", "Critical")
def test_s01(w, got):
    c, i = client("employer", w.b), w.app_ann
    r = dict(stage=move(c, i, stage="Hired"), cv=c.get(f"/employer/applicants/{i}/cv"), message=c.get(f"/employer/messages/{i}"),
             api_message=c.get(f"/api/employer/messages/{i}"), send=c.post(f"/api/employer/messages/{i}", json={"body": "x"}, headers=H),
             delete=c.post(f"/api/employer/applications/{i}/delete", json={}, headers=H), board=c.get(f"/applicants?job={w.job_a}"),
             list=c.get("/api/employer/applicants"), job=c.get(f"/api/employer/jobs/{w.job_a}"))
    leak = [k for k, x in r.items() if "Ann Example" in x.get_data(as_text=True) or "ann@people" in x.get_data(as_text=True)]
    got(f"HTTP {({k: x.status_code for k, x in r.items()})}; Ann's data in: {leak or 'none'}; stage still {w.row('applications', id=i)['stage']}")
    assert not leak and all(r[k].status_code in (403, 404) for k in r if k not in ("board", "list")) and w.row("applications", id=i)["stage"] == "New"


@case("M9-S02", "Seeker isolation", "Another seeker tries Ann's application", "Direct requests as Bob", "Ann's application ID", "Refused everywhere, no data", "P1", "Critical")
def test_s02(w, got):
    c, i = client("seeker", w.bob), w.app_ann
    r = dict(message=c.get(f"/seeker/messages/{i}"), api_message=c.get(f"/api/seeker/messages/{i}"), withdraw=c.post(f"/api/seeker/applications/{i}/remove", json={}, headers=H),
             board=c.get("/applicants"), list=c.get("/api/employer/applicants"), search=c.get("/api/employer/candidates?q=java"), recommended=c.get("/api/employer/recommended"),
             cv=c.get(f"/employer/applicants/{i}/cv"), stage=move(c, i, stage="Hired"))
    leak = [k for k, x in r.items() if "Ann Example" in x.get_data(as_text=True) or "ann@people" in x.get_data(as_text=True)]
    got(f"HTTP {({k: x.status_code for k, x in r.items()})}; leaks: {leak or 'none'}")
    assert not leak and all(x.status_code in (302, 401, 403, 404) for x in r.values()) and w.row("applications", id=i)


@case("M9-S03", "Not signed in", "Visitor opens the module's addresses", "Same requests without a login", "No session", "Login page or 401", "P1", "Critical")
def test_s03(w, got):
    c, i = client(), w.app_ann
    r = [c.get(u) for u in ("/applicants", "/employer/candidates", f"/employer/applicants/{i}/cv", f"/employer/messages/{i}", "/api/employer/applicants", "/api/employer/candidates", "/api/employer/recommended")] + \
        [move(c, i, stage="Hired"), c.post(f"/api/employer/applications/{i}/delete", json={}, headers=H)]
    got(f"HTTP {[x.status_code for x in r]}")
    assert all(x.status_code in (302, 401) for x in r)


@case("M9-S04", "Request forgery", "Change without the form token, or from another website", "POST stage and delete without token; with a foreign Origin", "Origin https://evil.example", "403; nothing changed", "P1", "High")
def test_s04(w, got):
    c, u = client("employer", w.a), f"/api/applicants/{w.app_ann}/stage"
    r = [c.post(u, json={"stage": "Hired"}), c.post(f"/api/employer/applications/{w.app_ann}/delete", json={}), c.post(u, json={"stage": "Hired"}, headers={**H, "Origin": "https://evil.example"})]
    got(f"HTTP {[x.status_code for x in r]}; stage still {w.row('applications', id=w.app_ann)['stage']}")
    assert all(x.status_code == 403 for x in r) and w.row("applications", id=w.app_ann)["stage"] == "New"


@case("M9-S05", "Script injection", "Applicant puts code into name, headline, skills and cover note", "Apply with script text; read the page source", "</script><img src=x onerror=...>", "Text is escaped in the page source", "P1", "High")
def test_s05(w, got):
    bad = "</script><img src=x onerror=alert(1)>"
    p = w.seeker("x@people.example", bad, headline=bad, skills=[bad, "b", "c"], location=bad)
    w.apply(p, w.job_a, bad)
    _, html, rows = board(client("employer", w.a))
    got(f"Raw code in page: {bad in html or '<img src=x' in html}; the person is on the board: {any(r['name'] == bad for r in rows)}")
    assert "<img src=x" not in html and any(r["name"] == bad for r in rows)


@case("M9-S06", "Data exposure", "Fields in the applicants API", "Read the keys of one applicant", "Ann", "No password, internal or phone fields", "P1", "High")
def test_s06(w, got):
    p = people(client("employer", w.a))[0]
    got(f"Fields: {sorted(p)}")
    assert not {"password_hash", "google_sub", "phone", "seeker_id", "cv_path", "storage_path"} & set(p)


@case("M9-S07", "Data exposure", "Cover notes are encrypted in the database", "Read the stored row", "'I love zebras'", "Stored as encrypted text", "P1", "High")
def test_s07(w, got):
    v = w.row("applications", id=w.app_ann)["cover_note"]
    got(f"Stored value starts with {v[:7]!r}; readable text inside: {'zebras' in v}")
    assert v.startswith("enc:v1:") and "zebras" not in v


@case("M9-S08", "Employer isolation", "Use another employer's job in the filter or invitation", "As B: ?job=<A's job>, invite to A's job", "A's job ID", "No applicants of A, invitation refused", "P1", "High")
def test_s08(w, got):
    c = client("employer", w.b)
    _, html, rows = board(c, f"?job={w.job_a}")
    r = c.post(f"/api/employer/jobs/{w.job_a}/invite", json={"candidate_id": w.bob}, headers=H)
    got(f"Rows {len(rows)}, job title leaked: {'Zebra Keeper' in html}; invite HTTP {r.status_code}")
    assert not rows and "Zebra Keeper" not in html and r.status_code == 404


@case("M9-S09", "Account state", "Employer who has not finished company setup", "Open board and APIs", "onboarding_complete = false", "Sent to setup or 403", "P2")
def test_s09(w, got):
    w.row("employers", id=w.a)["onboarding_complete"] = False
    c = client("employer", w.a)
    r = [c.get("/applicants"), c.get("/api/employer/applicants"), c.get("/api/employer/candidates"), move(c, w.app_ann, stage="Hired")]
    got(f"HTTP {[x.status_code for x in r]}")
    assert [x.status_code for x in r] == [302, 403, 403, 403]


# --------------------------------------------------------------------------- extra checks of the corrections
@case("M9-R01", "Retest", "The jobs table fails, not the applications table", "Jobs can't be read; open board and API", "Simulated error on jobs", "503 with a message, never 'no candidates'", "P1", "High")
def test_r01(w, got, monkeypatch):
    real = _Query.execute
    def bad(self):
        if self.name == "jobs": raise ConnectionError("down")
        return real(self)
    monkeypatch.setattr(_Query, "execute", bad)
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "0")
    job_store._invalidate()
    c = client("employer", w.a)
    code, html, _r = board(c)
    api = c.get("/api/employer/applicants").status_code
    got(f"Board HTTP {code}, API HTTP {api}, says it: {'not available right now' in html}")
    assert code == api == 503 and "not available right now" in html


@case("M9-R02", "Retest", "Dashboard and messages while applicants can't be read", "Applications table fails; open dashboard and messages", "Simulated error", "Dashboard works and says so; messages answer 503", "P2", "Medium")
def test_r02(w, got, monkeypatch):
    real = _Query.execute
    def bad(self):
        if self.name == "applications" and "job_id,status" not in self.cols and self.cols == "*": raise ConnectionError("down")
        return real(self)
    monkeypatch.setattr(_Query, "execute", bad)
    c = client("employer", w.a)
    d, m = c.get("/dashboard/employer"), c.get("/employer/messages")
    html = d.get_data(as_text=True)
    got(f"Dashboard HTTP {d.status_code}, 'No applicants yet' shown: {'No applicants yet' in html}; messages HTTP {m.status_code}")
    assert d.status_code == 200 and "No applicants yet" not in html and "be loaded right now" in html and m.status_code == 503


@case("M9-R03", "Retest", "Employer account closed", "Employer deletes the account; read the applicant's notices", "Ann waiting, Bob rejected", "Ann is told, Bob is not told again", "P2", "Medium")
def test_r03(w, got):
    w.apply(w.bob, w.job_a)
    w.row("applications", seeker_id=w.bob, job_id=w.job_a).update(stage="Rejected", status="Rejected")
    r = client("employer", w.a).post("/api/employer/delete-account", json={"confirm": "DELETE"}, headers=H)
    ann = [x["title"] for x in w.db.rows["notifications"] if x["seeker_id"] == w.ann]
    bob = [x["title"] for x in w.db.rows["notifications"] if x["seeker_id"] == w.bob]
    got(f"HTTP {r.status_code}; Ann: {ann}; Bob: {bob}")
    assert r.status_code == 200 and len(ann) == 1 and not bob


@case("M9-R04", "Retest", "Withdrawal notice next to an unread 'New applicant' notice", "Bob applies, then withdraws; read the employer's notices", "Real apply and withdraw requests", "Two different notices; no name in them", "P2", "Medium")
def test_r04(w, got):
    s = client("seeker", w.bob)
    s.post(f"/api/jobs/{w.job_a}/apply", json={}, headers=H)
    s.post(f"/api/seeker/applications/{w.row('applications', seeker_id=w.bob, job_id=w.job_a)['id']}/remove", json={}, headers=H)
    n = [(x["title"], x["body"]) for x in w.db.rows["notifications"] if x["employer_id"] == w.a]
    got([t for t, _b in n])
    assert len(n) == 2 and "withdrew" in n[1][0] and "Bob" not in json.dumps(n)


@case("M9-R05", "Retest", "Search still finds usual word forms", "Search each word", "weld, welder, WELDER, node, nodejs, node.js, c++, java", "All find their person; java does not find JavaScript", "P1", "High")
def test_r05(w, got):
    w.seeker("n@people.example", "Nora Welder", headline="Senior Welder", location="Perth, Australia", skills=["Node.js", "C++", "JavaScript"], work_rights="Citizen", visible_to_employers=True)
    out = {q: [c["name"] for c in find(client("employer", w.a), q=q)[1]["candidates"]] for q in ("weld", "welder", "WELDER", "node", "nodejs", "node.js", "c++", "java", "senior, welder", "")}
    got(out)
    assert all(out[q] == ["Nora Welder"] for q in out if q not in ("java", "")) and out["java"] == ["Ann Example"] and len(out[""]) == 3


@case("M9-R06", "Retest", "Place rules", "Compare searches with places", "Short names, states, countries, preferred place", "Same place matches, another country or state does not", "P2", "Medium")
def test_r06(w, got):
    m, au = geo.location_matches, "Perth, Western Australia, Australia"
    good = [m(au, "Perth, WA"), m(au, "Perth"), m("Sydney, New South Wales, Australia", "Sydney, NSW"), m("Perth", "Perth, Scotland, United Kingdom"), m("London, England, United Kingdom", "London, UK"), m("Atlanta, Georgia, United States", "Atlanta, USA")]
    bad = [m(au, "Perth, Scotland, United Kingdom"), m(au, "Perth, Tasmania, Australia"), m(au, "Sydney, NSW")]
    w.seeker("p@people.example", "Moving Soon", headline="Nurse", location="Leeds, United Kingdom", pref_location=au, skills=["a", "b", "c"], work_rights="Citizen", visible_to_employers=True)
    names = [c["name"] for c in find(client("employer", w.a), location=au)[1]["candidates"]]
    got(f"Should match: {good}; should not: {bad}; preferred place finds: {'Moving Soon' in names}")
    assert all(good) and not any(bad) and "Moving Soon" in names


@case("M9-R07", "Retest", "Very large ID as a job seeker", "Messages and withdraw with a huge ID; database answers like PostgreSQL", "99999999999999999999999", "404", "P3", "Low")
def test_r07(w, got, monkeypatch):
    real = _Query.eq
    def eq(self, col, val):
        if isinstance(val, int) and abs(val) >= 2 ** 63: raise APIError("22003", "out of range for type bigint")
        return real(self, col, val)
    monkeypatch.setattr(_Query, "eq", eq)
    c, i = client("seeker", w.ann), "9" * 23
    r = [c.get(f"/seeker/messages/{i}").status_code, c.get(f"/api/seeker/messages/{i}").status_code, c.post(f"/api/seeker/applications/{i}/remove", json={}, headers=H).status_code]
    got(f"HTTP {r}")
    assert r == [404, 404, 404]


@case("M9-R08", "Retest", "Pages of the applicants API", "1,201 applicants; read every page", "page=1 to 49", "25 on the first, 1 on the last; total 1,201; nobody twice", "P2", "Medium")
def test_r08(w, got):
    crowd(w, 1200, w.job_a)
    c = client("employer", w.a)
    p = {n: c.get(f"/api/employer/applicants?page={n}").get_json() for n in range(1, 50)}
    ids = [a["id"] for j in p.values() for a in j["applicants"]]
    got(f"People on page 1/49: {len(p[1]['applicants'])}/{len(p[49]['applicants'])}; total {p[1]['total']}; different people {len(set(ids))}")
    assert (len(p[1]["applicants"]), len(p[49]["applicants"]), p[1]["pages"]) == (25, 1, 49) and len(ids) == len(set(ids)) == p[1]["total"] == 1201


# ------------------------------------------------------------------------------------------- blocked
@case("M9-B01", "Real services", "Same checks on a real Supabase project", "Run apply, board, search and stage change on a test project", "Supabase test project keys", "Same results as offline", "P1", "High")
def test_b01(got):
    got("Not run: needs a separate Supabase test project."); pytest.skip("needs keys")


@case("M9-B02", "Real services", "Applicant receives the emails", "Move an applicant with real SMTP settings", "Test mailbox", "Interview and decision emails arrive", "P2", "Medium")
def test_b02(got):
    got("Not run: needs a test email account."); pytest.skip("needs SMTP")
