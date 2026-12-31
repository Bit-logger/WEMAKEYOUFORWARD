"""Module 16: security and the server. Admin sign-in is tested in test_admin_auth_system.py, uploads in test_cybersecurity.py."""
import os
import re
import subprocess
import sys

import pytest

import app as app_module
import auth_common
import matching
import runtime_config
import validators
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401

EVIL = "<img src=x onerror=alert(1)>\"'><script>alert(1)</script>"


def sign_in(w, role="seeker", mail="ann@people.example"):  # noqa: F811
    w.db.users[mail] = "SynthPass123"
    c = app_module.app.test_client()
    t = c.get("/api/session").get_json()["csrf_token"]
    r = c.post(f"/api/{role}/login", json={"email": mail, "password": "SynthPass123"}, headers={"X-CSRF-Token": t})
    return c, r.get_json()["csrf_token"]


def pages(w):  # noqa: F811
    """(client, address) of every page a visitor, a job seeker and an employer can open without extra values."""
    real = {"job_id": w.job_a, "application_id": w.app_ann, "slug": "acme-test", "key": "acme-test", "role": "seeker", "section": "basic"}
    for role, me in ((None, None), ("seeker", w.ann), ("employer", w.a)):
        for rule in app_module.app.url_map.iter_rules():
            path = str(rule)
            if "GET" not in rule.methods or path.startswith(("/api/", "/static", "/" + app_module.ADMIN_PATH)) or "logout" in path or "skip" in path:
                continue
            for a in rule.arguments:
                path = re.sub(r"<[^>]*\b" + a + ">", str(role if a == "role" and role else real.get(a, 1)), path)
            yield role, me, path


@case("M16-F01", "Server", "Health addresses", "GET /healthz and /readyz; /readyz while the database is down", "Load balancer checks", "200, 200, then 503; no details", "P1", "Medium")
def test_f01(got, monkeypatch):
    import db
    c = client()
    a, b = c.get("/healthz"), c.get("/readyz")
    monkeypatch.setitem(app_module._ready, "ok", True)
    monkeypatch.setitem(app_module._ready, "at", -1e9)
    monkeypatch.setattr(db, "get_db", lambda: (_ for _ in ()).throw(ConnectionError("secret-host down")))
    d = c.get("/readyz")
    got(f"{a.status_code}, {b.status_code}, {d.status_code} {d.get_data(as_text=True).strip()}")
    monkeypatch.setitem(app_module._ready, "at", -1e9)
    assert (a.status_code, b.status_code, d.status_code) == (200, 200, 503) and "secret-host" not in d.get_data(as_text=True)


@case("M16-F02", "Server", "An unsafe production start is refused", "Check settings: no keys; short key; Key Vault text", "ADMIN_ENV=production", "Named problems, never a value", "P1", "High")
def test_f02(got, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL")
    monkeypatch.setenv("SECRET_KEY", "short-value-123")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "@Microsoft.KeyVault(SecretUri=x)")
    errors, _w = runtime_config.problems()
    got(errors)
    assert len(errors) == 3 and "short-value-123" not in " ".join(errors)


@case("M16-F03", "Views", "Refreshing does not add views", "Same visitor opens a job 5 times; another visitor once", "Job A", "2 views", "P2", "Low")
def test_f03(w, got):  # noqa: F811
    one, two = client(), client()
    before = w.row("jobs", id=w.job_a)["views"]
    for _ in range(5):
        one.get(f"/jobs/{w.job_a}")
    two.get(f"/jobs/{w.job_a}")
    n = w.row("jobs", id=w.job_a)["views"] - before
    got(f"Views counted: {n}")
    assert n == 2


@case("M16-F04", "Matching", "Skills are whole words", "Job asks for Java, C, R; the profile has JavaScript, 'architect' and Node.js", "matching.score_job", "Java, C and R do not match; NodeJS does", "P2", "Medium")
def test_f04(got):
    job = {"tags": ["Java", "C", "R", "NodeJS", "C++"], "title": "Dev", "location": "Perth", "mode": "On-site", "type": "Full-time"}
    profile = {"headline": "JavaScript architect", "skills": ["Cooking"], "interests": [], "experience": [{"title": "Developer", "description": "Built Node.js services, C++ tools"}], "education": []}
    _s, found = matching.score_job(job, profile)
    got(f"Matched: {found}")
    assert found == ["NodeJS", "C++"]


