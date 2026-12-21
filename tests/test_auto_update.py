"""Integration tests for scripts/auto-update.sh.

Each test builds a throwaway "GitHub" (a local bare repository), a deployed
clone of it holding a copy of the real script, and a stand-in `docker` command
on PATH. The stand-in records every call and simulates the container (its
DATABASE_URL, mounts, running state and health) and the outcome of each build,
baseline and migration step, so the script's real git, backup, locking and
rollback logic runs against real files without Docker or the network.
"""

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

# The script and these tests need a POSIX system; skip the whole module, not
# just its tests, so collection does not fail where fcntl does not exist.
fcntl = pytest.importorskip("fcntl", reason="auto-update tests need a POSIX system")

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "auto-update.sh"
ORIGINAL_DB = b"original database contents"
COMPOSE_RUN_PREFIX = "compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer"
BASELINE_CALL = f"{COMPOSE_RUN_PREFIX} python scripts/baseline_migrations.py"
UPGRADE_CALL = f"{COMPOSE_RUN_PREFIX} flask db upgrade"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("sh") is None,
    reason="auto-update tests need git and a POSIX sh",
)

# Stand-in for `docker`, run with the clone as its working directory. Driven by:
#   STUB_DATABASE_URL     what the container's DATABASE_URL is (default unset)
#   STUB_NEW_DATABASE_URL what the updated configuration's DATABASE_URL is
#                         (default: the same as STUB_DATABASE_URL)
#   STUB_NEW_MOUNT_SRC    host directory the updated configuration mounts at
#                         /app/instance (default: the clone's instance/)
#   STUB_BLOCK_STATE_ON_STOP  make the state file unwritable at the first stop
#   STUB_LEAVE_JOURNAL    the migration leaves a SQLite "-journal" behind
#   STUB_JOURNAL_MODE     the mode of that journal (default: from the umask)
#   STUB_SETTLE_RC        exit status of the SQLite settle step; on success
#                         it removes a non-empty "-journal" (a hot journal is
#                         rolled back) and leaves an empty one (inactive)
#   STUB_DB_FILE          the file a migration modifies, relative to the clone
#   STUB_BUILD_RC         exit status of every `compose build`
#   STUB_BUILD_FAIL_AFTER builds that succeed before builds start failing
#   STUB_BASELINE_RC      exit status of the baseline step
#   STUB_MIGRATE_RC       exit status of `flask db upgrade`
#   STUB_MIGRATE_SLEEP    seconds the migration takes
#   STUB_BUILD_SLEEP      seconds the first build takes
#   STUB_BLOCK_STATE_ON_PROBE  make the state file unwritable when the new
#                         configuration is probed (before the stop)
#   STUB_STOP_FAIL_FROM   the first `compose stop` (1-based) that fails
#   STUB_STUCK_RUNNING    report the container running even after a stop
#   STUB_NOT_RUNNING      report no running container at all
#   STUB_HEALTH           force a health status; otherwise unhealthy exactly
#                         when the checked-out code contains a BROKEN file
FAKE_DOCKER = r"""#!/bin/sh
printf '%s\n' "$*" >>"$STUB_STATE/calls"
count() { n=$(cat "$STUB_STATE/$1" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" >"$STUB_STATE/$1"; echo "$n"; }
if [ "$1" = rm ]; then
    case "$*" in
        *orphan1*) kill "$(cat "$STUB_STATE/oneoff")" 2>/dev/null; rm -f "$STUB_STATE/oneoff" ;;
    esac
    exit 0
fi
if [ "$1" = ps ]; then
    [ -f "$STUB_STATE/oneoff" ] && echo orphan1
    exit 0
fi
if [ "$1" = inspect ]; then
    case "$3" in
        *Mounts*)
            case "$4" in
                *probe*) printf '/app/instance\t%s\n' "${STUB_NEW_MOUNT_SRC:-$PWD/instance}" ;;
                *) printf '/app/instance\t%s/instance\n' "$PWD" ;;
            esac ;;
        *State.Running*)
            if [ -n "${STUB_NOT_RUNNING:-}" ]; then echo false
            elif [ -n "${STUB_STUCK_RUNNING:-}" ]; then echo true
            elif [ -f "$STUB_STATE/stopped" ]; then echo false
            else echo true
            fi ;;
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
    exec) printf '%s' "${STUB_DATABASE_URL:-}" ;;
    build)
        n=$(count builds)
        [ "$n" -eq 1 ] && sleep "${STUB_BUILD_SLEEP:-0}"
        if [ -n "${STUB_BUILD_FAIL_AFTER:-}" ] && [ "$n" -gt "$STUB_BUILD_FAIL_AFTER" ]; then exit 1; fi
        exit "${STUB_BUILD_RC:-0}" ;;
    stop)
        n=$(count stops)
        if [ -n "${STUB_BLOCK_STATE_ON_STOP:-}" ] && [ "$n" -eq 1 ]; then mkdir .auto-update.state.tmp; fi
        if [ -n "${STUB_STOP_FAIL_FROM:-}" ] && [ "$n" -ge "$STUB_STOP_FAIL_FROM" ]; then exit 1; fi
        touch "$STUB_STATE/stopped" ;;
    up) rm -f "$STUB_STATE/stopped" ;;
    run)
        case "$*" in
            *"--entrypoint sh"*)
                if [ -n "${STUB_BLOCK_STATE_ON_PROBE:-}" ]; then mkdir .auto-update.state.tmp; fi
                printf '%s' "${STUB_NEW_DATABASE_URL-${STUB_DATABASE_URL:-}}"
                exit 0 ;;
            *"--entrypoint python"*)
                [ "${STUB_SETTLE_RC:-0}" -eq 0 ] || exit "$STUB_SETTLE_RC"
                j="${STUB_DB_FILE:-instance/wedding_organizer.db}-journal"
                if [ -s "$j" ]; then rm -f "$j"; fi
                exit 0 ;;
            *baseline_migrations.py*) exit "${STUB_BASELINE_RC:-0}" ;;
        esac
        # A one-off container: it keeps running if this run is killed.
        echo "$$" >"$STUB_STATE/oneoff"
        sleep "${STUB_MIGRATE_SLEEP:-0}"
        printf ' migrated' >>"${STUB_DB_FILE:-instance/wedding_organizer.db}"
        rm -f "$STUB_STATE/oneoff"
        if [ -n "${STUB_LEAVE_JOURNAL:-}" ]; then
            printf 'hot journal' >"${STUB_DB_FILE:-instance/wedding_organizer.db}-journal"
            if [ -n "${STUB_JOURNAL_MODE:-}" ]; then
                chmod "$STUB_JOURNAL_MODE" "${STUB_DB_FILE:-instance/wedding_organizer.db}-journal"
            fi
        fi
        exit "${STUB_MIGRATE_RC:-0}" ;;
    *) exit 1 ;;
esac
"""

