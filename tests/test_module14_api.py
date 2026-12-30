"""Module 14: JSON API. The Postman collection itself is run by test_api.py."""
import glob
import json
import re
import time

import pytest

import app as app_module
import job_store
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401

VALUES = (None, 5, -1, 1.5, True, [], {}, [1], [None], {"a": 1}, "x" * 9000, "\x00", "9" * 400, "\ud800", "1e999", 10 ** 30, float("inf"))
# Every field name that the server reads anywhere, so that a new one is tested too.
FIELDS = sorted({k for f in glob.glob("*.py") for k in re.findall(r"""(?:\.get\(|v\.text\(\w+, )["'](\w+)["']""", open(f, encoding="utf-8").read())}
                - {"confirm", "csrf_token"})


def rules():
    for rule in app_module.app.url_map.iter_rules():
        path = str(rule)
        if path.startswith("/api/") and not path.startswith("/api/admin/"):
            yield rule, path


def fill(w, rule, path, value=None):  # noqa: F811
    real = {"job_id": w.job_a, "application_id": w.app_ann, "role": "seeker", "section": "personal", "seeker_id": w.ann}
    for a in rule.arguments:
        path = re.sub(r"<[^>]*\b" + a + ">", str(value or real.get(a, 1)), path)
    return path


@pytest.fixture
def raw_errors(monkeypatch):
    monkeypatch.setitem(app_module.app.config, "TESTING", False)
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)
    import security
    monkeypatch.setattr(security, "too_often", lambda *a, **k: False)
    yield


@case("M14-F01", "Public", "List and details of jobs", "GET /api/jobs and /api/jobs/<id>", "Test world", "Only live jobs; no internal fields", "P1", "High")
def test_f01(w, got):  # noqa: F811
    r = client().get("/api/jobs").get_json()
    one = client().get(f"/api/jobs/{w.job_a}").get_json()["job"]
    private = {"employer_id", "views", "status", "live_until", "package"} & set(one)
    got(f"{r['total']} jobs; details {len(one)} fields; internal fields {private}")
    assert r["ok"] and r["total"] and not private


@case("M14-F02", "Public", "Paging adds up", "Read all pages of 130 jobs", "130 extra jobs", "Each job exactly once", "P2")
def test_f02(w, got):  # noqa: F811
    row = w.row("jobs", id=w.job_a)
    w.db.rows["jobs"] += [{**row, "id": 60000 + n, "title": f"Job {n}"} for n in range(130)]
    job_store._invalidate()
    seen, page = [], 1
    while True:
        r = client().get(f"/api/jobs?page={page}").get_json()
        if not r["jobs"]:
            break
        seen += [j["id"] for j in r["jobs"]]
        page += 1
    got(f"total {r['total']}; read {len(seen)}, different {len(set(seen))}, pages {page - 1}")
    assert r["total"] == len(seen) == len(set(seen))


@case("M14-F03", "Session", "Sign in, use, sign out", "Session token, sign in, profile, sign out, profile", "Ann", "200, 200, 200, 401", "P1", "High")
def test_f03(w, got):  # noqa: F811
    w.db.users["ann@people.example"] = "SynthPass123"
    c = app_module.app.test_client()
    t = c.get("/api/session").get_json()["csrf_token"]
    a = c.post("/api/seeker/login", json={"email": "ann@people.example", "password": "SynthPass123"}, headers={"X-CSRF-Token": t})
    t = a.get_json().get("csrf_token", "")
    b = c.get("/api/seeker/profile").status_code
    d = c.post("/api/logout", json={}, headers={"X-CSRF-Token": t}).status_code
    e = c.get("/api/seeker/profile")
    got(f"{a.status_code}, {b}, {d}, {e.status_code} {e.is_json}")
    assert [a.status_code, b, d, e.status_code] == [200, 200, 200, 401] and e.is_json


@case("M14-F04", "Documentation", "Every address is described", "Compare docs/API.md with the server, both ways", "docs/API.md", "Same addresses on both sides", "P2")
def test_f04(got):
    plain = lambda path: re.sub(r"<[^>]*>|\{[^}]*\}", "*", path)  # noqa: E731
    server = {f"{m} {plain(path)}" for rule, path in rules() for m in rule.methods & {"GET", "POST", "PUT", "DELETE"}}
    server = {x.replace("/seeker/messages", "/*/messages").replace("/employer/messages", "/*/messages") for x in server}
    try:
        written = {plain(x) for x in re.findall(r"`((?:GET|POST|PUT|DELETE) /api/[^`]+)`", open("docs/API.md", encoding="utf-8").read())}
    except FileNotFoundError:
        written = set()
    got(f"{len(server)} on the server; not described {sorted(server - written)[:5]} ({len(server - written)}); described but missing {sorted(written - server - {'GET /api/session'})}")
    assert server == written


