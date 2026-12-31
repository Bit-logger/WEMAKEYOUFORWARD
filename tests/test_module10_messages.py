"""Module 10: messages and notifications. Offline database, invented people only."""
import io
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import app as app_module
import auth_common
import inbox
import job_store
from tests.fake_supabase import _Query
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401  (got and w are fixtures)

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 60


def send(c, role, i, body, **kw):
    return c.post(f"/api/{role}/messages/{i}", json={"body": body}, headers=kw.get("headers", H))


def form(c, role, i, body="", file=None, token="tok"):
    data = {"body": body, "csrf_token": token}
    if file:
        data["file"] = (io.BytesIO(file[0]), file[1])
    return c.post(f"/{role}/messages/{i}", data=data, content_type="multipart/form-data")


def thread(c, role, i, q=""):
    r = c.get(f"/api/{role}/messages/{i}{q}")
    return r.status_code, r.get_json()


def notes(w, **match):
    return [n for n in w.db.rows["notifications"] if all(n.get(k) == x for k, x in match.items())]


@case("M10-F01", "Messaging", "Employer and seeker write to each other", "Send from both sides; read on both sides", "Hello / Hi", "Same history on both sides, right order and sender", "P1", "High")
def test_f01(w, got):
    a, s, i = client("employer", w.a), client("seeker", w.ann), w.app_ann
    codes = [send(a, "employer", i, "Hello").status_code, send(s, "seeker", i, "Hi").status_code]
    left, right = ([(m["sender"], m["body"]) for m in thread(c, r, i)[1]["messages"]] for c, r in ((a, "employer"), (s, "seeker")))
    got(f"HTTP {codes}; employer reads {left}; seeker reads {right}")
    assert codes == [201, 201] and left == right == [("employer", "Hello"), ("seeker", "Hi")]


@case("M10-F02", "Messaging", "Message text is encrypted in the database", "Read the stored row and the notification", "Secret words", "Encrypted; the notification does not repeat the text", "P1", "High")
def test_f02(w, got):
    send(client("employer", w.a), "employer", w.app_ann, "Secret words")
    row, note = w.db.rows["messages"][0]["body"], json.dumps(notes(w, seeker_id=w.ann))
    got(f"Stored: {row[:7]}...; text in notification: {'Secret' in note}")
    assert row.startswith("enc:") and "Secret" not in note


@case("M10-F03", "Unread", "Unread count goes up and is cleared by reading", "Send; look at the seeker's badge; open; look again", "1 message", "1, then 0; the bell is not used for messages", "P1", "High")
def test_f03(w, got):
    send(client("employer", w.a), "employer", w.app_ann, "x")
    with app_module.app.app_context():
        one = inbox.unread_counts("seeker", w.ann)
        client("seeker", w.ann).get(f"/seeker/messages/{w.app_ann}")
        two = inbox.unread_counts("seeker", w.ann)
    got(f"Before {one}, after {two}")
    assert one == {"bell": 0, "messages": 1} and two == {"bell": 0, "messages": 0}


@case("M10-F04", "Unread", "Message list shows the newest text and New", "Two conversations; open the list", "Zebra Keeper and Beta Baker", "Newest first, New on the unread one", "P2")
def test_f04(w, got):
    other = w.apply(w.ann, w.job_b)
    send(client("employer", w.a), "employer", w.app_ann, "first")
    send(client("employer", w.b), "employer", other, "second")
    html = client("seeker", w.ann).get("/seeker/messages").get_data(as_text=True)
    got(f"'second' above 'first': {html.index('second') < html.index('first')}; New chips: {html.count('>New</span>')}")
    assert html.index("second") < html.index("first") and html.count(">New</span>") == 2


@case("M10-F05", "Notifications", "One notice for several unread messages", "Send three messages without reading", "3 messages", "3 messages, 1 notice (no flood of emails)", "P2")
def test_f05(w, got):
    [send(client("employer", w.a), "employer", w.app_ann, str(n)) for n in range(3)]
    n = len(notes(w, seeker_id=w.ann, kind="message"))
    got(f"Messages {len(w.db.rows['messages'])}, notices {n}")
    assert len(w.db.rows["messages"]) == 3 and n == 1