STUB_VARS = (
    "STUB_DATABASE_URL", "STUB_DB_FILE", "STUB_BUILD_RC", "STUB_BUILD_FAIL_AFTER",
    "STUB_BASELINE_RC", "STUB_MIGRATE_RC", "STUB_MIGRATE_SLEEP", "STUB_STOP_FAIL_FROM",
    "STUB_STUCK_RUNNING", "STUB_NOT_RUNNING", "STUB_HEALTH", "AUTO_UPDATE_LOCK",
    "STUB_NEW_DATABASE_URL", "STUB_NEW_MOUNT_SRC", "STUB_BLOCK_STATE_ON_STOP",
    "STUB_LEAVE_JOURNAL", "STUB_SETTLE_RC", "STUB_JOURNAL_MODE", "STUB_BUILD_SLEEP",
    "STUB_BLOCK_STATE_ON_PROBE",
)


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    """A deployed clone on `main`, its upstream, and a stand-in docker."""
    return _make_deployment(tmp_path, monkeypatch)


def _make_deployment(tmp_path, monkeypatch):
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
    (author / "scripts" / "baseline_migrations.py").write_text("# stand-in\n")
    (author / ".gitignore").write_text(
        "instance/\nbackups/\nlogs/\n.auto-update.*\n"
    )
    (author / "app.txt").write_text("version 1\n")
    _git(author, "add", "-A")
    _git(author, "commit", "--quiet", "-m", "v1")
    _git(author, "push", "--quiet", "origin", "main")

    deploy = tmp_path / "deploy"
    _git(tmp_path, "clone", "--quiet", str(upstream), str(deploy))
    (deploy / "instance").mkdir()
    db = deploy / "instance" / "wedding_organizer.db"
    db.write_bytes(ORIGINAL_DB)
    db.chmod(0o644)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    state = tmp_path / "stub-state"
    state.mkdir()
    (state / "calls").write_text("")

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_STATE", str(state))
    monkeypatch.setenv("AUTO_UPDATE_HEALTH_INTERVAL", "0")
    monkeypatch.setenv("AUTO_UPDATE_HEALTH_TIMEOUT", "2")
    for var in STUB_VARS:
        monkeypatch.delenv(var, raising=False)

    class Deployment:
        path = deploy
        log = deploy / "logs" / "auto-update.log"
        state_file = deploy / ".auto-update.state"
        failed_file = deploy / ".auto-update.failed"
        script = deploy / "scripts" / "auto-update.sh"

        def __init__(self):
            self.db = db

        @staticmethod
        def push_commit(message="v2", files=None):
            for name, content in (files or {"app.txt": f"{message}\n"}).items():
                (author / name).write_text(content)
            _git(author, "add", "-A")
            _git(author, "commit", "--quiet", "-m", message)
            _git(author, "push", "--quiet", "origin", "main")
            return _git(author, "rev-parse", "HEAD")

        @staticmethod
        def head():
            # safe.directory: TestOwnership gives the clone to another account.
            return _git(deploy, "-c", "safe.directory=*", "rev-parse", "HEAD")

        @staticmethod
        def raw_docker_calls():
            return (state / "calls").read_text().splitlines()

        @staticmethod
        def docker_calls():
            """The calls, without the one-off label (its value depends on the path)."""
            return [re.sub(r"--label \S+ ", "", c) for c in Deployment.raw_docker_calls()]

        stub_state = state
        bin_path = bin_dir

        @staticmethod
        def run():
            return subprocess.run(
                ["sh", str(Deployment.script)],
                capture_output=True, text=True, timeout=60,
            )

        @staticmethod
        def backups(kind):
            return sorted((deploy / "backups").glob(f"wedding_organizer_{kind}_*.db"))

    return Deployment()


def _ran(calls, fragment):
    return any(fragment in call for call in calls)


PROBE = "probe the new configuration's database"
SETTLE = "let SQLite settle the database"


def _lifecycle(calls):
    """The build/stop/run/up calls, without the polling around them."""
    steps = [c for c in calls if c.split()[:2] in (
        ["compose", "build"], ["compose", "stop"], ["compose", "run"], ["compose", "up"])]
    return [PROBE if "--entrypoint sh" in c else SETTLE if "--entrypoint python" in c else c
            for c in steps]


UPDATE_STEPS = [
    "compose build wedding-organizer",
    PROBE,
    "compose stop wedding-organizer",
    SETTLE,
    BASELINE_CALL,
    UPGRADE_CALL,
]
ROLLBACK_STEPS = [
    "compose stop wedding-organizer",
    "compose build wedding-organizer",
    "compose up -d wedding-organizer",
]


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
        monkeypatch.setenv("STUB_NOT_RUNNING", "1")
        result = deployment.run()
        assert result.returncode == 0
        assert "No running 'wedding-organizer' container" in result.stdout
        assert deployment.head() == before
        assert not _ran(deployment.docker_calls(), "compose build")


class TestSuccessfulUpdate:

    def test_updates_backs_up_baselines_migrates_and_restarts_in_order(self, deployment):
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new
        assert (deployment.path / "app.txt").read_text() == "v2\n"

        backups = deployment.backups("pre_update")
        assert len(backups) == 1
        assert backups[0].read_bytes() == ORIGINAL_DB
        assert deployment.db.read_bytes() == ORIGINAL_DB + b" migrated"
        assert _lifecycle(deployment.docker_calls()) == UPDATE_STEPS + [
            "compose up -d wedding-organizer"]
        assert "Update complete" in deployment.log.read_text()
        assert not deployment.state_file.exists()
        assert not deployment.failed_file.exists()

    def test_backups_are_private(self, deployment):
        deployment.push_commit()
        assert deployment.run().returncode == 0
        backup = deployment.backups("pre_update")[0]
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600

    def test_second_run_after_update_is_a_no_op(self, deployment):
        deployment.push_commit()
        assert deployment.run().returncode == 0
        result = deployment.run()
        assert result.returncode == 0
        assert "Already up to date" in result.stdout
        assert len(deployment.backups("pre_update")) == 1


