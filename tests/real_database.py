"""Runs the same tests against a real PostgreSQL, built from the files in supabase/, instead of the fake database.

    JF_TEST_DATABASE=postgres POSTGREST=/path/to/postgrest python -m pytest tests

Needs PostgreSQL 15 or newer on this computer, PostgREST (the program that Supabase puts in front of PostgreSQL,
github.com/PostgREST/postgrest/releases) and `pip install "psycopg[binary]"`. It creates its own empty database in a
temporary folder and never connects to anything else. Sign-in and file storage stay simulated.
"""
import atexit
import base64
import functools
import glob
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from tests.fake_supabase import BUCKETS, SCHEMA, APIError, FakeSupabase, _Query

ROOT = Path(__file__).resolve().parent.parent
SECRET = "only-for-the-tests-" + "x" * 32
# What Supabase has before the first SQL file is run.
SUPABASE = """
create role anon nologin; create role authenticated nologin; create role service_role nologin bypassrls;
grant usage on schema public to anon, authenticated, service_role;
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;
create schema storage;
create table storage.buckets (id text primary key, name text, public boolean default false, file_size_limit bigint, allowed_mime_types text[]);
"""


def bin_dir():
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=lambda p: int(p.split("/")[-2]))
    return found[-1] if found else os.path.dirname(shutil.which("initdb") or "")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sql_files():
    """In the order of the README: schema.sql, then the migrations by number."""
    return [ROOT / "supabase/schema.sql", *sorted((ROOT / "supabase").glob("migration_*.sql"))]


class Server:
    """An empty PostgreSQL in a temporary folder."""

    def __init__(self):
        self.dir, self.port = tempfile.mkdtemp(prefix="jfpg-"), free_port()
        self.as_user = ["runuser", "-u", "postgres", "--"] if os.geteuid() == 0 else []       # it refuses to run as root
        if self.as_user:
            shutil.chown(self.dir, "postgres")
        self.run("initdb", "-D", f"{self.dir}/data", "-U", "postgres", "-A", "trust", "-E", "UTF8")
        self.run("pg_ctl", "-D", f"{self.dir}/data", "-l", f"{self.dir}/log", "-w", "-o", f"-p {self.port} -k {self.dir} -c fsync=off -c listen_addresses=127.0.0.1", "start")
        atexit.register(self.stop)

    def run(self, program, *args, stdin=None):
        r = subprocess.run([*self.as_user, f"{bin_dir()}/{program}", *args], input=stdin, capture_output=True, text=True, cwd=self.dir)
        if r.returncode:
            raise RuntimeError(f"{program}: {r.stderr[-600:]}")
        return r.stdout

    def psql(self, sql, database="postgres"):
        return self.run("psql", "-h", self.dir, "-p", str(self.port), "-U", "postgres", "-d", database, "-v", "ON_ERROR_STOP=1", "-qAt", "-f", "-", stdin=sql).strip()

    def url(self, database="postgres"):
        return f"postgresql://postgres@127.0.0.1:{self.port}/{database}"

    def stop(self):
        try:
            self.run("pg_ctl", "-D", f"{self.dir}/data", "-m", "immediate", "stop")
        except (RuntimeError, OSError):
            pass
        shutil.rmtree(self.dir, ignore_errors=True)


def token(role):
    part = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode()  # noqa: E731
    text = part(b'{"alg":"HS256","typ":"JWT"}') + "." + part(json.dumps({"role": role}).encode())
    return text + "." + part(hmac.new(SECRET.encode(), text.encode(), hashlib.sha256).digest())