@case("M10-F06", "Notifications", "Notifications page marks as read", "Move Ann to Interview; open the page twice", "1 notice", "New the first time, read the second", "P2")
def test_f06(w, got):
    client("employer", w.a).post(f"/api/applicants/{w.app_ann}/stage", json={"stage": "Interview"}, headers=H)
    c = client("seeker", w.ann)
    a, b = (c.get("/seeker/notifications").get_data(as_text=True) for _ in range(2))
    got(f"Shown: {'Interview invitation' in a}; New first: {'chip-mint' in a}; New second: {'chip-mint' in b}")
    assert "Interview invitation" in a and "chip-mint" in a and "chip-mint" not in b


@case("M10-F07", "Notifications", "Email switch is respected", "Switch emails off; send; switch on; send to the other side", "email_notifications off/on", "No email when off, one when on", "P1", "Medium")
def test_f07(w, got, monkeypatch):
    sent = []
    monkeypatch.setattr(auth_common, "send_email", lambda to, subject, body: sent.append((to, subject)))
    w.row("seekers", id=w.ann)["email_notifications"] = False
    send(client("employer", w.a), "employer", w.app_ann, "x")
    off = list(sent)
    send(client("seeker", w.ann), "seeker", w.app_ann, "y")
    got(f"Emails with switch off: {off}; to the employer: {sent}")
    assert not off and [t for t, _s in sent] == ["a@acme-test.example"]


@case("M10-F08", "Real-time", "New messages appear without a reload", "Ask only for messages after the last one; look for the page's own script", "?after=<last id>", "Only the new message is sent; the page asks regularly; it counts as read", "P1", "Medium")
def test_f08(w, got):
    a, s, i = client("employer", w.a), client("seeker", w.ann), w.app_ann
    send(a, "employer", i, "one")
    last = thread(s, "seeker", i)[1]["messages"][-1]["id"]
    send(a, "employer", i, "two")
    code, j = thread(s, "seeker", i, f"?after={last}")
    html = s.get(f"/seeker/messages/{i}").get_data(as_text=True)
    open_notes = [n for n in notes(w, seeker_id=w.ann, kind="message") if not n["read_at"]]
    got(f"HTTP {code}; received {[m['body'] for m in j['messages']]}; script on page: {'conversation.js' in html}; unread left {len(open_notes)}")
    assert [m["body"] for m in j["messages"]] == ["two"] and "conversation.js" in html and not open_notes


@case("M10-F09", "Real-time", "Badges are refreshed without a reload", "GET /api/unread as each role", "1 unread message", "Right numbers; 401 for visitors", "P2", "Low")
def test_f09(w, got):
    send(client("employer", w.a), "employer", w.app_ann, "x")
    r = [client("seeker", w.ann).get("/api/unread"), client("employer", w.a).get("/api/unread"), client().get("/api/unread")]
    got([(x.status_code, x.get_json()) for x in r])
    assert [x.status_code for x in r] == [200, 200, 401] and r[0].get_json()["messages"] == 1 and r[1].get_json()["messages"] == 0


@case("M10-F10", "Attachments", "Send and open a file", "Send a PDF with a text, an image without text; open both as the other side", "offer.pdf, plan.png", "Stored privately, name encrypted, other side gets a link that expires", "P1", "Medium")
def test_f10(w, got):
    a, s, i = client("employer", w.a), client("seeker", w.ann), w.app_ann
    codes = [form(a, "employer", i, "See file", (PDF, "offer.pdf")).status_code, form(a, "employer", i, "", (PNG, "plan.png")).status_code]
    msgs = thread(s, "seeker", i)[1]["messages"]
    files = [m.get("file") for m in msgs]
    links = [s.get(f["url"]) for f in files if f]
    rows = w.db.rows["messages"]
    got(f"HTTP {codes}; files {[f and f['name'] for f in files]}; links HTTP {[x.status_code for x in links]}; name encrypted {[str(r.get('file_name'))[:4] for r in rows]}; stored {len(w.db.files)}")
    assert codes == [302, 302] and [f["name"] for f in files] == ["offer.pdf", "plan.png"] and all(x.status_code == 302 and "exp=60" in x.location for x in links)
    assert all(r["file_name"].startswith("enc:") for r in rows) and len(w.db.files) == 2


