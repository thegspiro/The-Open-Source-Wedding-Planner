#!/usr/bin/env python3
"""Record which migration an existing database is at, so `flask db upgrade` works.

Why this exists: the app runs db.create_all() at import, which builds tables
straight from models.py and records nothing about migrations. A database that
has only ever been started that way has its tables but no `alembic_version`
row, so `flask db upgrade` starts again from the initial migration and fails
with "table ... already exists". Every Docker install that followed the quick
start is in that state. Worse, create_all() adds new tables on each upgrade but
never adds columns to existing ones, so a long-lived database can match no
single revision of the chain.

What it does: for each revision R, oldest first, it copies the database to a
scratch file, records R on the copy, and runs the real `flask db upgrade` on
the copy. R is accepted only if that upgrade succeeds, leaves the copy with
exactly the structure (tables, columns, indexes) that the full migration chain
produces, and keeps every row of every existing table. The first R accepted is
then recorded on the live database with `flask db stamp`, so the next
`flask db upgrade` replays exactly what was just proven to work. Choosing the
oldest such R means data steps in later migrations still run, which a database
built by create_all() never had.

The live database is only read, apart from that one `alembic_version` row. If
no revision is accepted, nothing is written; the reasons are printed and it
exits 1. Column types, nullability and defaults are not compared: SQLite
reports them differently for tables made by create_all() and by migrations
even when they are equivalent.

Usage (stop the app first, so nothing writes while it checks):
    python scripts/baseline_migrations.py            # check and record
    python scripts/baseline_migrations.py --dry-run  # check only

In Docker:
    docker compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 \\
        wedding-organizer python scripts/baseline_migrations.py

Exit status: 0 recorded, already had migration history, or no tables yet;
1 no revision could be proven safe; 2 could not run (database missing, not
SQLite, scratch build failed).
"""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Importing the app must not touch the schema: create_all() at import is
# exactly what put the database in this state. Nor may it start the reminder
# thread, which would process due reminders against the live database and
# every scratch copy.
os.environ["SKIP_DB_CREATE_ALL"] = "1"
os.environ["SKIP_REMINDER_THREAD"] = "1"

RESULT_MARKER = "BASELINE-RESULT-JSON:"
VERSION_TABLE = "alembic_version"


def snapshot(engine):
    """The parts of a database's structure that decide what a migration does."""
    import sqlalchemy as sa

    inspector = sa.inspect(engine)
    tables = {}
    for table in inspector.get_table_names():
        if table == VERSION_TABLE or table.startswith("sqlite_"):
            continue
        tables[table] = {
            "columns": sorted(c["name"] for c in inspector.get_columns(table)),
            "indexes": sorted(
                [ix["name"], list(ix["column_names"]), bool(ix["unique"])]
                for ix in inspector.get_indexes(table)
            ),
        }
    return tables