def start_postgrest(server, database="postgres"):
    """Its address, once it answers."""
    port = free_port()
    p = subprocess.Popen([os.environ.get("POSTGREST") or shutil.which("postgrest")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={
        **os.environ, "PGRST_DB_URI": server.url(database), "PGRST_DB_SCHEMAS": "public", "PGRST_DB_ANON_ROLE": "anon", "PGRST_JWT_SECRET": SECRET,
        "PGRST_SERVER_PORT": str(port), "PGRST_SERVER_HOST": "127.0.0.1", "PGRST_DB_MAX_ROWS": "1000"})          # 1000: the limit of Supabase
    atexit.register(p.kill)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            time.sleep(0.5)
            return f"http://127.0.0.1:{port}"
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("PostgREST did not start")


class RealQuery(_Query):
    """Keeps the calls of the application and repeats them on the real client."""

    def _run(self):
        missing = {c for t, c in self.db.missing_columns if t == self.name}         # "this migration has not been run"
        q = self.db.client.from_(self.name)
        for name, args, kwargs in self.calls:
            if missing and args:
                sent = args[0] if isinstance(args[0], list) else [args[0]]
                used = {c for x in sent if isinstance(x, dict) for c in x} | {c.strip() for x in sent if isinstance(x, str) for c in x.split(",")}
                if missing & used:
                    raise APIError("PGRST204", f"Could not find the '{(missing & used).pop()}' column of '{self.name}' in the schema cache")
            q = getattr(q, name)(*args, **{k: v for k, v in kwargs.items() if v is not None})
        r = q.execute()
        data = [{k: v for k, v in row.items() if k not in missing} for row in r.data] if missing and isinstance(r.data, list) else r.data
        return data, r.count


def _record(name):
    base = getattr(_Query, name)

    def call(self, *args, **kwargs):
        self.__dict__.setdefault("calls", []).append((name, args, kwargs))
        return base(self, *args, **kwargs)
    return call


for _name in ("select", "insert", "upsert", "update", "delete", "eq", "neq", "is_", "in_", "gte", "lt", "order", "limit", "range"):
    setattr(RealQuery, _name, _record(_name))
for _name in [n for n in vars(_Query) if not n.startswith("_") and n not in vars(RealQuery) and n != "execute"]:
    setattr(RealQuery, _name, _record(_name))


class Row(dict):
    """A row for the tests to look at; changing it changes the database."""

    def _save(self, changes):
        self.rows.write(self.table, self.place, changes)

    def __setitem__(self, key, value):
        self.update({key: value})

    def update(self, *args, **kwargs):
        changes = dict(*args, **kwargs)
        self._save(changes)
        super().update(changes)


class Rows:
    def __init__(self, db):
        self.db = db

    def __iter__(self):
        return iter(SCHEMA)

    def __eq__(self, other):
        return dict(self.items()) == other

    def __deepcopy__(self, memo):
        return {t: [dict(r) for r in rows] for t, rows in self.items()}

    def keys(self):
        return SCHEMA.keys()

    def items(self):
        return [(t, self[t]) for t in SCHEMA]

    def __getitem__(self, table):
        order = "id" if table not in self.db.no_id else "ctid"
        out = Table()
        out.table, out.rows = table, self
        for place, text in self.db.sql(f'select ctid::text, row_to_json(t)::text from public."{table}" t order by {order}'):
            row = Row(json.loads(text))
            row.table, row.place, row.rows = table, place, self
            list.append(out, row)
        return out

    def __setitem__(self, table, wanted):
        kept = {r.place for r in wanted if isinstance(r, Row)}
        for row in self[table]:
            if row.place not in kept:
                self.db.sql(f'delete from public."{table}" where ctid = %s::tid', row.place)
        for row in wanted:
            if not isinstance(row, Row):
                self.insert(table, row)

    def insert(self, table, row):
        cols = ", ".join(f'"{c}"' for c in row)
        self.db.sql(f'insert into public."{table}" ({cols}) select {cols} from jsonb_populate_record(null::public."{table}", %s::jsonb)', json.dumps(row, default=str))

    def write(self, table, place, changes):
        sets = ", ".join(f'"{c}" = new."{c}"' for c in changes)
        self.db.sql(f'update public."{table}" t set {sets} from jsonb_populate_record(null::public."{table}", %s::jsonb) new where t.ctid = %s::tid',
                    json.dumps(changes, default=str), place)


class Table(list):
    def append(self, row):
        self.rows.insert(self.table, row)


class RealDatabase(FakeSupabase):
    def __init__(self):
        import psycopg
        super().__init__()
        self.server = Server()
        self.server.psql(SUPABASE)
        for f in sql_files():
            self.server.psql(f.read_text(encoding="utf-8"))
        self.connection = psycopg.connect(self.server.url(), autocommit=True)
        self.tables = [t for (t,) in self.sql("select tablename from pg_tables where schemaname='public' order by 1")]
        self.no_id = set(self.tables) - {t for (t,) in self.sql("select table_name from information_schema.columns where table_schema='public' and column_name='id'")}
        self.sql("create schema snap")
        self.address = start_postgrest(self.server)
        self.rows = Rows(self)

    @functools.cached_property
    def client(self):
        """The real client, with the time limits of the application (db.DatabaseHTTP)."""
        import db
        from postgrest import SyncPostgrestClient
        return SyncPostgrestClient(self.address, headers={"Authorization": f"Bearer {token('service_role')}"}, http_client=db.DatabaseHTTP())

    def sql(self, text, *values):
        with self.lock, self.connection.cursor() as c:
            c.execute(text, values or None)
            return c.fetchall() if c.description else []

    def table(self, name):
        q = RealQuery(self, name)
        q.calls = []
        return q

    def snapshot(self):
        for t in self.tables:
            self.sql(f'drop table if exists snap."{t}"')
            self.sql(f'create table snap."{t}" as table public."{t}"')
        return dict(self.users), dict(self.files), dict(self.user_ids)

    def restore(self, state):
        self.users, self.files, self.user_ids = dict(state[0]), dict(state[1]), dict(state[2])
        self.missing_tables, self.missing_columns, self.buckets = set(), set(), set(BUCKETS)
        self.sql("set session_replication_role = replica")
        self.sql("truncate " + ", ".join(f'public."{t}"' for t in self.tables) + " restart identity")
        for t in self.tables:
            self.sql(f'insert into public."{t}" select * from snap."{t}"')
            if t not in self.no_id and re.match(r"^\d+$", str((self.sql(f'select max(id) from public."{t}"') or [[""]])[0][0])):
                self.sql(f"select setval(pg_get_serial_sequence('public.\"{t}\"', 'id'), (select max(id) from public.\"{t}\")) "
                         f"where pg_get_serial_sequence('public.\"{t}\"', 'id') is not null")
        self.sql("set session_replication_role = origin")
