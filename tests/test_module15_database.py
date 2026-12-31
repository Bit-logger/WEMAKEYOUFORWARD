"""Module 15: database and storage.

The cases marked "PostgreSQL" start an empty PostgreSQL in a temporary folder and run the real files of supabase/ in it;
they are skipped where PostgreSQL is not installed. real_database.py runs all the other tests on such a database too."""
import json
import os
import re

import pytest

import app as app_module
import cv_files
import data
import db
import encryption
import job_store
import message_files
from tests import real_database as real
from tests.fake_supabase import CASCADE, PRIMARY_KEY, SCHEMA, SET_NULL, UNIQUE, APIError, _Query
from tests.test_module9_applicants import H, case, client, got, w  # noqa: F401

needs_postgres = pytest.mark.skipif(not os.path.exists(real.bin_dir() + "/initdb"), reason="PostgreSQL is not installed")


@pytest.fixture(scope="module")
def pg():
    server = real.Server()
    server.psql(real.SUPABASE)
    server.errors = []
    for round_ in (1, 2):
        for f in real.sql_files():
            try:
                server.psql(f.read_text(encoding="utf-8"))
            except RuntimeError as exc:
                server.errors.append((round_, f.name, str(exc)[-200:]))
    yield server
    server.stop()


def pairs(server, sql):
    return [tuple(line.split("|")) for line in server.psql(sql).splitlines()]


@needs_postgres
@case("M15-F01", "PostgreSQL", "All SQL files run, twice", "Empty database; every file in the order of the README; everything a second time", "supabase/*.sql", "No error in both rounds", "P1", "High")
def test_f01(pg, got):
    n = pg.psql("select count(*) from pg_tables where schemaname='public'")
    got(f"{len(real.sql_files())} files x 2; tables {n}; errors {pg.errors}")
    assert not pg.errors and int(n) >= len(SCHEMA)


@needs_postgres
@case("M15-F02", "PostgreSQL", "The fake database of the tests has the same rules", "Compare columns, primary keys, unique keys and what is deleted together", "tests/fake_supabase.py", "No difference, so passing tests mean something", "P1", "High")
def test_f02(pg, got):
    out = {}
    cols = pairs(pg, "select table_name, column_name from information_schema.columns where table_schema='public'")
    out["columns only in the fake"] = [(t, c) for t, cs in SCHEMA.items() for c in cs if (t, c) not in cols]
    keys = {}
    for t, name, kind, col in pairs(pg, "select c.conrelid::regclass::text, c.conname, c.contype, a.attname from pg_constraint c, unnest(c.conkey) k join pg_attribute a on a.attnum=k "
                                        "where a.attrelid=c.conrelid and c.contype in ('p','u') and c.connamespace='public'::regnamespace"):
        keys.setdefault((t.replace("public.", ""), kind, name), set()).add(col)
    primary = {t: cs for (t, kind, _n), cs in keys.items() if kind == "p"}
    out["primary keys"] = [t for t in SCHEMA if primary.get(t) != set(PRIMARY_KEY.get(t, ("id",)))]
    unique = {(t, frozenset(cs)) for (t, kind, _n), cs in keys.items() if kind == "u"}
    unique |= {(t, frozenset(re.findall(r"\w+", d))) for t, d in pairs(pg, "select tablename, substring(indexdef from '\\(([^)]*)\\)') from pg_indexes where schemaname='public' and indexdef like 'CREATE UNIQUE%'")}
    out["unique keys"] = [(t, k) for t, ks in UNIQUE.items() for k in ks if (t, frozenset(k)) not in unique]
    fks = pairs(pg, "select c.confrelid::regclass, c.conrelid::regclass, a.attname, c.confdeltype from pg_constraint c join pg_attribute a on a.attrelid=c.conrelid and a.attnum=c.conkey[1] where c.contype='f' and c.connamespace='public'::regnamespace")
    fks = {(p.replace("public.", ""), t.replace("public.", ""), c, k) for p, t, c, k in fks}
    by_app = {("jobs", "applications", "job_id", "c"), ("jobs", "saved_jobs", "job_id", "c")}          # the app deletes these itself (job_store.delete_job)
    fake = {(p, t, c, "c") for p, xs in CASCADE.items() for t, c in xs} | {(p, t, c, "n") for p, xs in SET_NULL.items() for t, c in xs}
    out["deleted together"] = sorted((fake - fks - by_app) | {f for f in fks - fake if f[1] in SCHEMA})
    got({k: x for k, x in out.items() if x} or "no difference")
    assert not any(out.values())