@case("M16-N01", "Redirects", "The 'next' address can't lead to another website", "Sign in with next= 12 tricky values", r"//evil, /\evil, /<tab>/evil, https://evil, javascript:", "Only addresses of this site", "P1", "High")
def test_n01(w, got):  # noqa: F811
    from urllib.parse import quote
    bad, out = ["//evil.example", "/\\evil.example", "/\t/evil.example", "/\n/evil.example", "/\r/evil.example", "https://evil.example", "javascript:alert(1)", " //evil.example",
                "/%09/evil.example\t", "/a\r\nSet-Cookie: x=1", "\x01//evil.example", "/\x0b/evil.example"], {}
    w.db.users["ann@people.example"] = "SynthPass123"
    app_module.app.config["TESTING"] = False
    app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
    for value in bad:
        c = app_module.app.test_client()
        t = c.get("/api/session").get_json()["csrf_token"]
        r = c.post("/seeker/login?next=" + quote(value), data={"email": "ann@people.example", "password": "SynthPass123", "csrf_token": t, "next": value})
        where = re.sub(r"[\t\r\n]", "", r.headers.get("Location", ""))
        if r.status_code >= 500 or re.match(r"^\s*([/\\]{2}|https?:|javascript)", where) or "Set-Cookie: x" in str(r.headers):
            out[value] = (r.status_code, where)
    good = auth_common.safe_next("/jobs?q=a b&x=1#top")
    got(f"Problems: {out}; a normal address is kept: {good}")
    assert not out and good


@case("M16-S01", "Browser protection", "No inline script can run on any page", "Open every page; read the policy; look for handlers and scripts without this page's nonce", "All pages of visitor, job seeker and employer", "script-src without unsafe-inline; no onclick=; every inline script has the nonce", "P1", "High")
def test_s01(w, got):  # noqa: F811
    problems, n = set(), 0
    for role, me, path in pages(w):
        r = (client(role, me) if role else client()).get(path)
        if r.status_code != 200 or "text/html" not in r.headers["Content-Type"]:
            continue
        n += 1
        html, policy = r.get_data(as_text=True), r.headers["Content-Security-Policy"]
        script = next(x for x in policy.split("; ") if x.startswith("script-src"))
        nonce = (re.search(r"'nonce-([^']+)'", script) or [None, None])[1]
        if "unsafe-inline" in script or not nonce:
            problems.add("policy allows inline scripts")
        body = re.sub(r"<script.*?</script>", "", html, flags=re.S)
        problems |= {f"{path}: {m}" for m in re.findall(r"<[^>]*\s(on[a-z]+)=[\"']", body)}
        for tag in re.findall(r"<script\b[^>]*>", html):
            if " src=" not in tag and "application/" not in tag and f'nonce="{nonce}"' not in tag:
                problems.add(f"{path}: script without nonce")
    # jobs.js is an old file that no page loads.
    js = [f for f in os.listdir("static/js") if f.endswith(".js") and f != "jobs.js" and re.search(r"\son(click|error|load|change|submit)=\\?[\"']", open("static/js/" + f, encoding="utf-8").read())]
    got(f"{n} pages; problems {len(problems)}: {sorted(problems)[:4]}; scripts that write handlers {js}")
    assert n > 40 and not problems and not js


