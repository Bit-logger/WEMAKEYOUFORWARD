"""Copy every job seeker profile from seeker_profiles to the tables of migration_010.

    python tools/split_profiles.py          counts only, changes nothing
    python tools/split_profiles.py --run    copies, then compares each copy with the original

Uses the database in .env. Safe to run again: people who were copied before are skipped, and the old table is not changed.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(run):
    import profile_store
    from job_store import _all_rows
    from db import get_db

    if not profile_store.is_split():
        sys.exit("The new tables do not exist yet. Run supabase/migration_010_profile_tables.sql first.")
    ids = lambda table: [r["seeker_id"] for r in _all_rows(  # noqa: E731
        lambda: get_db().table(table).select("seeker_id").order("seeker_id"))]
    done = set(ids("seeker_basic"))
    todo = [i for i in ids("seeker_profiles") if i not in done]
    print(f"{len(done)} profiles are in the new tables, {len(todo)} still have to be copied.")
    if not run:
        return 0
    wrong = []
    for seeker_id in todo:
        old = profile_store._old([seeker_id])[seeker_id]
        profile_store.split(seeker_id)
        new = profile_store.load([seeker_id])[seeker_id]
        texts = lambda rows: [{k: str(x or "") for k, x in r.items() if x} for r in rows]  # noqa: E731
        if any((texts(old[f]) != texts(new[f])) if f in ("education", "experience") else (old.get(f) or "") != (new[f] or "")
               for f in profile_store.FIELDS if f in old):
            wrong.append(seeker_id)
    print(f"Copied {len(todo)}. Different from the original: {wrong or 'none'}")
    return 1 if wrong else 0


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    sys.exit(main("--run" in sys.argv[1:]))
