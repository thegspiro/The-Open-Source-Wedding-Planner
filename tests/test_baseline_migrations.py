"""Integration tests for scripts/baseline_migrations.py.

Each test builds a real SQLite database the way an installation would get one
(the app's startup create_all(), real migrations, or a mix), runs the tool in a
subprocess as an operator would, and checks the database afterwards.
"""

import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "scripts" / "baseline_migrations.py"


def _env(db_path, **extra):
    env = dict(os.environ)
    env.update({
        "DATABASE_URL": f"sqlite:///{db_path}",
        "SECRET_KEY": "baseline-test",
        "FLASK_APP": "app.py",
    })
    env.pop("SKIP_DB_CREATE_ALL", None)
    env.update(extra)
    return env


def _run(args, db_path, **extra):
    return subprocess.run(
        args, cwd=ROOT, env=_env(db_path, **extra),
        capture_output=True, text=True, timeout=300,
    )


def start_app(db_path):
    """What the app's startup does to a database: create_all()."""
    result = _run([sys.executable, "-c", "import app"], db_path)
    assert result.returncode == 0, result.stderr


def migrate(db_path, revision="head"):
    result = _run(["flask", "db", "upgrade", revision], db_path, SKIP_DB_CREATE_ALL="1")
    return result


def baseline(db_path, *args):
    return _run([sys.executable, str(TOOL), *args], db_path)


def revision_of(db_path):
    conn = sqlite3.connect(db_path)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'").fetchone():
            return None
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def structure(db_path):
    """Tables, column names and index names, ignoring alembic_version."""
    conn = sqlite3.connect(db_path)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' AND name != 'alembic_version'")]
        return {
            t: (
                sorted(r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')),
                sorted(r[1] for r in conn.execute(f'PRAGMA index_list("{t}")')
                       if not r[1].startswith("sqlite_autoindex")),
            )
            for t in tables
        }
    finally:
        conn.close()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def head_structure(tmp_path_factory):
    path = tmp_path_factory.mktemp("head") / "head.db"
    result = migrate(path)
    assert result.returncode == 0, result.stderr
    return structure(path)


class TestDatabaseCreatedByStartup:
    """The quick-start state: every table, no migration history."""

    def test_records_a_revision_and_upgrade_then_works(self, tmp_path, head_structure):
        db = tmp_path / "live.db"
        start_app(db)
        assert revision_of(db) is None
        # Without the baseline, upgrade replays the initial migration and fails.
        broken = tmp_path / "broken.db"
        broken.write_bytes(db.read_bytes())
        assert migrate(broken).returncode != 0

        result = baseline(db)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Recorded revision" in result.stdout
        assert revision_of(db) is not None

        upgraded = migrate(db)
        assert upgraded.returncode == 0, upgraded.stderr
        assert structure(db) == head_structure

    def test_keeps_rows(self, tmp_path):
        db = tmp_path / "live.db"
        start_app(db)
        conn = sqlite3.connect(db)
        conn.execute(
            "INSERT INTO user (email, password_hash, name, user_type) VALUES (?, ?, ?, ?)",
            ("someone@example.com", "x", "Someone", "self"))
        conn.commit()
        conn.close()

        assert baseline(db).returncode == 0
        assert migrate(db).returncode == 0
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT COUNT(*) FROM user").fetchone()[0] == 1
        conn.close()

    def test_does_not_run_reminders_against_any_database(self, tmp_path):
        """Importing the app starts the reminder thread, which emails due tasks.

        The tool imports the app for the live database and for every scratch
        copy. It must not process reminders in any of them: on a copy a sent
        reminder is never recorded, so the live app would send it again.
        """
        db = tmp_path / "live.db"
        start_app(db)
        conn = sqlite3.connect(db)
        conn.execute(
            "INSERT INTO wedding (id, couple_names, wedding_date, email) "
            "VALUES (1, 'A & B', '2030-01-01 00:00:00', 'couple@example.com')")
        conn.execute(
            "INSERT INTO task (wedding_id, title, due_date, completed, reminder_sent) "
            "VALUES (1, 'Due now', '2000-01-01 00:00:00', 0, 0)")
        conn.commit()
        conn.close()

        result = baseline(db, "--dry-run")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Error checking reminders" not in result.stderr
        assert "Reminder sent" not in result.stderr
        conn = sqlite3.connect(db)
        assert conn.execute("SELECT reminder_sent FROM task").fetchone()[0] == 0
        conn.close()

    def test_dry_run_records_nothing(self, tmp_path):
        db = tmp_path / "live.db"
        start_app(db)
        before = digest(db)
        result = baseline(db, "--dry-run")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "proven safe" in result.stdout
        assert "Dry run" in result.stdout
        assert revision_of(db) is None
        assert digest(db) == before


class TestNothingToDo:

    def test_already_has_history(self, tmp_path):
        db = tmp_path / "live.db"
        assert migrate(db).returncode == 0
        before_rev, before = revision_of(db), digest(db)
        result = baseline(db)
        assert result.returncode == 0
        assert "already has migration history" in result.stdout
        assert revision_of(db) == before_rev
        assert digest(db) == before

    def test_database_with_no_tables(self, tmp_path):
        db = tmp_path / "live.db"
        sqlite3.connect(db).close()
        result = baseline(db)
        assert result.returncode == 0
        assert "no tables yet" in result.stdout
        assert revision_of(db) is None

    def test_missing_database_is_not_created(self, tmp_path):
        db = tmp_path / "missing.db"
        result = baseline(db)
        assert result.returncode == 2
        assert "Database not found" in result.stdout
        assert not db.exists()


class TestRefusesWhatItCannotProve:

    def test_unknown_table_leaves_database_untouched(self, tmp_path):
        db = tmp_path / "live.db"
        start_app(db)
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE legacy_notes (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()
        before = digest(db)

        result = baseline(db)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "No revision could be proven safe" in result.stdout
        assert "unexpected table: legacy_notes" in result.stdout
        assert revision_of(db) is None
        assert digest(db) == before

    def test_older_install_updated_by_startup_is_refused(self, tmp_path):
        """Migrated to an early revision, history lost, then started on current code.

        Startup's create_all() adds the tables migration 9acbe1e907c8 creates,
        while the columns and indexes of later migrations stay missing. No
        revision upgrades that cleanly, so the tool must say so and change nothing.
        """
        db = tmp_path / "live.db"
        assert migrate(db, "a1c4e7b90f21").returncode == 0
        conn = sqlite3.connect(db)
        conn.execute("DROP TABLE alembic_version")
        conn.execute("DROP INDEX ix_guest_wedding_id")
        conn.commit()
        conn.close()
        start_app(db)
        before = digest(db)

        result = baseline(db)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "already exists" in result.stdout
        assert revision_of(db) is None
        assert digest(db) == before
