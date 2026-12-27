"""The SQL files create every table and column the application uses, and close every table to browsers.

(Replaces two tests that were always skipped and only looked whether two settings were present.)"""
import re
from pathlib import Path

from tests.fake_supabase import SCHEMA

SQL = "\n".join(re.sub(r"--[^\n]*", "", p.read_text(encoding="utf-8")).lower()
                for p in sorted((Path(__file__).resolve().parent.parent / "supabase").glob("*.sql")))


def columns(table):
    created = re.findall(rf"create table if not exists (?:public\.)?{table}\s*\((.*?)\n\s*\);", SQL, re.S)
    names = set()
    for body in created:
        flat = re.sub(r"\([^()]*\)", "", re.sub(r"\([^()]*\)", "", body))
        names |= {part.split()[0].strip('"') for part in flat.split(",") if part.split()}
    for change in re.findall(rf"alter table (?:if exists )?(?:public\.)?{table}\b(.*?);", SQL, re.S):
        names |= set(re.findall(r"add column (?:if not exists )?(\w+)", change))
    return names


def test_the_sql_files_create_everything_the_application_uses():
    missing = {t: sorted(set(cols) - columns(t)) for t, cols in SCHEMA.items()}
    assert {t: c for t, c in missing.items() if c} == {}


def test_browsers_cannot_read_any_table():
    looped = " ".join(re.findall(r"array\[(.*?)\]", SQL, re.S))
    open_tables = [t for t in SCHEMA if not re.search(rf"alter table (?:if exists )?(?:public\.)?{t}\s+enable row level security", SQL)
                   and f"'{t}'" not in looped]
    assert open_tables == [] and "create policy" not in SQL