@case("M14-N01", "Broken input", "Every API with wrong data", "17 kinds of wrong values in every field, as visitor, seeker and employer", "null, numbers, lists, objects, 9,000 letters, infinity, a broken letter", "4xx answers, never a server error", "P1", "High")
def test_n01(w, got, raw_errors):  # noqa: F811
    bad, total, busy = [], 0, set()
    for role in (None, "seeker", "employer"):
        for rule, path in rules():
            if path.endswith(("logout", "/delete")) or "account" in path:
                continue
            for method in rule.methods & {"POST", "PUT"}:
                c = client(role, w.ann if role == "seeker" else w.a) if role else client()
                for value in VALUES:
                    r = c.open(fill(w, rule, path), method=method, data=json.dumps({f: value for f in FIELDS}), content_type="application/json", headers=H)
                    total += 1
                    if r.status_code == 503:
                        busy.add(path)
                    if r.status_code >= 500 and r.status_code != 503:
                        bad.append((role, method, path, str(value)[:9], r.status_code))
                for body, kind in ((b"{", "application/json"), (b"[]", "application/json"), (b"null", "application/json"), (b"<a/>", "text/xml"), (b"\xff\xfe", "application/json"), (b"[" * 90000, "application/json")):
                    r = c.open(fill(w, rule, path), method=method, data=body, content_type=kind, headers=H)
                    total += 1
                    if r.status_code >= 500 and r.status_code != 503:
                        bad.append((role, method, path, body[:6], r.status_code))
    got(f"{total} requests; server errors {len(bad)}: {sorted({f'{b[1]} {b[2]} ({b[3]})' for b in bad})[:12]}; 503 (a service that is not set up here): {sorted(busy)}")
    assert not bad


@case("M14-N02", "Broken input", "One wrong field at a time when posting a job", "A good job form with one field wrong", "12 fields x 17 values", "201 or 4xx, never a server error", "P1", "High")
def test_n02(w, got, raw_errors):  # noqa: F811
    good = {"title": "Nurse", "description": "Care for people. " * 5, "location": "Perth, Western Australia, Australia", "industry": "Technology", "type": "Full-time", "mode": "On-site",
            "experience": "1-3 years", "salary_min": 60000, "salary_max": 70000, "responsibilities": "Care", "requirements": "Care", "skills": "Care"}
    c, out, bad = client("employer", w.a), {}, []
    ok = c.post("/api/post-job", json=good, headers=H).status_code
    for field in [*good, "benefits", "closing_date", "questions"]:
        for value in VALUES:
            r = c.post("/api/post-job", data=json.dumps({**good, field: value}), content_type="application/json", headers=H)
            out[r.status_code] = out.get(r.status_code, 0) + 1
            if r.status_code >= 500:
                bad.append((field, str(value)[:9]))
    got(f"Good form HTTP {ok}; answers {out}; crashes {bad[:10]}")
    assert ok in (200, 201) and not bad


@case("M14-N03", "Broken input", "Wrong search values in the address", "Every GET with wrong page, salary, dates", "page=0, -1, x, 9e99, 10^30; salary=-1; type=x", "200 or 4xx in JSON", "P1", "Medium")
def test_n03(w, got, raw_errors):  # noqa: F811
    bad, total = [], 0
    for role in (None, "seeker", "employer"):
        c = client(role, w.ann if role == "seeker" else w.a) if role else client()
        for rule, path in rules():
            if "GET" not in rule.methods:
                continue
            for value in ("0", "-1", "x", "9e99", "9" * 30, "%00", "%F0%9F%98%80", "a" * 3000, "%27%3B--", "nan"):
                r = c.get(fill(w, rule, path) + "?" + "&".join(f"{k}={value}" for k in ("page", "q", "salary", "location", "type", "after", "country", "limit", "stage", "job", "experience", "keyword")))
                total += 1
                if r.status_code >= 500 or (r.status_code != 302 and not r.is_json):
                    bad.append((path, value[:8], r.status_code, r.is_json))
    got(f"{total} requests; problems {sorted({(b[0], b[2], b[3]) for b in bad})}")
    assert not bad