class TestFindsTheRealDatabase:

    def test_uses_database_url_not_the_default_file(self, deployment, monkeypatch):
        """A stale file at the default path must not be mistaken for the live one."""
        live = deployment.path / "instance" / "planner.db"
        live.write_bytes(b"live database")
        monkeypatch.setenv("STUB_DATABASE_URL", "sqlite:///planner.db")
        monkeypatch.setenv("STUB_DB_FILE", "instance/planner.db")
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        deployment.push_commit()

        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "database: " + str(live) in deployment.log.read_text()
        assert deployment.backups("pre_update")[0].read_bytes() == b"live database"
        assert live.read_bytes() == b"live database"
        assert deployment.db.read_bytes() == ORIGINAL_DB

    def test_absolute_url_is_mapped_through_the_mount(self, deployment, monkeypatch):
        (deployment.path / "instance" / "sub").mkdir()
        live = deployment.path / "instance" / "sub" / "w.db"
        live.write_bytes(b"live")
        monkeypatch.setenv("STUB_DATABASE_URL", "sqlite:////app/instance/sub/w.db")
        monkeypatch.setenv("STUB_DB_FILE", "instance/sub/w.db")
        deployment.push_commit()
        assert deployment.run().returncode == 0
        assert deployment.backups("pre_update")[0].read_bytes() == b"live"
        assert live.read_bytes() == b"live migrated"

    @pytest.mark.parametrize("url, message", [
        ("postgresql://planner:s3cret-pw@db/wedding", "not a SQLite file"),
        ("sqlite:////var/lib/wedding.db", "not on a mounted volume"),
        ("sqlite:///missing.db", "no file is there"),
    ])
    def test_refuses_what_it_cannot_back_up(self, deployment, monkeypatch, url, message):
        before = deployment.head()
        monkeypatch.setenv("STUB_DATABASE_URL", url)
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1
        assert message in result.stdout
        assert "s3cret-pw" not in result.stdout + result.stderr
        assert "s3cret-pw" not in deployment.log.read_text()
        assert deployment.head() == before
        assert not _ran(deployment.docker_calls(), "compose stop")

    def test_new_settings_pointing_at_another_database_are_refused(self, deployment, monkeypatch):
        """Migrating a file other than the one backed up would leave it unrecoverable."""
        before = deployment.head()
        (deployment.path / "instance" / "other.db").write_bytes(b"other")
        monkeypatch.setenv("STUB_NEW_DATABASE_URL", "sqlite:///other.db")
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "would use" in result.stdout
        assert deployment.head() == before
        calls = deployment.docker_calls()
        assert not _ran(calls, "compose stop")
        assert not _ran(calls, "compose run --rm")
        assert _ran(calls, "rm -f wedding-organizer-auto-update-probe-")

    def test_settings_refusal_is_retried_once_fixed(self, deployment, monkeypatch):
        """A refusal about this server's settings must not block the commit."""
        (deployment.path / "instance" / "other.db").write_bytes(b"other")
        monkeypatch.setenv("STUB_NEW_DATABASE_URL", "sqlite:///other.db")
        new = deployment.push_commit()
        assert deployment.run().returncode == 1
        assert not deployment.failed_file.exists()

        monkeypatch.delenv("STUB_NEW_DATABASE_URL")
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    def test_new_volume_is_refused(self, deployment, monkeypatch, tmp_path):
        other = tmp_path / "other-volume"
        other.mkdir()
        (other / "wedding_organizer.db").write_bytes(b"other")
        monkeypatch.setenv("STUB_NEW_MOUNT_SRC", str(other))
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1
        assert "would use" in result.stdout
        assert not _ran(deployment.docker_calls(), "compose stop")
        assert deployment.db.read_bytes() == ORIGINAL_DB


