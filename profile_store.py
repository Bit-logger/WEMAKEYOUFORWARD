"""Where a job seeker's profile is stored: one table per section (supabase/migration_010_profile_tables.sql).

    seeker_basic, seeker_education, seeker_experience, seeker_skills, seeker_preferences

Before that migration has been run, everything stays in the old seeker_profiles table. Afterwards a person's old row is
copied to the new tables the first time they save something, or for everybody with tools/split_profiles.py. A row in
seeker_basic says that a person has been copied. The old rows are never changed again, so they serve as a backup.
"""
from datetime import datetime, timezone

import encryption as enc
from db import get_db

ONE_ROW = {
    "seeker_basic": ("headline", "phone", "location", "no_experience"),
    "seeker_skills": ("skills", "interests"),
    "seeker_preferences": ("pref_job_type", "pref_work_mode", "pref_location", "work_rights", "linkedin", "portfolio",
                           "visible_to_employers"),
}
# table -> (profile field, {name in the profile: column})
MANY_ROWS = {
    "seeker_education": ("education", {k: k for k in ("qualification", "institution", "year")}),
    "seeker_experience": ("experience", {"title": "title", "company": "company", "start": "started", "end": "ended",
                                         "description": "description"}),
}
LISTS = ("education", "experience", "skills", "interests")
FLAGS = ("no_experience", "visible_to_employers")
FIELDS = {f for fields in ONE_ROW.values() for f in fields} | {"education", "experience"}
_split = False              # True once this process has seen the new tables


def empty(seeker_id):
    return {"seeker_id": seeker_id, "updated_at": "",
            **{f: [] if f in LISTS else False if f in FLAGS else "" for f in FIELDS}}


def _now():
    return datetime.now(timezone.utc).isoformat()


def is_split():
    """Has migration_010 been run? Only "no such table" means no; any other database error is raised."""
    global _split
    if not _split:
        try:
            get_db().table("seeker_basic").select("seeker_id").limit(1).execute()
            _split = True
        except Exception as exc:
            if getattr(exc, "code", None) not in ("PGRST205", "42P01"):
                raise
    return _split


def _rows(table, ids):
    out = []
    for start in range(0, len(ids), 200):           # ids travel in the URL, and 200 people have at most 1,000 rows
        out += get_db().table(table).select("*").in_("seeker_id", ids[start:start + 200]).execute().data or []
    return [enc.decrypt_row(table, r) for r in out]


def _old(ids):
    out = {}
    for row in _rows("seeker_profiles", ids):
        for key in LISTS:
            row[key] = enc.decrypt_json(row.get(key), [])       # may come back as JSON text
        out[row["seeker_id"]] = row
    return out


def load(ids, with_history=True):
    """{seeker id: profile}. with_history=False leaves out education and experience."""
    ids = list(ids)
    out = {}
    if ids and is_split():
        tables = {t: _rows(t, ids) for t in ONE_ROW}
        out = {r["seeker_id"]: empty(r["seeker_id"]) for r in tables["seeker_basic"]}
        for table, rows in tables.items():
            for r in rows:
                if r["seeker_id"] in out:
                    person = out[r["seeker_id"]]
                    person.update({f: r[f] for f in ONE_ROW[table]},
                                  updated_at=max(person["updated_at"], r["updated_at"] or ""))
        if with_history and out:
            for table, (field, columns) in MANY_ROWS.items():
                for r in sorted(_rows(table, list(out)), key=lambda r: r["position"]):
                    out[r["seeker_id"]][field].append({k: r[c] for k, c in columns.items()})
    left = [i for i in ids if i not in out]
    return {**out, **(_old(left) if left else {})}


def visible(limit=1000):
    """Profiles of the people who may be shown to employers, latest first, without education and experience."""
    def ids_in(table):
        ids = []
        while len(ids) < limit:                     # the database answers with at most 1,000 rows at a time
            size = min(1000, limit - len(ids))
            page = get_db().table(table).select("seeker_id").eq("visible_to_employers", True) \
                .order("updated_at", desc=True).order("seeker_id").range(len(ids), len(ids) + size - 1).execute().data or []
            ids += [r["seeker_id"] for r in page]
            if len(page) < size:
                break
        return ids
    ids = ids_in("seeker_profiles") + (ids_in("seeker_preferences") if is_split() else [])
    return sorted(load(dict.fromkeys(ids), with_history=False).values(), key=lambda p: p["updated_at"] or "", reverse=True)


def create(seeker_id):
    table = "seeker_basic" if is_split() else "seeker_profiles"
    get_db().table(table).upsert({"seeker_id": seeker_id}, on_conflict="seeker_id").execute()


def save(seeker_id, values):
    """Save some fields of a profile and leave the others as they are."""
    if not is_split():
        get_db().table("seeker_profiles").upsert(enc.encrypt_row("seeker_profiles", {
            **values, "seeker_id": seeker_id, "updated_at": _now()}), on_conflict="seeker_id").execute()
        return
    if not get_db().table("seeker_basic").select("seeker_id").eq("seeker_id", seeker_id).limit(1).execute().data:
        split(seeker_id)
    _write(seeker_id, values)


def split(seeker_id):
    """Copy a person's old row to the new tables. seeker_basic is written last: it says that the copy is complete."""
    old = _old([seeker_id]).get(seeker_id, {})
    _write(seeker_id, {f: old[f] for f in FIELDS if f in old}, first_time=True)


def _write(seeker_id, values, first_time=False):
    for table, (field, columns) in MANY_ROWS.items():
        if field not in values:
            continue
        rows = [enc.encrypt_row(table, {"seeker_id": seeker_id, "position": n,
                                        **{c: str(r.get(k) or "") for k, c in columns.items()}})
                for n, r in enumerate(values[field])]
        if rows:
            get_db().table(table).upsert(rows, on_conflict="seeker_id,position").execute()
        get_db().table(table).delete().eq("seeker_id", seeker_id).gte("position", len(rows)).execute()
    for table in ("seeker_skills", "seeker_preferences", "seeker_basic"):
        row = {f: values[f] for f in ONE_ROW[table] if f in values}
        if row or (first_time and table == "seeker_basic"):
            get_db().table(table).upsert(enc.encrypt_row(table, {**row, "seeker_id": seeker_id, "updated_at": _now()}),
                                         on_conflict="seeker_id").execute()