@needs_postgres
@case("M15-F03", "PostgreSQL", "Every link between tables has an index", "List foreign keys whose column has no index", "All tables", "None: deleting and listing stay fast with many rows", "P2")
def test_f03(pg, got):
    missing = pairs(pg, "select c.conrelid::regclass, a.attname from pg_constraint c join pg_attribute a on a.attrelid=c.conrelid and a.attnum=c.conkey[1] where c.contype='f' and c.connamespace='public'::regnamespace "
                        "and not exists (select 1 from pg_index i where i.indrelid=c.conrelid and i.indkey[0]=c.conkey[1])")
    got(f"Without index: {missing}")
    assert not missing


@needs_postgres
@case("M15-F04", "PostgreSQL", "Backup and restore", "pg_dump of a filled database; restore into an empty one", "Encrypted person, job, application", "Same rows; the text can be read with the key; still closed to browsers", "P1", "Critical")
def test_f04(pg, got):
    secret = encryption.encrypt("Ann Example")
    pg.psql(f"""insert into public.seekers (id,email,full_name) values (900,'backup@people.example','{secret}');
        insert into public.employers (id,email) values (900,'b@backup-test.example'); insert into public.jobs (id,employer_id,title,company) values (900,900,'Baker','Backup Co');
        insert into public.applications (seeker_id,job_id) values (900,900);""")
    pg.run("pg_dump", "-h", pg.dir, "-p", str(pg.port), "-U", "postgres", "-Fc", "-f", f"{pg.dir}/backup.dump", "postgres")
    pg.psql("create database restored")
    pg.run("pg_restore", "-h", pg.dir, "-p", str(pg.port), "-U", "postgres", "-d", "restored", f"{pg.dir}/backup.dump")
    count = "select string_agg(t || (xpath('/row/n/text()', query_to_xml('select count(*) n from public.' || t, false, true, '')))[1]::text, ',' order by t) from (select tablename t from pg_tables where schemaname='public') x"
    same = pg.psql(count) == pg.psql(count, "restored")
    name = encryption.decrypt(pg.psql("select full_name from public.seekers where id=900", "restored"))
    closed = pg.psql("select has_table_privilege('anon','public.seekers','select')", "restored")
    got(f"Same number of rows in every table: {same}; name read with the key: {name}; browser key may read: {closed}")
    assert same and name == "Ann Example" and closed == "f"


@needs_postgres
@case("M15-S01", "PostgreSQL", "The public browser key can't read or write anything", "Every table as roles anon and authenticated; all buckets", "All SQL files", "No right on any table; row security on; buckets private, except the company logos", "P1", "Critical")
def test_s01(pg, got):
    rights = pairs(pg, "select relname, r, p from pg_class c, unnest(array['anon','authenticated']) r, unnest(array['select','insert','update','delete']) p where relnamespace='public'::regnamespace and relkind='r' and has_table_privilege(r, c.oid, p)")
    rls = pairs(pg, "select relname from pg_class where relnamespace='public'::regnamespace and relkind='r' and not relrowsecurity")
    buckets = pairs(pg, "select id, public from storage.buckets")
    got(f"Rights {rights[:4]} ({len(rights)}); without row security {rls}; buckets {buckets}")
    assert not rights and not rls and {b[0] for b in buckets if b[1] == "t"} == {"company-logos"} and len(buckets) == 3