class TestRollback:

    def test_failed_reset_before_stop_keeps_the_recovery_record(self, deployment, monkeypatch):
        """If the code cannot be put back, the next run must, not skip the update."""
        old = deployment.head()
        real_git = shutil.which("git")
        fake_git = deployment.bin_path / "git"
        fake_git.write_text(
            "#!/bin/sh\n"
            '[ "$1" = reset ] && exit 1\n'
            f'exec "{real_git}" "$@"\n'
        )
        fake_git.chmod(0o755)
        monkeypatch.setenv("STUB_BUILD_RC", "1")
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 2, result.stdout + result.stderr
        assert "next run will finish putting it back" in result.stdout
        assert deployment.state_file.exists()
        assert not _ran(deployment.docker_calls(), "compose stop")

        fake_git.unlink()
        monkeypatch.delenv("STUB_BUILD_RC")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == old
        assert not deployment.state_file.exists()
        assert deployment.failed_file.read_text().strip() == new
        # The app was never stopped, so recovery must not stop it either.
        calls = deployment.docker_calls()
        assert not _ran(calls, "compose stop")
        assert not _ran(calls, "compose up")

    def test_recovery_before_the_stop_never_stops_the_app(self, deployment, monkeypatch):
        """A failed rebuild of the old image must not turn into an outage."""
        old = deployment.head()
        (deployment.path / "instance" / "other.db").write_bytes(b"other")
        monkeypatch.setenv("STUB_NEW_DATABASE_URL", "sqlite:///other.db")
        monkeypatch.setenv("STUB_BUILD_FAIL_AFTER", "1")  # the old image will not build
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 2, result.stdout + result.stderr
        assert "PHASE=before_stop" in deployment.state_file.read_text()

        result = deployment.run()  # still cannot build
        assert result.returncode == 2, result.stdout + result.stderr
        assert deployment.state_file.exists()

        monkeypatch.delenv("STUB_BUILD_FAIL_AFTER")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == old
        assert not deployment.state_file.exists()
        assert not deployment.failed_file.exists()  # a settings refusal is retried
        calls = deployment.docker_calls()
        assert not _ran(calls, "compose stop")
        assert not _ran(calls, "compose up")

    def test_state_without_a_phase_is_rolled_back_fully(self, deployment):
        """Records written before phases existed may come from after the stop."""
        old = deployment.head()
        new = deployment.push_commit()
        _git(deployment.path, "pull", "--quiet", "--ff-only")
        deployment.state_file.write_text(
            f"OLD_REV={old}\nNEW_REV={new}\nDB_FILE={deployment.db}\nBACKUP_FILE=\nRETRY=\n"
        )
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == old
        assert _ran(deployment.docker_calls(), "compose stop")

    def test_restore_waits_for_a_whole_copy_of_the_failed_database(self, deployment, monkeypatch):
        """Changes saved by the new version must survive a failed rollback copy."""
        real_cp = shutil.which("cp")
        fake_cp = deployment.bin_path / "cp"
        fake_cp.write_text(
            "#!/bin/sh\n"
            'for a in "$@"; do case "$a" in *failed_update*) exit 1 ;; esac; done\n'
            f'exec "{real_cp}" "$@"\n'
        )
        fake_cp.chmod(0o755)
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 2, result.stdout + result.stderr
        assert "could not keep a copy" in result.stdout
        migrated = deployment.db.read_bytes()
        assert migrated != ORIGINAL_DB  # not restored over
        assert deployment.state_file.exists()
        assert not deployment.backups("failed_update")

        fake_cp.unlink()
        monkeypatch.delenv("STUB_MIGRATE_RC")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert deployment.backups("failed_update")[0].read_bytes() == migrated

    @pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0, reason="root can write any file")
    def test_database_this_user_cannot_write_is_not_updated(self, deployment):
        """A rollback could not restore it, so nothing may start."""
        before = deployment.head()
        deployment.db.chmod(0o444)
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "could not be rolled back" in result.stdout
        assert deployment.head() == before
        assert not _ran(deployment.docker_calls(), "compose build")
        assert not deployment.state_file.exists()
        assert not deployment.failed_file.exists()

    def test_state_write_failing_before_the_build_is_retried(self, deployment):
        """A full disk is the server's problem, not the release's."""
        real_git = shutil.which("git")
        fake_git = deployment.bin_path / "git"
        fake_git.write_text(
            "#!/bin/sh\n"
            f'"{real_git}" "$@"; rc=$?\n'
            '[ "$1" = merge ] && mkdir .auto-update.state.tmp\n'
            'exit "$rc"\n'
        )
        fake_git.chmod(0o755)
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "new image is being built" in result.stdout
        assert not deployment.failed_file.exists()
        assert "Building the new image." not in result.stdout

        fake_git.unlink()
        (deployment.path / ".auto-update.state.tmp").rmdir()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    def test_state_write_failing_before_the_stop_is_retried(self, deployment, monkeypatch):
        monkeypatch.setenv("STUB_BLOCK_STATE_ON_PROBE", "1")
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "app is being stopped" in result.stdout
        assert not deployment.failed_file.exists()
        assert not _ran(deployment.docker_calls(), "compose stop")

        monkeypatch.delenv("STUB_BLOCK_STATE_ON_PROBE")
        (deployment.path / ".auto-update.state.tmp").rmdir()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    def test_build_failure_keeps_old_version_running(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_BUILD_FAIL_AFTER", "0")
        result = deployment.run()
        assert result.returncode == 1
        assert deployment.head() == before
        calls = deployment.docker_calls()
        assert not _ran(calls, "compose stop")
        assert not _ran(calls, "compose up")
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert not deployment.state_file.exists()

    def test_migration_failure_restores_code_and_database(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == before
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert stat.S_IMODE(deployment.db.stat().st_mode) == 0o644
        failed = deployment.backups("failed_update")
        assert len(failed) == 1
        assert failed[0].read_bytes() == ORIGINAL_DB + b" migrated"
        assert "Rolled back" in result.stdout
        assert _lifecycle(deployment.docker_calls()) == UPDATE_STEPS + ROLLBACK_STEPS
        assert not deployment.state_file.exists()

    def test_baseline_refusal_rolls_back_before_migrating(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_BASELINE_RC", "1")
        result = deployment.run()
        assert result.returncode == 1
        assert "no migration history" in result.stdout
        assert not _ran(deployment.docker_calls(), UPGRADE_CALL)
        assert deployment.head() == before
        assert deployment.db.read_bytes() == ORIGINAL_DB

    def test_unhealthy_new_version_is_rolled_back(self, deployment):
        before = deployment.head()
        deployment.push_commit(files={"app.txt": "version 2\n", "BROKEN": "x\n"})
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "health check" in result.stdout
        assert deployment.head() == before
        assert not (deployment.path / "BROKEN").exists()
        assert deployment.db.read_bytes() == ORIGINAL_DB

    def test_failed_rollback_exits_2_and_keeps_state(self, deployment, monkeypatch):
        deployment.push_commit()
        monkeypatch.setenv("STUB_HEALTH", "unhealthy")
        result = deployment.run()
        assert result.returncode == 2
        assert "ROLLBACK FAILED" in result.stdout
        # The database is still restored even though the restart failed.
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert deployment.state_file.exists()

    def test_rollback_moves_sqlite_journal_aside(self, deployment, monkeypatch):
        """A hot journal from the failed run must not be replayed into the restore."""
        deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        monkeypatch.setenv("STUB_LEAVE_JOURNAL", "1")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert not Path(f"{deployment.db}-journal").exists()
        failed = deployment.backups("failed_update")[0]
        moved = Path(f"{failed}-journal")
        assert moved.read_bytes() == b"hot journal"
        assert stat.S_IMODE(moved.stat().st_mode) == 0o600

    @staticmethod
    def _chmod_fails_on_journals(deployment):
        """Stand in for a journal owned by root while the script is not root."""
        fake = deployment.path.parent / "bin" / "chmod"
        fake.write_text(
            "#!/bin/sh\n"
            'for a in "$@"; do case "$a" in *-journal) exit 1 ;; esac; done\n'
            'exec /bin/chmod "$@"\n'
        )
        fake.chmod(0o755)

    def test_rollback_replaces_a_journal_it_cannot_chmod(self, deployment, monkeypatch):
        """A readable journal this user cannot chmod is swapped for a private copy."""
        self._chmod_fails_on_journals(deployment)
        deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        monkeypatch.setenv("STUB_LEAVE_JOURNAL", "1")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.db.read_bytes() == ORIGINAL_DB
        failed = deployment.backups("failed_update")[0]
        moved = Path(f"{failed}-journal")
        assert moved.read_bytes() == b"hot journal"
        assert stat.S_IMODE(moved.stat().st_mode) == 0o600
        assert not list(moved.parent.glob("*.private.*"))

    def test_rollback_accepts_a_private_journal_it_cannot_chmod(self, deployment, monkeypatch):
        """A journal only its owner can read is left as it is, and the rollback goes on."""
        self._chmod_fails_on_journals(deployment)
        deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        monkeypatch.setenv("STUB_LEAVE_JOURNAL", "1")
        monkeypatch.setenv("STUB_JOURNAL_MODE", "600")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.db.read_bytes() == ORIGINAL_DB
        failed = deployment.backups("failed_update")[0]
        assert stat.S_IMODE(Path(f"{failed}-journal").stat().st_mode) == 0o600

    def test_hot_journal_is_settled_by_sqlite_before_backup(self, deployment):
        """A hot journal left by a crash is rolled back by SQLite, then backed up."""
        journal = Path(f"{deployment.db}-journal")
        journal.write_bytes(b"from a crash")
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new
        assert not journal.exists()
        calls = _lifecycle(deployment.docker_calls())
        assert calls.index(SETTLE) < calls.index(BASELINE_CALL)
        assert _ran(deployment.docker_calls(), "/app/instance/wedding_organizer.db")

    def test_inactive_journal_does_not_block_updates(self, deployment):
        """SQLite ignores an inactive journal; so must the updater."""
        journal = Path(f"{deployment.db}-journal")
        journal.write_bytes(b"")
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    def test_settle_failure_is_retried_and_marks_nothing_failed(self, deployment, monkeypatch):
        before = deployment.head()
        monkeypatch.setenv("STUB_SETTLE_RC", "1")
        new = deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "could not settle" in result.stdout
        calls = deployment.docker_calls()
        assert not _ran(calls, BASELINE_CALL)
        assert not _ran(calls, UPGRADE_CALL)
        assert deployment.backups("pre_update") == []
        assert deployment.head() == before
        assert not deployment.failed_file.exists()

        monkeypatch.delenv("STUB_SETTLE_RC")
        again = deployment.run()
        assert again.returncode == 0, again.stdout + again.stderr
        assert deployment.head() == new

    def test_retry_survives_an_unfinished_rollback(self, deployment, monkeypatch):
        """If restarting after a retryable refusal fails, recovery keeps it retryable."""
        monkeypatch.setenv("STUB_SETTLE_RC", "1")
        monkeypatch.setenv("STUB_HEALTH", "unhealthy")
        new = deployment.push_commit()
        assert deployment.run().returncode == 2
        assert "RETRY=retry" in deployment.state_file.read_text()

        monkeypatch.delenv("STUB_SETTLE_RC")
        monkeypatch.delenv("STUB_HEALTH")
        recovered = deployment.run()
        assert recovered.returncode == 1, recovered.stdout + recovered.stderr
        assert not deployment.failed_file.exists()
        assert not deployment.state_file.exists()

        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    def test_retried_rollback_does_not_restore_again(self, deployment, monkeypatch):
        """Changes saved after the restore must survive the next run's retry."""
        deployment.push_commit()
        monkeypatch.setenv("STUB_HEALTH", "unhealthy")
        assert deployment.run().returncode == 2
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert "BACKUP_FILE=\n" in deployment.state_file.read_text()

        deployment.db.write_bytes(ORIGINAL_DB + b" RSVPs saved later")
        monkeypatch.delenv("STUB_HEALTH")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.db.read_bytes() == ORIGINAL_DB + b" RSVPs saved later"
        assert len(deployment.backups("failed_update")) == 1
        assert not deployment.state_file.exists()

    def test_unwritable_state_file_stops_before_any_change(self, deployment):
        before = deployment.head()
        (deployment.path / ".auto-update.state.tmp").mkdir()
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1
        assert "Could not write" in result.stdout
        assert deployment.head() == before
        assert not _ran(deployment.docker_calls(), "compose build")

    def test_backup_not_recorded_means_no_migration(self, deployment, monkeypatch):
        before = deployment.head()
        monkeypatch.setenv("STUB_BLOCK_STATE_ON_STOP", "1")
        deployment.push_commit()
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Could not record the backup" in result.stdout
        calls = deployment.docker_calls()
        assert not _ran(calls, BASELINE_CALL)
        assert not _ran(calls, UPGRADE_CALL)
        assert deployment.head() == before
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert _lifecycle(calls)[-1] == "compose up -d wedding-organizer"

    def test_database_not_restored_while_app_may_be_running(self, deployment, monkeypatch):
        """If the rollback cannot stop the new version, it must not touch its database."""
        new = deployment.push_commit(files={"app.txt": "version 2\n", "BROKEN": "x\n"})
        monkeypatch.setenv("STUB_STOP_FAIL_FROM", "2")
        result = deployment.run()
        assert result.returncode == 2
        assert "could not confirm the app is stopped" in result.stdout
        assert deployment.db.read_bytes() == ORIGINAL_DB + b" migrated"
        assert deployment.head() == new
        assert deployment.state_file.exists()

    def test_app_still_running_after_stop_blocks_the_update(self, deployment, monkeypatch):
        deployment.push_commit()
        monkeypatch.setenv("STUB_STUCK_RUNNING", "1")
        result = deployment.run()
        assert result.returncode == 2
        assert not _ran(deployment.docker_calls(), "compose run --rm")
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert deployment.backups("pre_update") == []

    def test_failed_commit_is_not_retried_until_a_newer_one(self, deployment, monkeypatch):
        failing = deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_RC", "1")
        assert deployment.run().returncode == 1
        assert deployment.failed_file.read_text().strip() == failing

        stops_before = deployment.docker_calls().count("compose stop wedding-organizer")
        again = deployment.run()
        assert again.returncode == 1
        assert "not retried" in again.stdout
        assert deployment.docker_calls().count("compose stop wedding-organizer") == stops_before

        monkeypatch.delenv("STUB_MIGRATE_RC")
        newer = deployment.push_commit("v3")
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == newer
        assert not deployment.failed_file.exists()


class TestInterruption:

    def test_sigterm_during_migration_rolls_back(self, deployment, monkeypatch):
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_MIGRATE_SLEEP", "3")
        proc = subprocess.Popen(
            ["sh", str(deployment.script)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.time() + 30
        while not _ran(deployment.docker_calls(), UPGRADE_CALL):
            assert time.time() < deadline, "migration never started"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)

        assert proc.returncode == 1, out + err
        assert "interrupted" in out, out + "\n---ERR---\n" + err
        assert deployment.head() == before
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert _lifecycle(deployment.docker_calls())[-1] == "compose up -d wedding-organizer"
        assert not deployment.state_file.exists()

    def test_migration_left_running_by_a_killed_run_is_removed(self, deployment, monkeypatch):
        """compose stop ignores one-off containers; the restore must not race one."""
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("AUTO_UPDATE_LOCK", "mkdir")
        monkeypatch.setenv("STUB_MIGRATE_SLEEP", "3")
        # No pipes: the orphaned migration would hold them open.
        proc = subprocess.Popen(
            ["sh", str(deployment.script)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        oneoff = deployment.stub_state / "oneoff"
        deadline = time.time() + 30
        while not (_ran(deployment.docker_calls(), UPGRADE_CALL) and oneoff.exists()):
            assert time.time() < deadline, "migration never started"
            time.sleep(0.05)
        proc.kill()  # the script only; its migration keeps running
        proc.wait(timeout=10)
        assert oneoff.exists(), "the migration should still be running"

        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Removing one-off containers" in result.stdout
        time.sleep(4)  # past the point where the migration would have written
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert deployment.head() == before
        assert not deployment.state_file.exists()

    def test_one_off_containers_carry_the_label(self, deployment):
        deployment.push_commit()
        assert deployment.run().returncode == 0
        runs = [c for c in deployment.raw_docker_calls() if c.startswith("compose run")]
        assert len(runs) == 4
        assert all(re.search(r"--label org\.wedding-organizer\.auto-update=\d+ ", c) for c in runs)

    def test_sigterm_during_the_build_does_not_stop_the_app(self, deployment, monkeypatch):
        before = deployment.head()
        new = deployment.push_commit()
        monkeypatch.setenv("STUB_BUILD_SLEEP", "2")
        proc = subprocess.Popen(
            ["sh", str(deployment.script)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.time() + 30
        while not _ran(deployment.docker_calls(), "compose build"):
            assert time.time() < deadline, "build never started"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)

        assert proc.returncode == 1, out + err
        assert "interrupted" in out
        assert deployment.head() == before
        assert not deployment.state_file.exists()
        assert deployment.failed_file.read_text().strip() == new
        assert not _ran(deployment.docker_calls(), "compose stop")

    def test_sigterm_during_the_build_keeps_the_record_if_the_old_image_fails(
            self, deployment, monkeypatch):
        """The interrupted build may have replaced the image; that must be put right."""
        before = deployment.head()
        deployment.push_commit()
        monkeypatch.setenv("STUB_BUILD_SLEEP", "2")
        monkeypatch.setenv("STUB_BUILD_FAIL_AFTER", "1")  # the old image will not build
        proc = subprocess.Popen(
            ["sh", str(deployment.script)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.time() + 30
        while not _ran(deployment.docker_calls(), "compose build"):
            assert time.time() < deadline, "build never started"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)

        assert proc.returncode == 2, out + err
        assert "PHASE=before_stop" in deployment.state_file.read_text()
        assert not _ran(deployment.docker_calls(), "compose stop")

        monkeypatch.delenv("STUB_BUILD_FAIL_AFTER")
        monkeypatch.delenv("STUB_BUILD_SLEEP")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == before
        assert not deployment.state_file.exists()
        assert not _ran(deployment.docker_calls(), "compose stop")

    def test_sigterm_before_the_build_does_not_need_the_old_image(self, deployment, monkeypatch):
        """Nothing has touched the image yet, so a failed rebuild must not block updates."""
        before = deployment.head()
        real_git = shutil.which("git")
        fake_git = deployment.bin_path / "git"
        fake_git.write_text(
            "#!/bin/sh\n"
            '[ "$1" = merge ] && sleep 2\n'
            f'exec "{real_git}" "$@"\n'
        )
        fake_git.chmod(0o755)
        monkeypatch.setenv("STUB_BUILD_RC", "1")
        new = deployment.push_commit()
        proc = subprocess.Popen(
            ["sh", str(deployment.script)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.time() + 30
        while not (deployment.state_file.exists()
                   and "PHASE=before_stop" in deployment.state_file.read_text()):
            assert time.time() < deadline, "the update never started"
            time.sleep(0.05)
        time.sleep(0.3)  # inside the fast-forward
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)

        assert proc.returncode == 1, out + err
        assert not deployment.state_file.exists()
        assert deployment.head() == before
        assert deployment.failed_file.read_text().strip() == new
        assert not _ran(deployment.docker_calls(), "compose stop")

    def test_recovery_before_the_build_does_not_need_the_old_image(self, deployment, monkeypatch):
        old = deployment.head()
        new = deployment.push_commit()
        _git(deployment.path, "pull", "--quiet", "--ff-only")
        deployment.state_file.write_text(
            f"OLD_REV={old}\nNEW_REV={new}\nDB_FILE={deployment.db}\nBACKUP_FILE=\n"
            "RETRY=\nPHASE=before_stop\nBUILD_STARTED=0\n"
        )
        monkeypatch.setenv("STUB_BUILD_RC", "1")
        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert deployment.head() == old
        assert not deployment.state_file.exists()
        assert not _ran(deployment.docker_calls(), "compose stop")

    def test_next_run_finishes_a_killed_update(self, deployment):
        """kill -9 or power loss leaves the state file; the next run rolls back."""
        old = deployment.head()
        backup_dir = deployment.path / "backups"
        backup_dir.mkdir()
        backup = backup_dir / "wedding_organizer_pre_update_20260101_030000.db"
        backup.write_bytes(ORIGINAL_DB)
        new = deployment.push_commit()
        _git(deployment.path, "pull", "--quiet", "--ff-only")
        deployment.db.write_bytes(ORIGINAL_DB + b" migrated")
        deployment.state_file.write_text(
            f"OLD_REV={old}\nNEW_REV={new}\n"
            f"DB_FILE={deployment.db}\nBACKUP_FILE=backups/{backup.name}\n")

        result = deployment.run()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "did not finish" in result.stdout
        assert deployment.head() == old
        assert deployment.db.read_bytes() == ORIGINAL_DB
        assert not deployment.state_file.exists()

    def _killed_update(self, deployment):
        old = deployment.head()
        backup_dir = deployment.path / "backups"
        backup_dir.mkdir()
        backup = backup_dir / "wedding_organizer_pre_update_20260101_030000.db"
        backup.write_bytes(ORIGINAL_DB)
        new = deployment.push_commit()
        _git(deployment.path, "pull", "--quiet", "--ff-only")
        deployment.db.write_bytes(ORIGINAL_DB + b" migrated")
        deployment.state_file.write_text(
            f"OLD_REV={old}\nNEW_REV={new}\n"
            f"DB_FILE={deployment.db}\nBACKUP_FILE=backups/{backup.name}\n")
        return old, new

    def test_recovery_keeps_local_edits(self, deployment):
        _, new = self._killed_update(deployment)
        (deployment.path / "app.txt").write_text("edited while troubleshooting\n")
        result = deployment.run()
        assert result.returncode == 2
        assert "checkout has changed" in result.stdout
        assert (deployment.path / "app.txt").read_text() == "edited while troubleshooting\n"
        assert deployment.head() == new
        assert deployment.db.read_bytes() == ORIGINAL_DB + b" migrated"
        assert deployment.state_file.exists()
        assert not _ran(deployment.docker_calls(), "compose stop")

    def test_recovery_refuses_another_branch(self, deployment):
        _, new = self._killed_update(deployment)
        _git(deployment.path, "checkout", "--quiet", "-b", "experiment")
        result = deployment.run()
        assert result.returncode == 2
        assert "checkout has changed" in result.stdout
        assert deployment.head() == new
        assert _git(deployment.path, "symbolic-ref", "--short", "HEAD") == "experiment"
        assert deployment.state_file.exists()

    def test_invalid_state_file_stops_everything(self, deployment):
        deployment.state_file.write_text("OLD_REV=$(rm -rf /)\n")
        result = deployment.run()
        assert result.returncode == 2
        assert "not valid" in result.stdout
        assert not _ran(deployment.docker_calls(), "compose stop")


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

    @pytest.mark.parametrize("var, value", [
        ("AUTO_UPDATE_HEALTH_TIMEOUT", "3; rm -rf /"),
        ("AUTO_UPDATE_LOCK", "none"),
    ])
    def test_invalid_settings(self, deployment, monkeypatch, var, value):
        monkeypatch.setenv(var, value)
        result = deployment.run()
        assert result.returncode == 1
        assert var in result.stdout
        assert deployment.docker_calls() == []


class TestLocking:

    @pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock(1)")
    def test_flock_held_by_another_process_blocks(self, deployment):
        deployment.push_commit()
        with open(deployment.path / ".auto-update.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = deployment.run()
        assert result.returncode == 1
        assert "still running" in result.stdout
        assert not _ran(deployment.docker_calls(), "compose build")

    @pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock(1)")
    def test_leftover_flock_file_does_not_block(self, deployment):
        (deployment.path / ".auto-update.lock").write_text("")
        new = deployment.push_commit()
        assert deployment.run().returncode == 0
        assert deployment.head() == new

    def test_dir_lock_with_live_pid_blocks(self, deployment, monkeypatch):
        monkeypatch.setenv("AUTO_UPDATE_LOCK", "mkdir")
        deployment.push_commit()
        lock = deployment.path / ".auto-update.lock.d"
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        result = deployment.run()
        assert result.returncode == 1
        assert "still running" in result.stdout
        assert lock.exists()

    def test_dir_lock_without_pid_is_treated_as_held(self, deployment, monkeypatch):
        """Another run between mkdir and writing its PID must not be overridden."""
        monkeypatch.setenv("AUTO_UPDATE_LOCK", "mkdir")
        deployment.push_commit()
        lock = deployment.path / ".auto-update.lock.d"
        lock.mkdir()
        result = deployment.run()
        assert result.returncode == 1
        assert "is starting" in result.stdout
        assert lock.exists()
        assert not _ran(deployment.docker_calls(), "compose build")

    def test_dir_lock_with_dead_pid_is_cleared(self, deployment, monkeypatch):
        monkeypatch.setenv("AUTO_UPDATE_LOCK", "mkdir")
        new = deployment.push_commit()
        lock = deployment.path / ".auto-update.lock.d"
        lock.mkdir()
        dead = subprocess.Popen(["true"])
        dead.wait()
        (lock / "pid").write_text(str(dead.pid))
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new
        assert not lock.exists()
        assert not (deployment.path / ".auto-update.lock.d.reclaim").exists()

    @staticmethod
    def _stale_lock(deployment):
        lock = deployment.path / ".auto-update.lock.d"
        lock.mkdir()
        dead = subprocess.Popen(["true"])
        dead.wait()
        (lock / "pid").write_text(str(dead.pid))
        return lock, dead.pid

    def test_stale_lock_being_reclaimed_by_another_run_blocks(self, deployment, monkeypatch):
        """Two runs that see the same dead PID must not both take the lock."""
        monkeypatch.setenv("AUTO_UPDATE_LOCK", "mkdir")
        deployment.push_commit()
        lock, dead_pid = self._stale_lock(deployment)
        reclaim = deployment.path / ".auto-update.lock.d.reclaim"
        reclaim.mkdir()
        (reclaim / "pid").write_text(str(os.getpid()))
        result = deployment.run()
        assert result.returncode == 1
        assert "clearing a stale lock" in result.stdout
        assert (lock / "pid").read_text() == str(dead_pid)
        assert not _ran(deployment.docker_calls(), "compose build")

    def test_reclaim_lock_left_by_a_killed_run_is_cleared(self, deployment, monkeypatch):
        """A reclaimer killed mid-reclaim must not block every later run."""
        monkeypatch.setenv("AUTO_UPDATE_LOCK", "mkdir")
        new = deployment.push_commit()
        lock, dead_pid = self._stale_lock(deployment)
        reclaim = deployment.path / ".auto-update.lock.d.reclaim"
        reclaim.mkdir()
        (reclaim / "pid").write_text(str(dead_pid))
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new
        assert not reclaim.exists()
        assert not lock.exists()


def test_default_database_url_matches_app():
    """The script resolves the database the way app.py does; keep them in step."""
    app_source = (ROOT / "app.py").read_text()
    script_source = SCRIPT.read_text()
    assert "os.environ.get('DATABASE_URL', 'sqlite:///wedding_organizer.db')" in app_source
    assert "DEFAULT_DATABASE_URL='sqlite:///wedding_organizer.db'" in script_source
    assert "WORKDIR /app\n" in (ROOT / "Dockerfile").read_text()


def _settle_code():
    text = SCRIPT.read_text()
    start = text.index("SETTLE_PY='") + len("SETTLE_PY='")
    return text[start:text.index("'\n", start)]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork to leave a hot journal")
def test_settle_code_rolls_back_a_real_hot_journal(tmp_path):
    """The script's SQLite step, run on a real crash, restores the committed data."""
    import sqlite3

    db = tmp_path / "w.db"
    conn = sqlite3.connect(db)
    conn.execute("create table t(x)")
    conn.executemany("insert into t values (?)", [("committed",)] * 2000)
    conn.commit()
    conn.close()
    pid = os.fork()
    if pid == 0:  # a writer that dies mid-transaction, leaving a hot journal
        crashed = sqlite3.connect(db, isolation_level=None)
        crashed.execute("pragma cache_size=1")
        crashed.execute("begin")
        crashed.execute("update t set x='uncommitted'")
        os._exit(0)
    os.waitpid(pid, 0)
    journal = Path(f"{db}-journal")
    assert journal.stat().st_size > 0
    raw_copy = tmp_path / "raw.db"
    shutil.copy(db, raw_copy)

    subprocess.run([sys.executable, "-c", _settle_code(), str(db)], check=True)

    assert not journal.exists()
    rows = sqlite3.connect(db).execute("select x, count(*) from t group by x").fetchall()
    assert rows == [("committed", 2000)]
    # Without the step, a copy of the file alone is not the committed data.
    raw = sqlite3.connect(raw_copy).execute("select x, count(*) from t group by x").fetchall()
    assert raw != [("committed", 2000)]


def test_settle_code_leaves_an_inactive_journal_harmless(tmp_path):
    import sqlite3

    db = tmp_path / "w.db"
    conn = sqlite3.connect(db)
    conn.execute("create table t(x)")
    conn.execute("insert into t values ('a')")
    conn.commit()
    conn.close()
    Path(f"{db}-journal").write_bytes(b"")
    subprocess.run([sys.executable, "-c", _settle_code(), str(db)], check=True)
    assert sqlite3.connect(db).execute("select x from t").fetchall() == [("a",)]


# --- ownership ------------------------------------------------------------------

IS_ROOT = getattr(os, "geteuid", lambda: -1)() == 0
NEEDS_ROOT = pytest.mark.skipif(not IS_ROOT, reason="needs root to change file owners")
REFUSED = "could have been changed to run commands as"


def _nobody():
    try:
        import pwd
        entry = pwd.getpwnam("nobody")
        return entry.pw_uid, entry.pw_gid
    except (ImportError, KeyError):
        return 65534, 65534


def _chown_code(deploy, uid, gid):
    """Give the clone to an account as INSTALL.md says: the data folders too, not what is in them."""
    data = (deploy / "instance", deploy / "backups", deploy / "logs")
    for dirpath, dirnames, filenames in os.walk(deploy):
        here = Path(dirpath)
        for name in dirnames:
            if here / name in data:
                os.chown(here / name, uid, gid)
        dirnames[:] = [d for d in dirnames if here / d not in data]
        os.chown(here, uid, gid)
        for name in filenames:
            os.chown(here / name, uid, gid, follow_symlinks=False)


@pytest.fixture
def shared_deployment(monkeypatch):
    """A deployment under a folder every account can enter, for running git as nobody."""
    import tempfile
    base = Path(tempfile.mkdtemp(prefix="auto-update-", dir="/tmp"))
    base.chmod(0o755)
    try:
        yield _make_deployment(base, monkeypatch)
    finally:
        shutil.rmtree(base, ignore_errors=True)


class TestOwnership:

    @NEEDS_ROOT
    @pytest.mark.skipif(shutil.which("setpriv") is None and shutil.which("runuser") is None,
                        reason="needs setpriv or runuser")
    def test_root_runs_git_as_the_clone_owner(self, shared_deployment):
        deployment = shared_deployment
        uid, gid = _nobody()
        new = deployment.push_commit(files={"app.txt": "v2\n", "added.txt": "new file\n"})
        _chown_code(deployment.path, uid, gid)
        # The stand-in "GitHub" is a local repository, and git refuses to read
        # a local repository another account owns. The real one is fetched over
        # HTTPS, where that check does not apply.
        _chown_code(deployment.path.parent / "upstream.git", uid, gid)

        result = deployment.run()

        log = deployment.log.read_text() if deployment.log.exists() else ""
        assert result.returncode == 0, result.stdout + result.stderr + log
        assert deployment.head() == new
        assert f"Running git as user ID {uid}" in result.stdout
        # Files the merge wrote, and git's own, belong to the owner, not root.
        assert (deployment.path / "added.txt").stat().st_uid == uid
        assert (deployment.path / ".git" / "FETCH_HEAD").stat().st_uid == uid
        assert (deployment.path / ".git" / "ORIG_HEAD").stat().st_uid == uid
        # Docker still ran (as root) and the database was migrated.
        assert _ran(deployment.docker_calls(), "compose build")
        assert deployment.db.read_bytes() == ORIGINAL_DB + b" migrated"

    @NEEDS_ROOT
    def test_a_file_owned_by_another_account_is_refused(self, deployment):
        before = deployment.head()
        deployment.push_commit()
        os.chown(deployment.path / "app.txt", 12345, 12345)

        result = deployment.run()

        assert result.returncode == 1
        assert REFUSED in result.stdout
        assert "./app.txt" in result.stdout
        assert deployment.head() == before
        assert deployment.docker_calls() == []  # refused before Docker was even asked

    @pytest.mark.parametrize("target, mode", [
        ("scripts/baseline_migrations.py", 0o664),
        ("scripts", 0o777),
        (".", 0o775),
        (".git/config", 0o646),
    ])
    def test_code_writable_by_group_or_others_is_refused(self, deployment, target, mode):
        before = deployment.head()
        deployment.push_commit()
        (deployment.path / target).chmod(mode)

        result = deployment.run()

        assert result.returncode == 1
        assert REFUSED in result.stdout
        assert deployment.head() == before
        assert deployment.docker_calls() == []  # refused before Docker was even asked
        # The refusal is printed, not written into the clone it does not trust.
        assert not deployment.log.exists() or REFUSED not in deployment.log.read_text()

    def test_what_is_in_the_data_folders_is_not_checked(self, deployment):
        new = deployment.push_commit()
        deployment.db.chmod(0o666)
        (deployment.path / "backups").mkdir()
        (deployment.path / "backups" / "open.db").write_text("x")
        (deployment.path / "backups" / "open.db").chmod(0o666)

        result = deployment.run()

        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    @pytest.mark.parametrize("folder", ["instance", "backups", "logs"])
    def test_a_data_folder_others_can_write_is_refused(self, deployment, folder):
        """Root writes into these, so whoever can write one could redirect that."""
        deployment.push_commit()
        (deployment.path / folder).mkdir(exist_ok=True)
        (deployment.path / folder).chmod(0o777)

        result = deployment.run()

        assert result.returncode == 1
        assert REFUSED in result.stdout
        assert f"./{folder}\n" in result.stdout + "\n"

    @NEEDS_ROOT
    def test_a_data_folder_owned_by_another_account_is_refused_until_the_documented_chown(
            self, deployment):
        """INSTALL.md's permission fix can leave instance/ owned by UID 1000."""
        new = deployment.push_commit()
        os.chown(deployment.path / "instance", 1000, 1000)
        os.chown(deployment.db, 1000, 1000)

        refused = deployment.run()
        assert refused.returncode == 1
        assert "./instance\n" in refused.stdout + "\n"

        subprocess.run(
            ["sh", "-c", "find . \\( -path './instance/*' -o -path './backups/*' -o -path './logs/*' \\) "
             "-prune -o -exec chown -h root:root {} + && chmod -R go-w ."],
            cwd=deployment.path, check=True)
        assert deployment.db.stat().st_uid == 1000  # what is inside keeps its owner
        result = deployment.run()
        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    @pytest.mark.parametrize("spelling", ["./logs/auto-update.log", "{clone}/logs/auto-update.log",
                                          "logs//auto-update.log"])
    def test_the_log_folder_is_recognised_however_it_is_spelled(
            self, deployment, monkeypatch, spelling):
        new = deployment.push_commit()
        (deployment.path / "logs").mkdir()
        (deployment.path / "logs" / "old.log").write_text("x")
        (deployment.path / "logs" / "old.log").chmod(0o666)
        monkeypatch.setenv("AUTO_UPDATE_LOG", spelling.format(clone=deployment.path))

        result = deployment.run()

        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    def test_a_link_to_a_safe_file_in_the_clone_is_accepted(self, deployment):
        new = deployment.push_commit()
        os.symlink("app.txt", deployment.path / "link-to-app")

        result = deployment.run()

        assert result.returncode == 0, result.stdout + result.stderr
        assert deployment.head() == new

    @pytest.mark.parametrize("kind", ["file", "folder", "dangling"])
    def test_a_link_to_something_others_can_write_is_refused(self, deployment, tmp_path, kind):
        """Compose reads .env as root, so a linked .env must pass the check too."""
        before = deployment.head()
        deployment.push_commit()
        outside = tmp_path / "outside"
        outside.mkdir()
        if kind == "file":
            target = outside / "env"
            target.write_text("COMPOSE_FILE=/elsewhere/compose.yml\n")
            target.chmod(0o666)
        elif kind == "folder":
            target = outside / "dir"
            target.mkdir()
            (target / "inner.yml").write_text("x")
            (target / "inner.yml").chmod(0o666)
        else:
            target = outside / "missing"
        os.symlink(target, deployment.path / ".env")

        result = deployment.run()

        assert result.returncode == 1
        assert REFUSED in result.stdout
        assert deployment.head() == before
        assert deployment.docker_calls() == []  # refused before Docker was even asked

    @pytest.mark.parametrize("folder, name", [
        ("backups", "wedding_organizer-{rev}.db"),
        ("logs", "auto-update.log"),
        ("instance", "elsewhere.db"),
        ("backups", "nested/deeper/link"),
    ])
    def test_a_link_inside_a_data_folder_is_refused(self, deployment, tmp_path, folder, name):
        """Root writes into the data folders, so a link there could redirect a write."""
        before = deployment.head()
        deployment.push_commit()
        outside = tmp_path / "outside"
        outside.mkdir()
        target = outside / "precious"
        target.write_text("keep me\n")
        link = deployment.path / folder / name.format(rev=before[:12])
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link)

        result = deployment.run()

        assert result.returncode == 1
        assert REFUSED in result.stdout
        assert f"./{folder}/{name.format(rev=before[:12])}" in result.stdout
        assert target.read_text() == "keep me\n"
        assert deployment.head() == before
        assert deployment.docker_calls() == []
        # Nothing was written into the clone: no lock, state or rotated log.
        assert not deployment.state_file.exists()
        assert not (deployment.path / "logs" / "auto-update.log.1").exists()

    def test_refusing_during_an_unfinished_update_needs_attention(self, deployment):
        deployment.state_file.write_text("OLD_REV=x\n")
        (deployment.path / "app.txt").chmod(0o666)

        result = deployment.run()

        assert result.returncode == 2
        assert "unfinished update was not rolled back" in result.stdout
        assert deployment.state_file.read_text() == "OLD_REV=x\n"

    def test_a_permissive_umask_does_not_make_its_own_files_unsafe(self, deployment):
        deployment.push_commit()

        def run_with_open_umask():
            return subprocess.run(["sh", str(deployment.script)], capture_output=True,
                                  text=True, timeout=60, preexec_fn=lambda: os.umask(0))

        first = run_with_open_umask()
        assert first.returncode == 0, first.stdout + first.stderr
        assert deployment.log.stat().st_mode & 0o022 == 0
        assert (deployment.path / "app.txt").stat().st_mode & 0o022 == 0
        deployment.push_commit("v3")
        second = run_with_open_umask()
        assert second.returncode == 0, second.stdout + second.stderr
        assert REFUSED not in second.stdout