@case("M10-F11", "Block", "Block and unblock a conversation", "Seeker blocks; both try to write; employer tries to unblock; seeker unblocks", "blocked = true / false", "Nobody can write while blocked; only the blocker can lift it", "P1", "Medium")
def test_f11(w, got):
    a, s, i = client("employer", w.a), client("seeker", w.ann), w.app_ann
    block = lambda c, r, on: c.post(f"/api/{r}/messages/{i}/block", json={"blocked": on}, headers=H).status_code  # noqa: E731
    out = [block(s, "seeker", True), send(a, "employer", i, "x").status_code, send(s, "seeker", i, "x").status_code,
           block(a, "employer", False), send(a, "employer", i, "x").status_code, block(s, "seeker", False), send(a, "employer", i, "x").status_code]
    got(f"block, employer writes, seeker writes, employer unblocks, employer writes, seeker unblocks, employer writes = {out}")
    assert out == [200, 403, 403, 200, 403, 200, 201]


@case("M10-F12", "Report", "Report a conversation", "Seeker reports twice; employer reports; look at the admin reports", "Asks for bank details", "One open report per side for the admin, no message text copied", "P1", "Medium")
def test_f12(w, got):
    send(client("employer", w.a), "employer", w.app_ann, "Private text")
    rep = lambda c, r, why: c.post(f"/api/{r}/messages/{w.app_ann}/report", json={"reason": why}, headers=H).status_code  # noqa: E731
    s = client("seeker", w.ann)
    out = [rep(s, "seeker", "Asks for bank details"), rep(s, "seeker", "Asks for bank details"), rep(client("employer", w.a), "employer", "Rude messages"), rep(s, "seeker", "")]
    rows = [r for r in w.db.rows["admin_reports"] if r["type"] == "Conversation"]
    got(f"HTTP {out}; reports {[(r['target'], r['reason']) for r in rows]}")
    assert out == [201, 200, 201, 400] and len(rows) == 2 and "Private text" not in json.dumps(rows)


@case("M10-N01", "Input", "Empty, too long and boundary texts", "Send each text", "'', spaces, 2,000 and 2,001 characters", "422, 422, 201, 422", "P1")
def test_n01(w, got):
    out = [send(client("employer", w.a), "employer", w.app_ann, t).status_code for t in ("", "  \n ", "x" * 2000, "x" * 2001)]
    got(out)
    assert out == [422, 422, 201, 422]


@case("M10-N02", "Input", "Wrong data types", "Send each body", "null, 5, [], {}, a list instead of an object", "4xx, nothing saved", "P1")
def test_n02(w, got):
    c = client("employer", w.a)
    out = [send(c, "employer", w.app_ann, t).status_code for t in (None, 5, [], {})] + [c.post(f"/api/employer/messages/{w.app_ann}", json=[1], headers=H).status_code]
    got(f"{out}; saved {len(w.db.rows['messages'])}")
    assert all(400 <= x < 500 for x in out) and not w.db.rows["messages"]


@case("M10-N03", "Input", "Special characters and code", "Send; read the page of the other side", "<script>, emoji, null sign, right-to-left", "Shown as text, never runs", "P1", "High")
def test_n03(w, got):
    text = "</script><img src=x onerror=alert(1)> 🦓 a\x00b שלום"
    code = send(client("employer", w.a), "employer", w.app_ann, text).status_code
    html = client("seeker", w.ann).get(f"/seeker/messages/{w.app_ann}").get_data(as_text=True)
    got(f"HTTP {code}; raw code in page: {'<img src=x' in html}; emoji kept: {'🦓' in html}")
    assert code == 201 and "<img src=x" not in html and "🦓" in html