@case("M14-N04", "Errors", "Errors are JSON", "Unknown address, wrong method, not signed in, too large", "/api/nothing; DELETE /api/jobs; /api/seeker/profile; 30 MB", "404, 405, 401, 413 in JSON with ok=false", "P1", "Medium")
def test_n04(w, got, raw_errors):  # noqa: F811
    c = client()
    rs = [c.get("/api/nothing"), c.delete("/api/jobs", headers=H), c.get("/api/seeker/profile"), c.post("/api/seeker/login", data=b"x" * 30_000_000, content_type="application/json", headers=H)]
    got([(r.status_code, r.is_json and r.get_json().get("ok")) for r in rs])
    assert [r.status_code for r in rs] == [404, 405, 401, 413] and all(r.is_json and r.get_json()["ok"] is False for r in rs)


@case("M14-N05", "Failure", "Database is down", "Job list, one job, signed-in list while the database fails", "Simulated error, nothing in memory", "503 in JSON; not an empty list or 404", "P1", "High")
def test_n05(w, got, raw_errors, monkeypatch):  # noqa: F811
    from tests.fake_supabase import _Query
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "0")
    def bad(self): raise ConnectionError("down")
    monkeypatch.setattr(_Query, "execute", bad)
    job_store._cache.update({k: (0 if isinstance(x, (int, float)) else None) for k, x in job_store._cache.items()})
    c = client()
    rs = [c.get("/api/jobs"), c.get(f"/api/jobs/{w.job_a}"), c.get("/jobs"), c.get(f"/jobs/{w.job_a}")]
    got([(r.status_code, r.is_json and r.get_json().get("total")) for r in rs])
    monkeypatch.undo()
    job_store._invalidate()
    assert [r.status_code for r in rs] == [503] * 4 and rs[0].is_json


@case("M14-P01", "Performance", "Job list with 10,000 jobs", "Search 20 times", "10,000 jobs", "Under 0.5 s each offline", "P2")
def test_p01(w, got):  # noqa: F811
    row = w.row("jobs", id=w.job_a)
    w.db.rows["jobs"] += [{**row, "id": 60000 + n, "title": f"Job {n}"} for n in range(10000)]
    job_store._invalidate()
    c = client(); c.get("/api/jobs")
    t = time.time()
    for n in range(20):
        c.get(f"/api/jobs?q=job {n}")
    each = (time.time() - t) / 20
    got(f"{each:.3f} s each")
    assert each < 0.5


@case("M14-S01", "Security", "Every change needs the form token", "POST/PUT/DELETE without the token, signed in", "All non-admin APIs", "400/403, nothing changes", "P1", "Critical")
def test_s01(w, got):  # noqa: F811
    before, out = json.dumps(w.db.rows, default=str, sort_keys=True), {}
    for role, me in (("seeker", w.ann), ("employer", w.a)):
        for rule, path in rules():
            for m in rule.methods & {"POST", "PUT", "DELETE"}:
                c = client(role, me)
                r = c.open(fill(w, rule, path), method=m, json={"stage": "Hired", "body": "x"})
                if r.status_code < 400:
                    out[path] = r.status_code
    changed = before != json.dumps(w.db.rows, default=str, sort_keys=True)
    got(f"Accepted without token: {out}; data changed {changed}")
    assert not changed and not [p for p in out if "stripe" not in p and "webhook" not in p]


@case("M14-S02", "Security", "Other people's data", "Bob and employer B ask for Ann's and employer A's records", "All addresses with an id", "No name, note or job of the other", "P1", "Critical")
def test_s02(w, got):  # noqa: F811
    before, leaks = json.dumps([w.row("applications", id=w.app_ann), w.row("jobs", id=w.job_a), w.row("seekers", id=w.ann)], default=str, sort_keys=True), []
    for role, me in (("seeker", w.bob), ("employer", w.b)):
        for rule, path in rules():
            if not rule.arguments:
                continue
            for m in rule.methods & {"GET", "POST", "PUT", "DELETE"}:
                r = client(role, me).open(fill(w, rule, path), method=m, json=None if m == "GET" else {"stage": "Hired", "body": "x", "note": "x"}, headers=H)
                if "Ann Example" in r.get_data(as_text=True) or "ann@people" in r.get_data(as_text=True):
                    leaks.append((role, path))
    after = json.dumps([w.row("applications", id=w.app_ann), w.row("jobs", id=w.job_a), w.row("seekers", id=w.ann)], default=str, sort_keys=True)
    got(f"Leaks {leaks}; other people's records changed {before != after}")
    assert not leaks and before == after


