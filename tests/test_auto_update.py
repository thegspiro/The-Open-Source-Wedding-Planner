"""Integration tests for scripts/auto-update.sh.

Each test builds a throwaway "GitHub" (a local bare repository), a deployed
clone of it holding a copy of the real script, and a stand-in `docker` command
on PATH. The stand-in records every call and simulates build, migration and
health-check outcomes, so the script's real git, backup and rollback logic runs
against real files without Docker or the network.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "auto-update.sh"
ORIGINAL_DB = b"original database contents"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("sh") is None,
    reason="auto-update tests need git and a POSIX sh",
)

# Stand-in for `docker`. Behaviour is driven by environment variables:
#   STUB_BUILD_RC     exit status of `compose build` (default 0)
#   STUB_MIGRATE_RC   exit status of `compose run ... flask db upgrade` (default 0)
#   STUB_RUNNING      what `inspect` reports for State.Running (default true)
#   STUB_HEALTH       force a health status; otherwise the app is unhealthy
#                     exactly when the checked-out code contains a BROKEN file
FAKE_DOCKER = r"""#!/bin/sh
printf '%s\n' "$*" >>"$STUB_CALLS"
if [ "$1" = inspect ]; then
    case "$3" in
        *State.Running*) echo "${STUB_RUNNING:-true}" ;;
        *Health*)
            if [ -n "${STUB_HEALTH:-}" ]; then echo "$STUB_HEALTH"
            elif [ -f BROKEN ]; then echo unhealthy
            else echo healthy
            fi ;;
    esac
    exit 0
fi
[ "$1" = compose ] || exit 1
case "$2" in
    version) exit 0 ;;
    ps) echo fakecontainerid ;;
    build) exit "${STUB_BUILD_RC:-0}" ;;
    stop|up) exit 0 ;;
    run)
        printf ' migrated' >>instance/wedding_organizer.db
        exit "${STUB_MIGRATE_RC:-0}" ;;
    *) exit 1 ;;