@needs_postgres
@case("M15-S02", "PostgreSQL", "Closed from the first file on", "Empty database; only schema.sql, as the README says for the first step", "supabase/schema.sql", "The public browser key can't read personal tables", "P1", "Critical")
def test_s02(pg, got):
    pg.psql("create database fresh")
    pg.psql("\n".join(line for line in real.SUPABASE.splitlines() if not line.startswith("create role")), "fresh")      # the roles exist already
    pg.psql((real.ROOT / "supabase/schema.sql").read_text(encoding="utf-8"), "fresh")
    rights = [t for t, in pairs_in(pg, "fresh", "select relname from pg_class where relnamespace='public'::regnamespace and relkind='r' and has_table_privilege('anon',oid,'select')")]
    rls = [t for t, in pairs_in(pg, "fresh", "select relname from pg_class where relnamespace='public'::regnamespace and relkind='r' and not relrowsecurity")]
    got(f"Readable with the public key: {rights}; without row security: {rls}")
    assert not rights and not rls


def pairs_in(server, database, sql):
    return [tuple(line.split("|")) for line in server.psql(sql, database).splitlines()]


@pytest.fixture
def down(monkeypatch):
    """down(True) / down(False): the database does not answer / answers again."""
    monkeypatch.setenv("JOBFLEX_DEMO_MODE", "0")
    monkeypatch.setitem(app_module.app.config, "TESTING", False)
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)
    execute, state = _Query.execute, {"down": False}

    def run(self):
        if state["down"]:
            raise ConnectionError("down")
        return execute(self)
    monkeypatch.setattr(_Query, "execute", run)
    yield lambda on: (state.update(down=on), job_store._invalidate())


@case("M15-N01", "Failure", "A short database failure", "Signed-in seeker and employer open pages while the database is down, then again", "1 failed request each", "503 pages; afterwards still signed in", "P1", "High")
def test_n01(w, got, down):  # noqa: F811
    out = {}
    for role, me, page in (("seeker", w.ann, "/seeker/applications"), ("employer", w.a, "/dashboard/employer")):
        c = client(role, me)
        before = c.get(page).status_code
        down(True)
        during = [c.get(page).status_code, c.get(f"/api/{role}/{'profile' if role == 'seeker' else 'company'}").status_code, c.get("/").status_code, c.get("/nothing").status_code]
        down(False)
        out[role] = (before, during, c.get(page).status_code)
    got(f"(before, [page, API, home, unknown page] during, after): {out}")
    assert all(x[:2] == (200, [503, 503, 503, x[1][3]]) and x[1][3] in (404, 503) and x[2] == 200 for x in out.values())


@case("M15-N07", "Failure", "A database that takes the connection and never answers", "A silent server; 20 requests one after the other, then it answers again", "Time limit shortened to 0.3 s for the test", "Fast errors instead of waiting 2 minutes each; works again by itself", "P1", "Critical")
def test_n07(got, monkeypatch):
    import http.server
    import socket
    import threading
    import time
    import httpx
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(50)
    address = f"http://127.0.0.1:{silent.getsockname()[1]}/"
    if hasattr(db, "TIMEOUT"):
        monkeypatch.setattr(db, "TIMEOUT", httpx.Timeout(0.3))
        monkeypatch.setattr(db, "PAUSE_SECONDS", 1)
        client_, limit = db.DatabaseHTTP(), str(db.TIMEOUT)
    else:
        client_, limit = httpx.Client(timeout=120), "120 s for each request, then again"      # what the library does by itself
    t, errors = time.time(), 0
    for _ in range(20 if hasattr(db, "TIMEOUT") else 0):
        try:
            client_.get(address)
        except httpx.TransportError:
            errors += 1
    took = time.time() - t
    server = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(1.1)
    ok = client_.get(f"http://127.0.0.1:{server.server_port}/").status_code
    server.shutdown()
    got(f"Limit: {limit}; {errors} quick errors in {took:.1f} s; afterwards HTTP {ok}")
    assert errors == 20 and took < 3 and ok == 200


@case("M15-N02", "Failure", "Sign in while the database is down", "Correct password", "ann@people.example", "Says 'try again later', not 'wrong password' or 'no account'", "P1", "Medium")
def test_n02(w, got, down):  # noqa: F811
    w.db.users["ann@people.example"] = "SynthPass123"
    down(True)
    r = client().post("/api/seeker/login", json={"email": "ann@people.example", "password": "SynthPass123"}, headers=H)
    down(False)
    got(f"HTTP {r.status_code} {r.get_json()}")
    assert r.status_code == 503


