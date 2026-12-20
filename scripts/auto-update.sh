#!/bin/sh
# Wedding Organizer - automatic update for a git clone run with Docker Compose.
#
# Checks the GitHub repository for new commits on `main`. When there are any,
# it backs up the database, pulls the new code, rebuilds the image, applies
# database migrations and restarts the app. If any step fails, or the app does
# not become healthy, it puts the previous code and the backed-up database back
# and restarts the previous version.
#
# Usage (from cron, the Unraid User Scripts plugin, or by hand):
#   /path/to/wedding-organizer/scripts/auto-update.sh
#
# Schedule nightly at 3 am with cron:
#   0 3 * * * /path/to/wedding-organizer/scripts/auto-update.sh
#
# Requirements: the deployment is a git clone of the repository on the `main`
# branch, started with `docker compose up -d` (or `docker-compose up -d`) from
# the clone's directory, as described in INSTALL.md.
#
# Optional environment variables:
#   AUTO_UPDATE_DB_PATH          Database file, relative to the clone
#                                (default: instance/wedding_organizer.db)
#   AUTO_UPDATE_BACKUP_DIR       Where pre-update backups go (default: backups)
#   AUTO_UPDATE_LOG              Log file (default: logs/auto-update.log)
#   AUTO_UPDATE_HEALTH_TIMEOUT   Seconds to wait for the app to become healthy
#                                (default: 180)
#   AUTO_UPDATE_HEALTH_INTERVAL  Seconds between health checks (default: 5)
#   COMPOSE_PROJECT_NAME         Read by Docker Compose itself. Set it if the
#                                app was started under a project name other
#                                than the clone's directory name.
#
# Exit status:
#   0  already up to date, updated successfully, or skipped because the app
#      was not running
#   1  update refused or failed; the previous version is running again
#   2  update failed AND restoring the previous version failed: needs attention

set -u

BRANCH=main
REMOTE=origin
SERVICE=wedding-organizer
LOG_MAX_BYTES=1048576

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P) || exit 1
REPO_DIR=$(dirname -- "$SCRIPT_DIR")

DB_PATH=${AUTO_UPDATE_DB_PATH:-instance/wedding_organizer.db}
BACKUP_DIR=${AUTO_UPDATE_BACKUP_DIR:-backups}
LOG_FILE=${AUTO_UPDATE_LOG:-logs/auto-update.log}
HEALTH_TIMEOUT=${AUTO_UPDATE_HEALTH_TIMEOUT:-180}
HEALTH_INTERVAL=${AUTO_UPDATE_HEALTH_INTERVAL:-5}

LOCK_DIR=.auto-update.lock
LOCK_HELD=0
OLD_REV=''
BACKUP_FILE=''
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

log() {
    line="$(date '+%Y-%m-%d %H:%M:%S') [$1] $2"
    printf '%s\n' "$line"
    printf '%s\n' "$line" >>"$LOG_FILE" 2>/dev/null
}

# Run a command with its output appended to the log, not the terminal.
run_logged() {
    "$@" >>"$LOG_FILE" 2>&1
}

release_lock() {
    if [ "$LOCK_HELD" -eq 1 ]; then
        rm -f "$LOCK_DIR/pid"
        rmdir "$LOCK_DIR" 2>/dev/null
        LOCK_HELD=0
    fi
}

finish() {
    release_lock
    exit "$1"
}

is_whole_number() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
        *) return 0 ;;
    esac
}

# mkdir is atomic, so only one run can create the lock directory. A lock left
# behind by a run that was killed is detected by its PID no longer existing.
acquire_lock() {
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        LOCK_HELD=1
        echo "$$" >"$LOCK_DIR/pid"
        return 0
    fi
    other_pid=$(cat "$LOCK_DIR/pid" 2>/dev/null || true)
    if [ -n "$other_pid" ] && is_whole_number "$other_pid" && kill -0 "$other_pid" 2>/dev/null; then
        log ERROR "Another update (PID $other_pid) is still running. Not starting a second one."
        return 1
    fi
    log WARN "Removing a stale lock left by an earlier run that did not finish."
    rm -f "$LOCK_DIR/pid"
    rmdir "$LOCK_DIR" 2>/dev/null
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        LOCK_HELD=1
        echo "$$" >"$LOCK_DIR/pid"
        return 0
    fi
    log ERROR "Could not create the lock $REPO_DIR/$LOCK_DIR."
    return 1
}