@case("M10-N04", "Limits", "25 messages per side", "Send 26", "26 texts", "25 saved, then a clear answer", "P2")
def test_n04(w, got, monkeypatch):
    monkeypatch.setattr(inbox.security, "too_often", lambda *a, **k: False)
    c = client("employer", w.a)
    out = [send(c, "employer", w.app_ann, str(n)).status_code for n in range(26)]
    got(f"Saved {out.count(201)}, last HTTP {out[-1]}")
    assert out.count(201) == 25 and out[-1] == 409


@case("M10-N05", "Limits", "Too many messages in a minute", "Send 21 quickly in two conversations", "21 texts", "The 21st answers 429", "P2")
def test_n05(w, got):
    w.apply(w.bob, w.job_a)
    two = w.row("applications", seeker_id=w.bob, job_id=w.job_a)["id"]
    c = client("employer", w.a)
    out = [send(c, "employer", (w.app_ann, two)[n % 2], "x").status_code for n in range(21)]
    got(f"{out.count(201)} saved, last HTTP {out[-1]}")
    assert out[:20] == [201] * 20 and out[20] == 429


@case("M10-N06", "Attachments", "Files that must be refused", "Send each file", "exe renamed to pdf, svg, html, macro file, empty, 6 MB, no name", "Refused with a message; nothing stored", "P1", "High")
def test_n06(w, got):
    c, out = client("employer", w.a), {}
    for name, data in {"a.pdf": b"MZ\x90", "a.svg": b"<svg onload=alert(1)>", "a.html": b"<script>1</script>", "a.exe": b"MZ", "e.pdf": b"", "big.pdf": b"%PDF-" + b"0" * (6 << 20), "x.png": PDF}.items():
        r = form(c, "employer", w.app_ann, "hi", (data, name))
        out[name] = r.status_code
    got(f"HTTP {out}; stored files {len(w.db.files)}, messages {len(w.db.rows['messages'])}")
    assert not w.db.files and not w.db.rows["messages"]


@case("M10-N07", "Attachments", "Files disappear with the conversation", "Send a file; seeker withdraws / employer deletes the job", "1 file each", "The stored files are deleted too", "P1", "Medium")
def test_n07(w, got):
    a = client("employer", w.a)
    form(a, "employer", w.app_ann, "", (PDF, "a.pdf"))
    one = len(w.db.files)
    client("seeker", w.ann).post(f"/api/seeker/applications/{w.app_ann}/remove", json={}, headers=H)
    two = len(w.db.files)
    i = w.apply(w.bob, w.job_a)
    form(a, "employer", i, "", (PDF, "a.pdf"))
    three = len(w.db.files)
    a.post(f"/api/employer/jobs/{w.job_a}/delete", json={"confirm": "DELETE"}, headers=H)
    got(f"Files: {one} -> {two} after withdrawal; {three} -> {len(w.db.files)} after the job was deleted")
    assert (one, two, three, len(w.db.files)) == (1, 0, 1, 0)


@case("M10-N08", "Failure", "Database fails while a conversation opens", "messages table stops answering; open page, list and API", "Simulated error", "Error message, never 'No messages yet'", "P1", "High")
def test_n08(w, got, monkeypatch):
    send(client("employer", w.a), "employer", w.app_ann, "x")
    real = _Query.execute
    def bad(self):
        if self.name == "messages": raise ConnectionError("down")
        return real(self)
    monkeypatch.setattr(_Query, "execute", bad)
    s = client("seeker", w.ann)
    r = [s.get(f"/seeker/messages/{w.app_ann}"), s.get("/seeker/messages"), s.get(f"/api/seeker/messages/{w.app_ann}")]
    lie = ["No messages yet" in x.get_data(as_text=True) for x in r]
    got(f"HTTP {[x.status_code for x in r]}; says 'No messages yet': {lie}")
    assert [x.status_code for x in r] == [503] * 3 and not any(lie)