@case("M15-N03", "Failure", "Bulk upload again while saving fails", "One unpaid draft; upload the same job again; the insert fails", "1 draft", "The old draft is still there", "P1", "High")
def test_n03(w, got, monkeypatch):  # noqa: F811
    job = {"title": "Bulk Nurse", "description": "Care for people. " * 5, "location": "Perth, Western Australia, Australia", "industry": "Technology", "type": "Full-time", "mode": "On-site",
           "experience": "1-3 years", "salary_min": 60000, "salary_max": 70000, "responsibilities": "Care", "requirements": "Care", "skills": "Care"}
    c = client("employer", w.a)
    first = c.post("/api/employer/jobs/bulk-upload", json={"jobs": [job]}, headers=H).status_code
    execute = _Query.execute

    def bad(self):
        if self.name == "jobs" and self.op == "insert":
            raise ConnectionError("down")
        return execute(self)
    monkeypatch.setattr(_Query, "execute", bad)
    r = c.post("/api/employer/jobs/bulk-upload", json={"jobs": [job]}, headers=H)
    monkeypatch.setattr(_Query, "execute", execute)
    left = [j["title"] for j in w.db.rows["jobs"] if j["employer_id"] == w.a and j["status"] == "Draft"]
    again = c.post("/api/employer/jobs/bulk-upload", json={"jobs": [job]}, headers=H).status_code
    now = [j["title"] for j in w.db.rows["jobs"] if j["employer_id"] == w.a and j["status"] == "Draft"]
    got(f"First {first}; failed upload HTTP {r.status_code}; drafts left {left}; next upload {again}, drafts {now}")
    assert r.status_code >= 400 and left == now == ["Bulk Nurse"]


@case("M15-N04", "Race", "Double click on Save", "The second click arrives before the first is stored", "Save job A", "Saved once, no server error", "P2", "Low")
def test_n04(w, got, monkeypatch):  # noqa: F811
    execute, done = _Query.execute, []

    def slow(self):
        if self.name == "saved_jobs" and self.op in ("insert", "upsert") and not done:
            done.append(1)
            w.db.table("saved_jobs").insert({"seeker_id": w.bob, "job_id": w.job_a}).execute()
        return execute(self)
    monkeypatch.setattr(_Query, "execute", slow)
    monkeypatch.setitem(app_module.app.config, "TESTING", False)
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)
    r = client("seeker", w.bob).post(f"/api/jobs/{w.job_a}/save", json={}, headers=H)
    rows = [x for x in w.db.rows["saved_jobs"] if x["seeker_id"] == w.bob]
    got(f"HTTP {r.status_code}; saved {len(rows)} time(s)")
    assert r.status_code in (200, 201) and len(rows) == 1


@case("M15-N05", "Storage", "File storage is down", "Delete the account of someone with a CV", "Storage answers with an error", "Account stays and the person is told: no lost record of a file that still exists", "P1", "Medium")
def test_n05(w, got, monkeypatch):  # noqa: F811
    with app_module.app.app_context():
        cv_files.save(w.ann, "cv.txt", b"My CV text")
    from tests.fake_supabase import _Bucket

    def bad(self, paths): raise APIError("500", "down")
    monkeypatch.setattr(_Bucket, "remove", bad)
    r = client("seeker", w.ann).post("/api/seeker/delete-account", json={"confirm": "DELETE"}, headers=H)
    got(f"HTTP {r.status_code} {r.get_json().get('error')}; account still there {bool(w.row('seekers', id=w.ann))}; files {len(w.db.files)}")
    assert r.status_code >= 400 and w.row("seekers", id=w.ann) and len(w.db.files) == 1


@case("M15-N06", "Storage", "Nothing is left after deleting", "CV and message file; delete account", "Ann", "No file and no row of Ann in any table", "P1", "High")
def test_n06(w, got):  # noqa: F811
    import io
    with app_module.app.app_context():
        cv_files.save(w.ann, "cv.txt", b"My CV text")
    c = client("seeker", w.ann)
    c.post(f"/seeker/messages/{w.app_ann}", data={"body": "Hi", "_csrf": "tok", "csrf_token": H["X-CSRF-Token"], "file": (io.BytesIO(b"hello"), "a.txt")}, content_type="multipart/form-data")
    files = len(w.db.files)
    r = c.post("/api/seeker/delete-account", json={"confirm": "DELETE"}, headers=H)
    rows = {t: len([x for x in w.db.rows[t] if x.get("seeker_id") == w.ann]) for t in SCHEMA}
    got(f"Files before {files}, after {len(w.db.files)}; HTTP {r.status_code}; rows left {({t: n for t, n in rows.items() if n})}")
    assert files == 2 and r.status_code == 200 and not w.db.files and not any(rows.values()) and not w.row("seekers", id=w.ann)