COMPOSE_KIND=''
detect_compose() {
    if docker compose version >/dev/null 2>&1; then
        COMPOSE_KIND=plugin
    elif command -v docker-compose >/dev/null 2>&1; then
        COMPOSE_KIND=standalone
    else
        return 1
    fi
}

compose() {
    if [ "$COMPOSE_KIND" = plugin ]; then
        docker compose "$@"
    else
        docker-compose "$@"
    fi
}

container_id() {
    compose ps -q "$SERVICE" 2>/dev/null | head -n 1
}

app_is_running() {
    cid=$(container_id)
    [ -n "$cid" ] || return 1
    [ "$(docker inspect -f '{{.State.Running}}' "$cid" 2>/dev/null)" = true ]
}

# Wait for the Docker HEALTHCHECK defined in the Dockerfile to report healthy.
wait_until_healthy() {
    waited=0
    while [ "$waited" -le "$HEALTH_TIMEOUT" ]; do
        cid=$(container_id)
        if [ -n "$cid" ]; then
            status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid" 2>/dev/null)
            case "$status" in
                healthy) return 0 ;;
                unhealthy)
                    log ERROR "The app reports unhealthy."
                    return 1 ;;
                none)
                    log ERROR "The container has no health check, so the update cannot be verified."
                    return 1 ;;
            esac
        fi
        sleep "$HEALTH_INTERVAL"
        waited=$((waited + HEALTH_INTERVAL))
        [ "$HEALTH_INTERVAL" -eq 0 ] && waited=$((waited + 1))
    done
    log ERROR "The app did not become healthy within $HEALTH_TIMEOUT seconds."
    return 1
}

# Put back the code and database from before the update and restart the
# previous version. Called once the app has been stopped for the update.
roll_back() {
    log ERROR "$1 Rolling back to ${OLD_REV}."
    run_logged compose stop "$SERVICE"
    if [ -n "$BACKUP_FILE" ] && [ -f "$BACKUP_FILE" ]; then
        failed_copy="$BACKUP_DIR/wedding_organizer_failed_update_${TIMESTAMP}.db"
        if cp -p "$DB_PATH" "$failed_copy" 2>/dev/null; then
            log INFO "Kept the database as it was after the failed update: $failed_copy"
        fi
        if ! cp -p "$BACKUP_FILE" "$DB_PATH"; then
            log ERROR "ROLLBACK FAILED: could not restore the database from $BACKUP_FILE. The app is stopped. Restore it by hand."
            finish 2
        fi
        log INFO "Restored the database from $BACKUP_FILE"
    fi
    if ! run_logged git reset --hard --quiet "$OLD_REV"; then
        log ERROR "ROLLBACK FAILED: could not return the code to $OLD_REV. The app is stopped."
        finish 2
    fi
    if run_logged compose build "$SERVICE" && run_logged compose up -d "$SERVICE" && wait_until_healthy; then
        log INFO "Rolled back. The previous version ($OLD_REV) is running again."
        finish 1
    fi
    log ERROR "ROLLBACK FAILED: the previous version did not start. Check '$REPO_DIR/$LOG_FILE' and the container logs."
    finish 2
}

if ! cd "$REPO_DIR"; then
    printf '%s\n' "auto-update: cannot enter $REPO_DIR" >&2
    exit 1
fi

mkdir -p "$(dirname -- "$LOG_FILE")" 2>/dev/null
if [ -f "$LOG_FILE" ] && [ "$(wc -c <"$LOG_FILE")" -gt "$LOG_MAX_BYTES" ]; then
    mv -f "$LOG_FILE" "$LOG_FILE.1"
fi

for setting in "AUTO_UPDATE_HEALTH_TIMEOUT=$HEALTH_TIMEOUT" "AUTO_UPDATE_HEALTH_INTERVAL=$HEALTH_INTERVAL"; do
    if ! is_whole_number "${setting#*=}"; then
        log ERROR "${setting%%=*} must be a whole number of seconds, got '${setting#*=}'."
        exit 1
    fi
done