@case("M16-S02", "Sign out", "A copied cookie is useless after signing out", "Copy the cookie; sign out; use the copy", "Seeker by page, employer by page, seeker by API", "Signed out everywhere for this sign-in; other sign-ins stay", "P1", "High")
def test_s02(w, got):  # noqa: F811
    out = {}
    for name, role, mail, page, leave in (("seeker", "seeker", "ann@people.example", "/seeker/applications", "/seeker/logout"), ("employer", "employer", "a@acme-test.example", "/dashboard/employer", "/employer/logout"),
                                          ("api", "seeker", "bob@people.example", "/seeker/applications", "/api/logout")):
        c, token = sign_in(w, role, mail)
        other, _t = sign_in(w, role, mail)
        thief = app_module.app.test_client()
        thief.set_cookie("session", c.get_cookie("session").value)
        before = thief.get(page).status_code
        r = c.post(leave, json={}, headers={"X-CSRF-Token": token}) if name == "api" else c.post(leave, data={"csrf_token": token})
        if r.status_code == 405:
            r = c.get(leave)
        thief.set_cookie("session", thief.get_cookie("session").value)
        out[name] = (before, r.status_code, thief.get(page).status_code, other.get(page).status_code)
    got(f"(copy before, sign out, copy after, other device): {out}")
    assert all(x[0] == 200 and x[2] == 302 and x[3] == 200 for x in out.values())


@case("M16-S03", "Limits", "The helper's limit can't be avoided", "60 questions, each with the first cookie", "Old session cookie sent again", "429 after the limit", "P2", "Medium")
def test_s03(w, got):  # noqa: F811
    codes = []
    for _ in range(60):
        codes.append(client("seeker", w.ann).post("/api/chat", json={"message": "hello"}, headers=H).status_code)
    got(f"Answered {codes.count(200)}, refused {codes.count(429)}")
    assert 0 < codes.count(200) <= 30 and codes[-1] == 429


@case("M16-S04", "Passwords", "Well-known passwords are refused", "password1, Passw0rd, qwerty123, abc12345, jobflex2026", "New passwords", "Refused with a reason; a long own phrase is fine", "P1", "Medium")
def test_s04(got):
    out = {p: validators.validate_new_password(p) for p in ("password1", "Passw0rd", "qwerty123", "abc12345", "letmein1", "Welcome123", "jobflex2026", "11111111a")}
    ok = [validators.validate_new_password(p) for p in ("green-river-77-boat", "SynthPass123", "Tr0ub4dor&3x")]
    got(f"Accepted: {[p for p, e in out.items() if not e]}; good ones refused: {[x for x in ok if x]}")
    assert all(out.values()) and not any(ok)


@case("M16-S05", "Accounts", "One-day mailboxes", "Register with 5 throw-away addresses as job seeker and employer", "mailinator, yopmail, guerrillamail, tempmail, sharklasers", "Refused with a reason", "P2", "Low")
def test_s05(got):
    names = ["mailinator.com", "yopmail.com", "guerrillamail.com", "tempmail.com", "sharklasers.com"]
    c = client()
    out = {d: (c.post("/api/seeker/register", json={"full_name": "A B", "email": f"x@{d}", "password": "green-river-77"}, headers=H).status_code, validators.is_company_email(f"x@{d}")) for d in names}
    got(out)
    assert all(x == (422, False) for x in out.values())


@case("M16-S06", "Demo mode", "Test shortcuts are off unless this is a developer's computer", "Start as a web server without any production setting, then as 'python app.py', then with JOBFLEX_DEMO_MODE=1", "New process each time", "Off, on, on", "P1", "Critical")
def test_s06(got):
    env = {k: x for k, x in os.environ.items() if k not in ("JOBFLEX_DEMO_MODE", "JOBFLEX_LOCAL", "ADMIN_ENV", "WEBSITE_SITE_NAME", "SESSION_COOKIE_SECURE", "FLASK_RUN_FROM_CLI")}
    run = lambda **more: subprocess.run([sys.executable, "-B", "-c", "import auth_common; print(auth_common.demo_enabled())"], env={**env, **more}, capture_output=True, text=True).stdout.strip()  # noqa: E731
    out = [run(), run(JOBFLEX_LOCAL="1"), run(JOBFLEX_DEMO_MODE="1"), run(JOBFLEX_LOCAL="1", WEBSITE_SITE_NAME="x")]
    got(f"server {out[0]}, python app.py {out[1]}, switched on {out[2]}, Azure {out[3]}")
    assert out == ["False", "True", "True", "False"]