@case("M15-S03", "Encryption", "Personal data in the database", "Search every stored row for name, phone, CV name, cover note and messages", "Ann's data", "Only encrypted text", "P1", "Critical")
def test_s03(w, got):  # noqa: F811
    with app_module.app.app_context():
        cv_files.save(w.ann, "ann-private-cv.txt", b"My CV text")
    client("seeker", w.ann).post(f"/api/seeker/messages/{w.app_ann}", json={"body": "My secret message"}, headers=H)
    client("employer", w.a).post(f"/api/applicants/{w.app_ann}/note", json={"note": "Secret employer note"}, headers=H)
    text = json.dumps({t: [dict(r) for r in w.db.rows[t]] for t in SCHEMA}, default=str)
    found = [x for x in ("Ann Example", "0400000001", "ann-private-cv", "I love zebras", "My secret message", "Secret employer note") if x in text]
    got(f"Readable in the database: {found}")
    assert not found


@case("M15-S04", "Encryption", "Change the encryption key", "New key in front of the old one; read; run the re-encryption tool; remove the old key", "DATA_ENCRYPTION_KEYS=new,old", "Data can be read in each step", "P1", "High")
def test_s04(w, got, monkeypatch):  # noqa: F811
    import importlib
    import seeker_store
    with app_module.app.app_context():
        seeker_store.save_profile_fields(w.ann, experience=[{"title": t, "company": "Foo", "start": "2020", "end": "2022", "description": "d"} for t in ("First job", "Second job")])
    old = os.environ["DATA_ENCRYPTION_KEY"]
    monkeypatch.setenv("DATA_ENCRYPTION_KEYS", f"brand-new-key-0123456789abcdef,{old}")
    with app_module.app.app_context():
        both = seeker_store.get_seeker(w.ann)["full_name"]
        tool = importlib.import_module("tools.encrypt_existing_data")
        monkeypatch.setattr("sys.argv", ["encrypt_existing_data.py", "--rotate"])
        tool.main()
        monkeypatch.setenv("DATA_ENCRYPTION_KEYS", "brand-new-key-0123456789abcdef")
        new = seeker_store.get_seeker(w.ann)["full_name"]
        note = encryption.decrypt_row("applications", dict(w.row("applications", id=w.app_ann)))["cover_note"]
        jobs = [x["title"] for x in seeker_store.get_profile(w.ann)["experience"]]
    got(f"With both keys {both!r}; after the tool with only the new key {new!r}, cover note {note!r}, work history {jobs}")
    assert both == new == "Ann Example" and note == "I love zebras" and jobs == ["First job", "Second job"]


@case("M15-P01", "Performance", "Database requests per page", "Count for the main pages, second visit", "Test world", "At most 25 per page", "P2")
def test_p01(w, got):  # noqa: F811
    out = {}
    for c, pages in ((client(), ("/", "/jobs", f"/jobs/{w.job_a}", "/companies")), (client("seeker", w.ann), ("/seeker/applications", "/dashboard/seeker")), (client("employer", w.a), ("/dashboard/employer", "/applicants"))):
        for page in pages:
            c.get(page)
            n = w.db.queries
            c.get(page)
            out[page] = w.db.queries - n
    got(out)
    assert max(out.values()) <= 25


@case("M15-B01", "Real services", "The real Supabase project", "Run migration_018 there; upload, open and delete a real file; restore a real backup", "Supabase test project", "Same results", "P1", "High")
def test_b01(got):
    got("Not run: needs a Supabase test project. The SQL, the database API (PostgREST) and the client library were tested on a local PostgreSQL; sign-in and files only with a stand-in.")
    pytest.skip("needs a Supabase test project")