acquire_lock || exit 1
trap 'release_lock' EXIT
trap 'release_lock; exit 1' INT TERM

for tool in git docker; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        log ERROR "'$tool' is not installed or not on PATH."
        finish 1
    fi
done
if ! detect_compose; then
    log ERROR "Neither 'docker compose' nor 'docker-compose' is available."
    finish 1
fi

if ! git rev-parse --git-dir >/dev/null 2>&1; then
    log ERROR "$REPO_DIR is not a usable git checkout. If git reports 'dubious ownership', see the auto-update section of INSTALL.md."
    finish 1
fi

current_branch=$(git symbolic-ref --short -q HEAD || true)
if [ "$current_branch" != "$BRANCH" ]; then
    log ERROR "The checkout is on '${current_branch:-a detached HEAD}', not '$BRANCH'. Not updating."
    finish 1
fi

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    log ERROR "Tracked files have local changes. Not updating, so they are not overwritten:"
    git status --short --untracked-files=no >>"$LOG_FILE" 2>&1
    finish 1
fi

if ! run_logged git fetch --quiet "$REMOTE" "$BRANCH"; then
    log ERROR "Could not fetch '$BRANCH' from '$REMOTE'."
    finish 1
fi

OLD_REV=$(git rev-parse HEAD)
NEW_REV=$(git rev-parse FETCH_HEAD)

if [ "$OLD_REV" = "$NEW_REV" ]; then
    log INFO "Already up to date at $OLD_REV."
    finish 0
fi

if ! git merge-base --is-ancestor "$OLD_REV" "$NEW_REV"; then
    log ERROR "The checkout has commits that are not on $REMOTE/$BRANCH. Not updating."
    finish 1
fi

if ! app_is_running; then
    log WARN "No running '$SERVICE' container was found for this Compose project, so the update was skipped. If the app is running, set COMPOSE_PROJECT_NAME to its project name (INSTALL.md)."
    finish 0
fi

if [ ! -f "$DB_PATH" ]; then
    log ERROR "Database not found at $REPO_DIR/$DB_PATH, so it cannot be backed up. Not updating. Set AUTO_UPDATE_DB_PATH if it lives elsewhere."
    finish 1
fi

log INFO "Updating $OLD_REV -> $NEW_REV:"
git log --oneline "$OLD_REV..$NEW_REV" >>"$LOG_FILE" 2>&1

if ! run_logged git merge --ff-only --quiet "$NEW_REV"; then
    log ERROR "Could not fast-forward to $NEW_REV."
    run_logged git reset --hard --quiet "$OLD_REV"
    finish 1
fi

# Build while the current version keeps serving. A failed build leaves the
# running container and its image untouched.
log INFO "Building the new image."
if ! run_logged compose build "$SERVICE"; then
    log ERROR "Building the new version failed. The current version is still running."
    run_logged git reset --hard --quiet "$OLD_REV"
    finish 1
fi

log INFO "Stopping the app."
if ! run_logged compose stop "$SERVICE"; then
    roll_back "Could not stop the app."
fi

# The app is stopped, so a plain copy of the SQLite file is consistent.
mkdir -p "$BACKUP_DIR"
candidate="$BACKUP_DIR/wedding_organizer_pre_update_${TIMESTAMP}.db"
if ! cp -p "$DB_PATH" "$candidate" || ! cmp -s "$DB_PATH" "$candidate"; then
    rm -f "$candidate"
    roll_back "Backing up the database failed."
fi
BACKUP_FILE=$candidate
log INFO "Backed up the database to $BACKUP_FILE"

# Migrate before the new version starts. SKIP_DB_CREATE_ALL stops the app's
# startup create_all() from creating new tables ahead of the migrations that
# create them, which would make those migrations fail.
log INFO "Applying database migrations."
if ! run_logged compose run --rm -T -e SKIP_DB_CREATE_ALL=1 "$SERVICE" flask db upgrade; then
    roll_back "Database migration failed."
fi

log INFO "Starting the new version."
if ! run_logged compose up -d "$SERVICE"; then
    roll_back "Could not start the new version."
fi

if ! wait_until_healthy; then
    roll_back "The new version did not pass its health check."
fi

log INFO "Update complete. Now running $NEW_REV."
finish 0