@case("M16-S07", "Cookies", "Session cookie and page headers", "Sign in over https with SESSION_COOKIE_SECURE=1", "Set-Cookie; headers", "HttpOnly, SameSite, Secure; new session at sign-in; HSTS, nosniff, frame and referrer rules", "P1", "High")
def test_s07(w, got, monkeypatch):  # noqa: F811
    monkeypatch.setitem(app_module.app.config, "SESSION_COOKIE_SECURE", True)
    w.db.users["ann@people.example"] = "SynthPass123"
    c = app_module.app.test_client()
    base = "https://localhost"
    t = c.get("/api/session", base_url=base).get_json()["csrf_token"]
    r = c.post("/api/seeker/login", json={"email": "ann@people.example", "password": "SynthPass123"}, headers={"X-CSRF-Token": t}, base_url=base)
    cookie = r.headers["Set-Cookie"]
    heads = {k: r.headers.get(k) for k in ("Strict-Transport-Security", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy", "Permissions-Policy")}
    got(f"{cookie.split(';', 1)[1]}; new token {r.get_json()['csrf_token'] != t}; {heads}; server header {r.headers.get('Server')}")
    assert all(x in cookie for x in ("HttpOnly", "SameSite=Lax", "Secure")) and r.get_json()["csrf_token"] != t and all(heads.values())


@case("M16-S08", "XSS", "Harmful text in every field", "Script text as name, headline, job, company, note, message, review; open every page", "<img onerror> and <script>", "Shown as text on every page", "P1", "Critical")
def test_s08(w, got):  # noqa: F811
    evil = w.seeker("evil@people.example", EVIL, headline=EVIL, location=EVIL, skills=[EVIL, "a", "b"], work_rights="Citizen", visible_to_employers=True)
    w.apply(evil, w.job_a, EVIL)
    w.row("jobs", id=w.job_a).update({"title": EVIL, "about_role": EVIL, "location": EVIL, "tags": [EVIL], "responsibilities": [EVIL], "requirements": [EVIL], "benefits": [EVIL]})
    import job_store
    job_store._invalidate()
    client("seeker", w.ann).post(f"/api/seeker/messages/{w.app_ann}", json={"body": EVIL}, headers=H)
    client("employer", w.a).post(f"/api/applicants/{w.app_ann}/note", json={"note": EVIL}, headers=H)
    bad, n = set(), 0
    for role, me, path in pages(w):
        r = (client(role, me) if role else client()).get(path)
        n += 1
        if r.status_code >= 500 or ("text/html" in r.headers["Content-Type"] and re.search(r"<img src=x|<script>alert", r.get_data(as_text=True))):
            bad.add((path, r.status_code))
    got(f"{n} pages; text ran as code or crashed on: {sorted(bad)}")
    assert not bad


@case("M16-S09", "Sign in", "Guessing passwords", "6 wrong passwords, then the right one", "One account", "Locked for 15 minutes; same text for unknown accounts", "P1", "High")
def test_s09(w, got):  # noqa: F811
    w.db.users["ann@people.example"] = "SynthPass123"
    c = client()
    login = lambda mail, p: c.post("/api/seeker/login", json={"email": mail, "password": p}, headers=H).get_json().get("error")  # noqa: E731
    unknown = login("nobody@people.example", "x1234567")
    texts = [login("ann@people.example", "wrong1234") for _ in range(6)] + [login("ann@people.example", "SynthPass123")]
    got(f"Wrong: {texts[0]!r}; unknown account: {unknown!r}; right password after 6 wrong ones: {texts[-1]!r}")
    assert texts[0] == unknown and "Too many" in texts[-1]


@case("M16-B01", "Real services", "The real server on the internet", "TLS certificate, Azure/Cloudflare settings, email delivery, outside penetration test", "Staging address", "No finding", "P1", "High")
def test_b01(got):
    got("Not run: needs a staging site on Azure with https and a test mailbox.")
    pytest.skip("needs a staging site")