@case("M10-N09", "Failure", "Storage or email fails while sending", "Storage down with a file; mail server down with a text", "Simulated errors", "File: clear answer, nothing saved. Email: message is saved", "P1", "Medium")
def test_n09(w, got, monkeypatch):
    c = client("employer", w.a)
    w.db.buckets = {"candidate-cvs"}
    r = form(c, "employer", w.app_ann, "with file", (PDF, "a.pdf"))
    one = len(w.db.rows["messages"])
    def boom(*a): raise OSError("mail")
    monkeypatch.setattr(auth_common, "send_email", boom)
    two = send(c, "employer", w.app_ann, "text").status_code
    w.db.buckets = {"candidate-cvs", "message-files"}
    got(f"File HTTP {r.status_code}, saved {one}; text HTTP {two}")
    assert r.status_code == 200 and one == 0 and two == 201


@case("M10-N10", "Failure", "New database columns are missing", "Before migration_018: write, read, block, send a file", "Columns and table missing", "Messages still work; new features say not available", "P2", "Medium")
def test_n10(w, got):
    w.db.missing_tables = {"conversation_blocks"}
    w.db.missing_columns = {("messages", x) for x in ("file_path", "file_name", "file_size")}
    c = client("employer", w.a)
    out = [send(c, "employer", w.app_ann, "x").status_code, thread(c, "employer", w.app_ann)[0], c.get(f"/employer/messages/{w.app_ann}").status_code,
           c.post(f"/api/employer/messages/{w.app_ann}/block", json={"blocked": True}, headers=H).status_code, form(c, "employer", w.app_ann, "", (PDF, "a.pdf")).status_code]
    got(f"write, read, page, block, file = {out}; files left behind {len(w.db.files)}")
    assert out == [201, 200, 200, 503, 200] and not w.db.files