@case("M14-S03", "Security", "Answers may not be stored or read by other sites", "Headers of a private answer", "Origin: https://evil.example", "no-store, no access for other sites, nosniff", "P1", "High")
def test_s03(w, got):  # noqa: F811
    r = client("seeker", w.ann).get("/api/seeker/profile", headers={"Origin": "https://evil.example"})
    got({k: r.headers.get(k) for k in ("Cache-Control", "Access-Control-Allow-Origin", "X-Content-Type-Options")})
    assert "no-store" in r.headers["Cache-Control"] and "Access-Control-Allow-Origin" not in r.headers and r.headers["X-Content-Type-Options"] == "nosniff"


@case("M14-S04", "Security", "Every private API answers a visitor with 401/403 in JSON", "All APIs without signing in", "All seeker and employer addresses", "No 200, no redirect", "P1", "High")
def test_s04(w, got):  # noqa: F811
    odd = []
    for rule, path in rules():
        if "/seeker/" in path or "/employer/" in path or "unread" in path:
            if path.endswith(("login", "register")) or "<any" in path:
                continue
            for m in rule.methods & {"GET", "POST", "PUT", "DELETE"}:
                r = client().open(fill(w, rule, path), method=m, json=None if m == "GET" else {}, headers=H)
                if r.status_code not in (401, 403) or not r.is_json:
                    odd.append((m, path, r.status_code))
    got(f"Other answers: {odd}")
    assert not odd


@case("M14-N06", "Broken input", "Characters that PostgreSQL can't store", "Zero character and half an emoji in profile, job, message, search and address", r"\u0000, \ud800, %00", "Removed or refused with 4xx; the rest of the text is kept", "P1", "High")
def test_n06(w, got, raw_errors):  # noqa: F811
    out = {}
    seeker, employer = client("seeker", w.ann), client("employer", w.a)
    send = lambda c, path, body: c.post(path, data=json.dumps(body), content_type="application/json", headers=H).status_code  # noqa: E731
    for name, bad in (("zero", "Hello\x00 you"), ("half emoji", "Hello\ud800 you")):
        out[name] = [send(seeker, f"/api/seeker/messages/{w.app_ann}", {"body": bad}), send(employer, f"/api/applicants/{w.app_ann}/note", {"note": bad}),
                     send(seeker, "/api/seeker/profile/basic", {"full_name": bad, "headline": bad, "phone": "0400000000", "location": bad, "summary": bad}),
                     send(seeker, "/api/seeker/resume", {"content": bad}), send(client(), "/api/seeker/login", {"email": bad, "password": bad})]
    out["address"] = [client().get("/jobs?q=a%00b").status_code, client().get("/api/jobs?q=a%00b").status_code]
    kept = [m["body"] for m in w.db.rows["messages"]]
    got(f"{out}; {len(kept)} messages saved")
    assert all(c < 500 for cs in out.values() for c in cs) and out["zero"][0] == out["half emoji"][0] == 201


@case("M14-N07", "Broken input", "A job with a salary of A$0 or wrong kinds of text", "Post a job with salary 0 to 0, then with a list as title", "0/0; title=[1]", "400 with a clear reason", "P2", "Low")
def test_n07(w, got):  # noqa: F811
    good = {"title": "Nurse", "description": "Care for people. " * 5, "location": "Perth, Western Australia, Australia", "industry": "Technology", "type": "Full-time", "mode": "On-site",
            "experience": "1-3 years", "salary_min": 60000, "salary_max": 70000, "responsibilities": "Care", "requirements": "Care", "skills": "Care"}
    c = client("employer", w.a)
    a, b = c.post("/api/post-job", json={**good, "salary_min": 0, "salary_max": 0}, headers=H), c.post("/api/post-job", json={**good, "title": [1]}, headers=H)
    got(f"HTTP {a.status_code} {a.get_json().get('error')}; HTTP {b.status_code} {b.get_json().get('error')}")
    assert a.status_code == b.status_code == 400