def row_counts(path):
    """Rows per table, read with sqlite3 directly so nothing is opened for writing."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'")]
        return {
            name: conn.execute(f'SELECT COUNT(*) FROM "{name.replace(chr(34), chr(34) * 2)}"').fetchone()[0]
            for name in names if name != VERSION_TABLE
        }
    finally:
        conn.close()


def differences(expected, actual):
    """Human-readable lines describing how `actual` differs from `expected`."""
    lines = []
    for table in sorted(set(expected) - set(actual)):
        lines.append(f"missing table: {table}")
    for table in sorted(set(actual) - set(expected)):
        lines.append(f"unexpected table: {table}")
    for table in sorted(set(expected) & set(actual)):
        want, have = expected[table], actual[table]
        for column in sorted(set(want["columns"]) - set(have["columns"])):
            lines.append(f"missing column: {table}.{column}")
        for column in sorted(set(have["columns"]) - set(want["columns"])):
            lines.append(f"unexpected column: {table}.{column}")
        want_ix = {json.dumps(ix) for ix in want["indexes"]}
        have_ix = {json.dumps(ix) for ix in have["indexes"]}
        for ix in sorted(want_ix - have_ix):
            lines.append(f"missing index on {table}: {json.loads(ix)[0]}")
        for ix in sorted(have_ix - want_ix):
            lines.append(f"unexpected index on {table}: {json.loads(ix)[0]}")
    return lines


# --- child modes --------------------------------------------------------------
# The app binds its database URL at import, so each scratch database is worked
# on in a fresh process with DATABASE_URL pointing at it.

def child_revisions():
    """Migrate an empty scratch database to head; report revisions and schema."""
    from alembic.script import ScriptDirectory
    from flask_migrate import upgrade

    from app import app
    from models import db

    with app.app_context():
        config = app.extensions["migrate"].migrate.get_config()
        script = ScriptDirectory.from_config(config)
        revisions = [rev.revision for rev in reversed(list(script.walk_revisions()))]
        upgrade()
        return {"revisions": revisions, "schema": snapshot(db.engine)}


def child_trial(revision):
    """Stamp a copy of the live database at `revision`, then upgrade it to head."""
    from flask_migrate import stamp, upgrade

    from app import app
    from models import db

    with app.app_context():
        stamp(revision=revision)
        upgrade()
        return {"schema": snapshot(db.engine)}


def run_child(database_path, *args):
    env = dict(os.environ)
    env["DATABASE_URL"] = "sqlite:///" + database_path
    env["SKIP_DB_CREATE_ALL"] = "1"
    env["SKIP_REMINDER_THREAD"] = "1"
    env.setdefault("SECRET_KEY", "migration-baseline")
    result = subprocess.run(
        [sys.executable, os.path.abspath(__file__), *args],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    for line in result.stdout.splitlines():
        if line.startswith(RESULT_MARKER):
            return json.loads(line[len(RESULT_MARKER):]), ""
    error_lines = [ln.strip() for ln in result.stderr.splitlines() if ln.strip()]
    # The traceback's exception line, not the "Background on this error" link
    # or SQL that SQLAlchemy prints after it.
    exception_lines = [ln for ln in error_lines
                       if ln.split(":", 1)[0].split(".")[-1].endswith(("Error", "Exception"))]
    if exception_lines:
        return None, exception_lines[-1][:300]
    return None, (error_lines[-1][:300] if error_lines else f"exit status {result.returncode}")


# --- main -----------------------------------------------------------------------

def live_database_path():
    from app import app
    from models import db

    with app.app_context():
        url = db.engine.url
        return url.get_backend_name(), url.database


def current_revision(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (VERSION_TABLE,)).fetchone()
        if not has_table:
            return None
        row = conn.execute(f"SELECT version_num FROM {VERSION_TABLE}").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def record(revision):
    from flask_migrate import stamp

    from app import app

    with app.app_context():
        stamp(revision=revision)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="report the revision that would be recorded, without recording it")
    parser.add_argument("--child-revisions", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--child-trial", metavar="REVISION", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.child_revisions:
        print(RESULT_MARKER + json.dumps(child_revisions()))
        return 0
    if args.child_trial:
        print(RESULT_MARKER + json.dumps(child_trial(args.child_trial)))
        return 0

    backend, path = live_database_path()
    if backend != "sqlite":
        print(f"Only SQLite databases are supported, not {backend}.")
        return 2
    if not path or path == ":memory:" or not os.path.isfile(path):
        print(f"Database not found at {path}. Nothing to baseline.")
        return 2

    current = current_revision(path)
    if current:
        print(f"{path} already has migration history (at {current}). Nothing to do.")
        return 0
    live_counts = row_counts(path)
    if not live_counts:
        print(f"{path} has no tables yet. Run `flask db upgrade` to create them.")
        return 0

    print(f"{path} has {len(live_counts)} tables and no migration history. "
          "Testing each migration revision on a copy...")

    with tempfile.TemporaryDirectory(prefix="baseline-") as scratch:
        chain, error = run_child(os.path.join(scratch, "chain.db"), "--child-revisions")
        if chain is None:
            print(f"Could not build the migration chain in a scratch database: {error}")
            return 2
        head_schema = chain["schema"]

        reasons = []
        for revision in chain["revisions"]:
            trial_path = os.path.join(scratch, f"trial-{revision}.db")
            shutil.copy2(path, trial_path)
            outcome, error = run_child(trial_path, "--child-trial", revision)
            if outcome is None:
                reasons.append(f"{revision}: upgrade fails ({error})")
                continue
            diffs = differences(head_schema, outcome["schema"])
            if diffs:
                shown = "; ".join(diffs[:5]) + (" ..." if len(diffs) > 5 else "")
                reasons.append(f"{revision}: upgrade does not produce the current schema ({shown})")
                continue
            after = row_counts(trial_path)
            lost = [t for t, n in live_counts.items() if after.get(t) != n]
            if lost:
                reasons.append(f"{revision}: upgrade changes row counts in {', '.join(sorted(lost))}")
                continue

            if args.dry_run:
                print(f"Revision {revision} is proven safe: upgrading from it on a copy "
                      "succeeded and kept every row. Dry run: nothing recorded.")
                return 0
            if current_revision(path):
                print("Migration history appeared while checking; something else is "
                      "using the database. Nothing recorded. Stop the app and retry.")
                return 2
            record(revision)
            print(f"Recorded revision {revision}. Upgrading from it on a copy succeeded "
                  "and kept every row; run `flask db upgrade` next.")
            return 0

    print("No revision could be proven safe, so nothing was recorded:")
    for reason in reasons:
        print(f"  {reason}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