esac
"""


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    """A deployed clone on `main`, its upstream, and a stand-in docker."""
    for var, value in {
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(var, value)

    upstream = tmp_path / "upstream.git"
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(upstream))

    author = tmp_path / "author"
    _git(tmp_path, "clone", "--quiet", str(upstream), str(author))
    _git(author, "checkout", "--quiet", "-B", "main")
    (author / "scripts").mkdir()
    shutil.copy(SCRIPT, author / "scripts" / "auto-update.sh")
    (author / ".gitignore").write_text(
        "instance/\nbackups/\nlogs/\n.auto-update.lock/\n"
    )
    (author / "app.txt").write_text("version 1\n")
    _git(author, "add", "-A")
    _git(author, "commit", "--quiet", "-m", "v1")
    _git(author, "push", "--quiet", "origin", "main")

    deploy = tmp_path / "deploy"
    _git(tmp_path, "clone", "--quiet", str(upstream), str(deploy))
    (deploy / "instance").mkdir()
    (deploy / "instance" / "wedding_organizer.db").write_bytes(ORIGINAL_DB)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "docker-calls.log"
    calls.write_text("")

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_CALLS", str(calls))
    monkeypatch.setenv("AUTO_UPDATE_HEALTH_INTERVAL", "0")
    monkeypatch.setenv("AUTO_UPDATE_HEALTH_TIMEOUT", "2")
    for var in ("STUB_BUILD_RC", "STUB_MIGRATE_RC", "STUB_RUNNING", "STUB_HEALTH"):
        monkeypatch.delenv(var, raising=False)

    class Deployment:
        path = deploy
        db = deploy / "instance" / "wedding_organizer.db"
        log = deploy / "logs" / "auto-update.log"

        @staticmethod
        def push_commit(message="v2", files=None):
            for name, content in (files or {"app.txt": "version 2\n"}).items():
                (author / name).write_text(content)
            _git(author, "add", "-A")
            _git(author, "commit", "--quiet", "-m", message)
            _git(author, "push", "--quiet", "origin", "main")
            return _git(author, "rev-parse", "HEAD")

        @staticmethod
        def head():
            return _git(deploy, "rev-parse", "HEAD")

        @staticmethod
        def docker_calls():
            return calls.read_text().splitlines()

        @staticmethod
        def run():
            return subprocess.run(
                ["sh", str(deploy / "scripts" / "auto-update.sh")],
                capture_output=True, text=True, timeout=60,
            )

        @staticmethod
        def backups(kind):
            return sorted((deploy / "backups").glob(f"wedding_organizer_{kind}_*.db"))

    return Deployment


def _ran(calls, fragment):
    return any(fragment in call for call in calls)


def _lifecycle(calls):
    """The build/stop/run/up calls, without the health-check polling."""
    return [c for c in calls if c.split()[:2] in (
        ["compose", "build"], ["compose", "stop"], ["compose", "run"], ["compose", "up"])]


class TestNoUpdateNeeded:

    def test_up_to_date_does_nothing(self, deployment):
        before = deployment.head()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Already up to date" in result.stdout
        assert deployment.head() == before
        assert not _ran(deployment.docker_calls(), "compose build")
        assert deployment.db.read_bytes() == ORIGINAL_DB

    def test_skips_when_app_not_running(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_RUNNING", "false")
        result = deployment.run()
        assert result.returncode == 0
        assert "No running 'wedding-organizer' container" in result.stdout
        assert deployment.head() == before
        assert not _ran(deployment.docker_calls(), "compose build")


class TestSuccessfulUpdate:

    def test_updates_backs_up_migrates_and_restarts_in_order(self, deployment):
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new
        assert (deployment.path / "app.txt").read_text() == "version 2\n"

        backups = deployment.backups("pre_update")
        assert len(backups) == 1
        assert backups[0].read_bytes() == ORIGINAL_DB
        assert deployment.db.read_bytes() == ORIGINAL_DB + b" migrated"

        assert _lifecycle(deployment.docker_calls()) == [
            "compose build wedding-organizer",
            "compose stop wedding-organizer",
            "compose run --rm -T -e SKIP_DB_CREATE_ALL=1 wedding-organizer flask db upgrade",
            "compose up -d wedding-organizer",
        ]
        assert "Update complete" in deployment.log.read_text()

    def test_second_run_after_update_is_a_no_op(self, deployment):
        deployment.push_commit()
        assert deployment.run().returncode == 0
        result = deployment.run()
        assert result.returncode == 0
        assert "Already up to date" in result.stdout
        assert len(deployment.backups("pre_update")) == 1


class TestRollback:

    def test_build_failure_keeps_old_version_running(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_BUILD_RC", "1")
        result = deployment.run()
        assert result.returncode == 1
        assert deployment.head() == before
        calls = deployment.docker_calls()
        assert not _ran(calls, "compose stop")
        assert not _ran(calls, "compose up")
        assert deployment.db.read_bytes() == ORIGINAL_DB

    def test_migration_failure_restores_code_and_database(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == before
        assert deployment.db.read_bytes() == ORIGINAL_DB
        failed = deployment.backups("failed_update")
        assert len(failed) == 1
        assert failed[0].read_bytes() == ORIGINAL_DB + b" migrated"
        assert "Rolled back" in result.stdout
        assert _lifecycle(deployment.docker_calls()) == [
            "compose build wedding-organizer",
            "compose stop wedding-organizer",
            "compose run --rm -T -e SKIP_DB_CREATE_ALL=1 wedding-organizer flask db upgrade",
            # Rollback: stop, rebuild the previous code, start it again.
            "compose stop wedding-organizer",
            "compose build wedding-organizer",
            "compose up -d wedding-organizer",
        ]

    def test_unhealthy_new_version_is_rolled_back(self, deployment):
        before = deployment.head()
        deployment.push_commit(files={"app.txt": "version 2\n", "BROKEN": "x\n"})
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "health check" in result.stdout
        assert deployment.head() == before
        assert not (deployment.path / "BROKEN").exists()
        assert deployment.db.read_bytes() == ORIGINAL_DB

    def test_failed_rollback_exits_2(self, deployment, monkeypatch):
        deployment.push_commit()
        monkeypatch.setenv("STUB_HEALTH", "unhealthy")
        result = deployment.run()
        assert result.returncode == 2
        assert "ROLLBACK FAILED" in result.stdout
        # The database is still restored even though the restart failed.
        assert deployment.db.read_bytes() == ORIGINAL_DB


class TestRefusesUnsafeStates:

    def test_local_changes_to_tracked_files(self, deployment):
        before = deployment.head()
        deployment.push_commit()
        (deployment.path / "app.txt").write_text("edited on the server\n")
        result = deployment.run()
        assert result.returncode == 1
        assert "local changes" in result.stdout
        assert deployment.head() == before
        assert (deployment.path / "app.txt").read_text() == "edited on the server\n"

    def test_not_on_main(self, deployment):
        deployment.push_commit()
        _git(deployment.path, "checkout", "--quiet", "-b", "experiment")
        result = deployment.run()
        assert result.returncode == 1
        assert "not 'main'" in result.stdout
        assert not _ran(deployment.docker_calls(), "compose build")

    def test_local_commits_not_on_main(self, deployment):
        deployment.push_commit()
        (deployment.path / "local.txt").write_text("local\n")
        _git(deployment.path, "add", "local.txt")
        _git(deployment.path, "commit", "--quiet", "-m", "local only")
        local = deployment.head()
        result = deployment.run()
        assert result.returncode == 1
        assert "not on origin/main" in result.stdout
        assert deployment.head() == local

    def test_missing_database(self, deployment):
        before = deployment.head()
        deployment.push_commit()
        deployment.db.unlink()
        result = deployment.run()
        assert result.returncode == 1
        assert "Database not found" in result.stdout
        assert deployment.head() == before

    def test_invalid_timeout_setting(self, deployment, monkeypatch):
        monkeypatch.setenv("AUTO_UPDATE_HEALTH_TIMEOUT", "3; rm -rf /")
        result = deployment.run()
        assert result.returncode == 1
        assert "whole number" in result.stdout
        assert deployment.docker_calls() == []


class TestLocking:

    def test_live_lock_blocks_a_second_run(self, deployment):
        deployment.push_commit()
        lock = deployment.path / ".auto-update.lock"
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        result = deployment.run()
        assert result.returncode == 1
        assert "still running" in result.stdout
        assert lock.exists()
        assert not _ran(deployment.docker_calls(), "compose build")

    def test_stale_lock_is_cleared(self, deployment):
        new = deployment.push_commit()
        lock = deployment.path / ".auto-update.lock"
        lock.mkdir()
        dead = subprocess.Popen(["true"])
        dead.wait()
        (lock / "pid").write_text(str(dead.pid))
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new
        assert not lock.exists()

    def test_lock_released_after_run(self, deployment):
        deployment.run()
        assert not (deployment.path / ".auto-update.lock").exists()