@case("M10-N11", "Edge", "Ended and stopped jobs", "Job expired or suspended; write", "Expired, Suspended", "The conversation stays open", "P2")
def test_n11(w, got):
    w.row("jobs", id=w.job_a).update(live_until=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    job_store._invalidate()
    a = send(client("employer", w.a), "employer", w.app_ann, "x").status_code
    w.row("jobs", id=w.job_a).update(status="Suspended")
    job_store._invalidate()
    b = send(client("seeker", w.ann), "seeker", w.app_ann, "x").status_code
    got(f"Expired HTTP {a}, suspended HTTP {b}")
    assert a == b == 201


@case("M10-P01", "Performance", "Large message list", "300 conversations with 10 messages each; open the list", "3,000 messages", "Under 2 s offline, few database requests", "P2")
def test_p01(w, got):
    now = datetime.now(timezone.utc).isoformat()
    base = w.db.rows["applications"][0]
    for n in range(300):
        w.db.rows["seekers"].append({**w.row("seekers", id=w.ann), "id": 9000 + n, "email": f"m{n}@p.example"})
        w.db.rows["applications"].append({**base, "id": 9000 + n, "seeker_id": 9000 + n, "job_id": w.job_a, "applied_at": now})
        w.db.rows["messages"] += [dict(id=n * 10 + k + 1, application_id=9000 + n, sender="seeker", body=f"m{k}", created_at=now, file_path=None, file_name=None, file_size=None) for k in range(10)]
    q, t = w.db.queries, time.time()
    r = client("employer", w.a).get("/employer/messages")
    dt = time.time() - t
    got(f"HTTP {r.status_code}, {dt:.2f} s, {w.db.queries - q} database requests")
    assert r.status_code == 200 and dt < 2 and w.db.queries - q < 40


@case("M10-P02", "Performance", "Ten people write at the same moment", "10 threads, 10 conversations", "10 texts", "All saved, none lost", "P2")
def test_p02(w, got):
    ids = [(p, w.apply(p, w.job_a2)) for p in (w.seeker(f"c{n}@p.example", f"C {n}") for n in range(10))]
    out = []
    ts = [threading.Thread(target=lambda p=p, i=i: out.append(send(client("seeker", p), "seeker", i, "hi").status_code)) for p, i in ids]
    [t.start() for t in ts]; [t.join() for t in ts]
    got(f"HTTP {out}; saved {len(w.db.rows['messages'])}")
    assert out == [201] * 10 and len(w.db.rows["messages"]) == 10


@case("M10-S01", "Access", "Strangers can't read, write, block, report or open files", "Other employer, other seeker, wrong role, visitor", "Ann's conversation with a file", "Refused everywhere; no text leaks", "P1", "Critical")
def test_s01(w, got):
    i = w.app_ann
    form(client("employer", w.a), "employer", i, "Secret words", (PDF, "a.pdf"))
    m = w.db.rows["messages"][0]["id"] if w.db.rows["messages"] else 1
    out, leak = {}, False
    for name, role, c in (("employer B", "employer", client("employer", w.b)), ("seeker Bob", "seeker", client("seeker", w.bob)), ("wrong role", "employer", client("seeker", w.ann)), ("visitor", "seeker", client())):
        r = [c.get(f"/{role}/messages/{i}"), c.get(f"/api/{role}/messages/{i}"), send(c, role, i, "x"), c.post(f"/api/{role}/messages/{i}/block", json={"blocked": True}, headers=H),
             c.post(f"/api/{role}/messages/{i}/report", json={"reason": "something"}, headers=H), c.get(f"/{role}/messages/{i}/file/{m}")]
        out[name] = [x.status_code for x in r]
        leak |= any("Secret words" in x.get_data(as_text=True) or "offline.supabase" in (x.location or "") for x in r)
    got(f"{out}; leak: {leak}")
    assert not leak and all(x in (302, 401, 403, 404) for v in out.values() for x in v) and len(w.db.rows["messages"]) == 1


@case("M10-S02", "Access", "A file of another conversation", "Use my own conversation number with a stranger's message number", "Bob's file through Ann's conversation", "404", "P1", "Critical")
def test_s02(w, got):
    form(client("employer", w.b), "employer", w.app_bob, "", (PDF, "bob.pdf"))
    m = w.db.rows["messages"][0]["id"] if w.db.rows["messages"] else 1
    r = client("seeker", w.ann).get(f"/seeker/messages/{w.app_ann}/file/{m}")
    ok = client("seeker", w.bob).get(f"/seeker/messages/{w.app_bob}/file/{m}")
    got(f"Stranger HTTP {r.status_code}; owner HTTP {ok.status_code}")
    assert r.status_code == 404 and ok.status_code == 302


@case("M10-S03", "Request forgery", "No form token or another website", "POST without token; with foreign Origin", "4 requests", "Refused, nothing saved", "P1", "High")
def test_s03(w, got):
    c, i = client("employer", w.a), w.app_ann
    r = [send(c, "employer", i, "x", headers={}), send(c, "employer", i, "x", headers={**H, "Origin": "https://evil.example"}), form(c, "employer", i, "x", token="bad"),
         c.post(f"/api/employer/messages/{i}/block", json={"blocked": True})]
    got(f"HTTP {[x.status_code for x in r]}; saved {len(w.db.rows['messages'])}")
    assert [x.status_code for x in r] == [403, 403, 302, 403] and not w.db.rows["messages"]


@case("M10-S04", "Notifications", "Notifications belong to one account", "Bob opens his page after Ann got a notice", "Ann's interview notice", "Bob does not see it", "P1", "High")
def test_s04(w, got):
    client("employer", w.a).post(f"/api/applicants/{w.app_ann}/stage", json={"stage": "Interview"}, headers=H)
    html = client("seeker", w.bob).get("/seeker/notifications").get_data(as_text=True)
    got(f"Visible to Bob: {'Interview invitation' in html}")
    assert "Interview invitation" not in html


@case("M10-B01", "Real services", "Real email and storage", "Send with real SMTP and a real Supabase bucket", "Test accounts", "Email arrives; file opens", "P2", "Medium")
def test_b01(got):
    got("Not run: needs a Supabase test project and a test mailbox.")
    pytest.skip("needs test accounts")
