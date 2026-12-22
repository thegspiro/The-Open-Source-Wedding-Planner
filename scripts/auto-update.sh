#!/bin/sh
# Wedding Organizer - automatic update for a git clone run with Docker Compose.
#
# Checks the GitHub repository for new commits on `main`. When there are any,
# it builds the new version, stops the app, backs up the database, records
# migration history if the database has none, applies database migrations and
# starts the new version. If any step fails, the new version does not become
# healthy, or the run is interrupted, it puts back the previous code and the
# backed-up database and restarts the previous version.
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
#   AUTO_UPDATE_BACKUP_DIR       Where pre-update backups go (default: backups)
#   AUTO_UPDATE_LOG              Log file (default: logs/auto-update.log)
#   AUTO_UPDATE_HEALTH_TIMEOUT   Seconds to wait for the app to become healthy
#                                (default: 180)
#   AUTO_UPDATE_HEALTH_INTERVAL  Seconds between health checks (default: 5)
#   AUTO_UPDATE_LOCK             `mkdir` to use the portable lock even where
#                                flock(1) is available (default: auto)
#   COMPOSE_PROJECT_NAME         Read by Docker Compose itself. Set it if the
#                                app was started under a project name other
#                                than the clone's directory name.
#
# Ownership: run as root, Docker Compose runs as root, but when the clone
# belongs to another account (on Unraid, usually nobody:users) every git
# command runs as that account, through setpriv(1) or runuser(1). Either way
# the script refuses to run if the clone's code (everything but what is in the
# database, backup and log folders), or what its links point to, belongs to
# anyone but root and the clone's owner, or can be written by its group or
# other users, or if a data folder holds a symbolic link. It cannot check itself: before
# running it as root, check that this file and its folders pass the same test
# (INSTALL.md shows how).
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

# How the app finds its database: DATABASE_URL, defaulting to the value in
# app.py. Flask-SQLAlchemy puts a relative SQLite path under the app's instance
# folder, which is /app/instance in the image (Dockerfile WORKDIR /app).
DEFAULT_DATABASE_URL='sqlite:///wedding_organizer.db'
CONTAINER_INSTANCE_DIR=/app/instance

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P) || exit 1
REPO_DIR=$(dirname -- "$SCRIPT_DIR")
# Every one-off container this script starts carries this label, unique to
# this checkout, so a later run can find one that outlived a killed run.
ONEOFF_LABEL="org.wedding-organizer.auto-update=$(printf '%s' "$REPO_DIR" | cksum | cut -d ' ' -f 1)"

BACKUP_DIR=${AUTO_UPDATE_BACKUP_DIR:-backups}
LOG_FILE=${AUTO_UPDATE_LOG:-logs/auto-update.log}
HEALTH_TIMEOUT=${AUTO_UPDATE_HEALTH_TIMEOUT:-180}
HEALTH_INTERVAL=${AUTO_UPDATE_HEALTH_INTERVAL:-5}
LOCK_MODE=${AUTO_UPDATE_LOCK:-auto}

LOCK_FILE=.auto-update.lock
LOCK_DIR=.auto-update.lock.d
STATE_FILE=.auto-update.state
FAILED_FILE=.auto-update.failed

LOCK_DIR_HELD=0
RECLAIM_HELD=0
RETRY=''
UPDATING=0
ROLLING_BACK=0
NEW_IMAGE_BUILT=0
# 1 from just before the new image is built: from then on the image may
# have been replaced, even before this script sees the build finish.
BUILD_STARTED=0
# before_stop until the app is about to be stopped, then stopping. A run
# interrupted before the stop is recovered without stopping the app.
PHASE=before_stop
OLD_REV=''
NEW_REV=''
DB_FILE=''
BACKUP_FILE=''
TIMESTAMP=$(date +%Y%m%d_%H%M%S)

# Messages go to file descriptor 8, a copy of the original stdout made at
# startup. A signal trap runs inside whatever command was executing, including
# run_logged's redirection into the log, so plain stdout would send a
# rollback's messages only to the log file.
# Until check_code_ownership passes, messages are not written to the log
# file: its folder is part of what is being checked.
LOG_TO_FILE=0
log() {
    line="$(date '+%Y-%m-%d %H:%M:%S') [$1] $2"
    printf '%s\n' "$line" >&8
    if [ "$LOG_TO_FILE" = 1 ]; then
        printf '%s\n' "$line" >>"$LOG_FILE" 2>/dev/null
    fi
}

# Run a command with its output appended to the log, not the terminal.
run_logged() {
    "$@" >>"$LOG_FILE" 2>&1
}

# --- ownership ------------------------------------------------------------------
# Set by set_up_git_user when root updates a clone that another account owns.
CLONE_UID=''
CLONE_GID=''
CLONE_USER=''
GIT_DROP=''

# Every git command in this script goes through here. Running git as the
# clone's owner keeps root out of what git fetches and runs (hooks, config),
# and keeps the files a merge writes owned by that account. HOME points
# nowhere, so the owner's git does not try to read root's configuration.
git() {
    case "$GIT_DROP" in
        setpriv)
            setpriv --reuid="$CLONE_UID" --regid="$CLONE_GID" --clear-groups -- \
                env HOME=/nonexistent XDG_CONFIG_HOME=/nonexistent git "$@" ;;
        runuser)
            runuser -u "$CLONE_USER" -- \
                env HOME=/nonexistent XDG_CONFIG_HOME=/nonexistent git "$@" ;;
        *) command git "$@" ;;
    esac
}

# Who owns the clone, and how root can run git as that account.
set_up_git_user() {
    # shellcheck disable=SC2012 # ls -n is the portable way to read a numeric owner
    CLONE_UID=$(ls -ldn . 2>/dev/null | awk '{ print $3 }')
    # shellcheck disable=SC2012
    CLONE_GID=$(ls -ldn . 2>/dev/null | awk '{ print $4 }')
    if ! is_whole_number "$CLONE_UID" || ! is_whole_number "$CLONE_GID"; then
        log ERROR "Could not read who owns $REPO_DIR."
        return 1
    fi
    if [ "$(id -u)" -ne 0 ] || [ "$CLONE_UID" -eq 0 ]; then
        return 0
    fi
    if command -v setpriv >/dev/null 2>&1; then
        GIT_DROP=setpriv
    elif command -v runuser >/dev/null 2>&1; then
        CLONE_USER=$(awk -F: -v uid="$CLONE_UID" '$3 == uid { print $1; exit }' /etc/passwd)
        if [ -z "$CLONE_USER" ]; then
            log ERROR "$REPO_DIR belongs to user ID $CLONE_UID, which has no account in /etc/passwd, and setpriv is not installed. Not updating."
            return 1
        fi
        GIT_DROP=runuser
    else
        log ERROR "$REPO_DIR belongs to user ID $CLONE_UID, not root, but neither setpriv nor runuser is installed to run git as that account. Not updating."
        return 1
    fi
}

# The data folders inside the clone, relative to it, one per line: instance,
# and the backup and log folders when they are inside the clone, however their
# settings spell them. A setting that can't be spelled plainly relative to the
# clone (outside it, or with "..", a newline or a glob character) is left out,
# so that folder's contents are checked as code.
data_dirs() {
    printf '%s\n' instance
    for data_dir in "$BACKUP_DIR" "$(dirname -- "$LOG_FILE")"; do
        case "$data_dir" in
            "$REPO_DIR"/*) data_dir=${data_dir#"$REPO_DIR"/} ;;
            /*) continue ;;
        esac
        while :; do
            case "$data_dir" in
                ./*) data_dir=${data_dir#./} ;;
                */) data_dir=${data_dir%/} ;;
                *) break ;;
            esac
        done
        case "$data_dir" in
            ''|.|..|../*|*/..|*/../*|*'*'*|*'?'*|*'['*|*\\*) continue ;;
            *'
'*) continue ;;
        esac
        printf '%s\n' "$data_dir"
    done
}

# Refuse to run code that an account other than root and the clone's owner
# could have changed: a file or folder that belongs to anyone else, or that
# its group or other users can write. Root writes into the data folders, so
# each data folder itself is checked, and a symbolic link inside one is
# refused (it could redirect those writes), but nothing else in them is. A
# link's own mode is always rwx, so a link elsewhere is checked by what it
# points to (all of it, for a folder); a link that points nowhere is refused.
# This runs before the script writes anything in the clone.
check_code_ownership() {
    dirs=$(data_dirs)
    set -f
    old_ifs=$IFS
    IFS='
'
    set -- .
    for data_dir in $dirs; do
        # -name '*' is always true: everything else in a data folder passes.
        set -- "$@" -path "./$data_dir/*" '(' -type l -print -o -name '*' ')' -o
    done
    IFS=$old_ifs
    set +f
    set -- "$@" '!' -type l '(' '(' '!' -user 0 '!' -user "$CLONE_UID" ')' \
        -o -perm -0020 -o -perm -0002 ')' -print \
        -o -type l -exec find -L '{}' '(' '(' '!' -user 0 '!' -user "$CLONE_UID" ')' \
        -o -perm -0020 -o -perm -0002 ')' -print ';'
    # Errors from either find are output too, so they also stop the update.
    if ! unsafe=$(find "$@" 2>&1); then
        log ERROR "Could not check who can change the files in $REPO_DIR. Not updating:"
        printf '%s\n' "$unsafe" | head -n 5 >&8
        return 1
    fi
    if [ -n "$unsafe" ]; then
        log ERROR "Some files in $REPO_DIR, or files its links point to, belong to an account other than root and the clone's owner, can be written by their group or other users, or are links inside a data folder, so they could have been changed to run commands as $(id -un 2>/dev/null || id -u) or to redirect what it writes. Not updating. Fix the ownership as INSTALL.md describes. The first of them:"
        printf '%s\n' "$unsafe" | head -n 5 >&8
        return 1
    fi
}

is_whole_number() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
        *) return 0 ;;
    esac
}

# --- locking ------------------------------------------------------------------
# flock(1), where available, holds the lock for exactly as long as this process
# lives, even if it is killed. Elsewhere a directory is the lock; its PID file
# is written to a temporary name and renamed into place, so a run that finds
# the directory without a PID file knows another run is still starting.

release_lock() {
    if [ "$RECLAIM_HELD" -eq 1 ]; then
        rm -f "$LOCK_DIR.reclaim/pid"
        rmdir "$LOCK_DIR.reclaim" 2>/dev/null
        RECLAIM_HELD=0
    fi
    if [ "$LOCK_DIR_HELD" -eq 1 ]; then
        rm -f "$LOCK_DIR/pid"
        rmdir "$LOCK_DIR" 2>/dev/null
        LOCK_DIR_HELD=0
    fi
}

take_lock_dir() {
    mkdir "$LOCK_DIR" 2>/dev/null || return 1
    LOCK_DIR_HELD=1
    echo "$$" >"$LOCK_DIR/pid.tmp" && mv -f "$LOCK_DIR/pid.tmp" "$LOCK_DIR/pid"
}

acquire_lock() {
    if [ "$LOCK_MODE" != mkdir ] && command -v flock >/dev/null 2>&1; then
        if ! exec 9>>"$LOCK_FILE"; then
            log ERROR "Could not open the lock file $REPO_DIR/$LOCK_FILE."
            return 1
        fi
        if ! flock -n 9; then
            log ERROR "Another update is still running. Not starting a second one."
            return 1
        fi
        return 0
    fi

    take_lock_dir && return 0
    other_pid=$(cat "$LOCK_DIR/pid" 2>/dev/null || true)
    if [ -z "$other_pid" ]; then
        log ERROR "Another update is starting (lock without a PID yet). If no update is running, remove $REPO_DIR/$LOCK_DIR."
        return 1
    fi
    if ! is_whole_number "$other_pid" || kill -0 "$other_pid" 2>/dev/null; then
        log ERROR "Another update (PID $other_pid) is still running. Not starting a second one."
        return 1
    fi
    # Only one run may clear a stale lock. Without this, two runs that both
    # saw the dead PID could each remove the lock the other just took.
    take_reclaim_lock || return 1
    # Re-check under the reclaim lock: the owner may have changed meanwhile.
    if [ "$(cat "$LOCK_DIR/pid" 2>/dev/null || true)" != "$other_pid" ]; then
        release_lock
        log ERROR "Another update took the lock. Not starting a second one."
        return 1
    fi
    log WARN "Removing a stale lock left by PID $other_pid, which is no longer running."
    rm -f "$LOCK_DIR/pid"
    rmdir "$LOCK_DIR" 2>/dev/null
    if take_lock_dir; then
        rm -f "$LOCK_DIR.reclaim/pid"
        rmdir "$LOCK_DIR.reclaim" 2>/dev/null
        RECLAIM_HELD=0
        return 0
    fi
    release_lock
    log ERROR "Could not take the lock $REPO_DIR/$LOCK_DIR."
    return 1
}

# The reclaim lock records its owner the same way, so one left by a run that
# was killed while reclaiming is itself recognised as stale and cleared.
take_reclaim_lock() {
    if ! mkdir "$LOCK_DIR.reclaim" 2>/dev/null; then
        reclaimer=$(cat "$LOCK_DIR.reclaim/pid" 2>/dev/null || true)
        if [ -z "$reclaimer" ] || ! is_whole_number "$reclaimer" || kill -0 "$reclaimer" 2>/dev/null; then
            log ERROR "Another update is clearing a stale lock. If no update is running, remove $REPO_DIR/$LOCK_DIR.reclaim and $REPO_DIR/$LOCK_DIR."
            return 1
        fi
        log WARN "Removing a stale reclaim lock left by PID $reclaimer, which is no longer running."
        rm -f "$LOCK_DIR.reclaim/pid"
        rmdir "$LOCK_DIR.reclaim" 2>/dev/null
        if ! mkdir "$LOCK_DIR.reclaim" 2>/dev/null; then
            log ERROR "Another update is clearing a stale lock. Not starting a second one."
            return 1
        fi
    fi
    RECLAIM_HELD=1
    echo "$$" >"$LOCK_DIR.reclaim/pid.tmp" && mv -f "$LOCK_DIR.reclaim/pid.tmp" "$LOCK_DIR.reclaim/pid"
}

finish() {
    release_lock
    exit "$1"
}

# --- docker -------------------------------------------------------------------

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

# Remove this checkout's one-off containers. "compose stop" leaves one-off
# containers alone, and a migration whose run was killed keeps running in
# one: it must be gone before the database is restored under it.
stop_one_offs() {
    if ! ids=$(docker ps -aq --filter "label=$ONEOFF_LABEL"); then
        log ERROR "Could not list this script's one-off containers."
        return 1
    fi
    [ -n "$ids" ] || return 0
    log WARN "Removing one-off containers left by an earlier run: $(printf '%s' "$ids" | tr '\n' ' ')"
    # shellcheck disable=SC2086  # one container ID per word
    run_logged docker rm -f $ids
    if ! ids=$(docker ps -aq --filter "label=$ONEOFF_LABEL") || [ -n "$ids" ]; then
        log ERROR "One-off containers of an earlier run could not be removed."
        return 1
    fi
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

# shellcheck disable=SC2016  # expanded by the container's shell, not this one
PRINT_DATABASE_URL='printf "%s" "${DATABASE_URL:-}"'

# Map a DATABASE_URL, as seen by container $2, to the SQLite file on this
# host: resolve it as Flask-SQLAlchemy does, then map the container path
# through that container's mounts. Sets RESOLVED_DB.
host_db_file() {
    url=${1:-$DEFAULT_DATABASE_URL}
    case "$url" in
        sqlite:////?*) container_path="/${url#sqlite:////}" ;;
        sqlite:///?*) container_path="$CONTAINER_INSTANCE_DIR/${url#sqlite:///}" ;;
        *)
            # Only the scheme: a server URL can carry a password.
            log ERROR "The app's database is not a SQLite file (DATABASE_URL scheme '${url%%:*}'), which this script cannot back up. Not updating."
            return 1 ;;
    esac
    container_path=${container_path%%\?*}

    if ! mounts=$(docker inspect -f '{{range .Mounts}}{{.Destination}}{{"\t"}}{{.Source}}{{"\n"}}{{end}}' "$2" 2>>"$LOG_FILE"); then
        log ERROR "Could not read the container's mounts."
        return 1
    fi
    best_dest=''
    best_src=''
    tab=$(printf '\t')
    while IFS="$tab" read -r dest src; do
        [ -n "$dest" ] || continue
        case "$container_path" in
            "$dest"/*)
                if [ "${#dest}" -gt "${#best_dest}" ]; then
                    best_dest=$dest
                    best_src=$src
                fi ;;
        esac
    done <<MOUNTS
$mounts
MOUNTS
    if [ -z "$best_dest" ]; then
        log ERROR "The database $container_path is not on a mounted volume, so it cannot be backed up from the host. Not updating."
        return 1
    fi
    RESOLVED_CONTAINER_PATH=$container_path
    RESOLVED_DB="$best_src${container_path#"$best_dest"}"
    if [ ! -f "$RESOLVED_DB" ]; then
        log ERROR "The app's database should be at $RESOLVED_DB on this host, but no file is there. Not updating."
        return 1
    fi
    return 0
}

# The SQLite file the running app uses. Reading its environment, rather than
# importing the app, avoids starting the app's reminder thread.
resolve_db_file() {
    if ! url=$(compose exec -T "$SERVICE" sh -c "$PRINT_DATABASE_URL" 2>>"$LOG_FILE"); then
        log ERROR "Could not read the app's database setting from the running container."
        return 1
    fi
    host_db_file "$url" "$(container_id)" || return 1
    DB_FILE=$RESOLVED_DB
}

# The SQLite file the migration commands and the new version will open. They
# are created from the updated checkout, with the current .env, so a changed
# setting or volume would point them at a file other than the one backed up.
# A stopped one-off container of the new configuration answers that without
# starting the app.
new_config_db_file() {
    probe="${SERVICE}-auto-update-probe-$$"
    if ! url=$(compose run --label "$ONEOFF_LABEL" --no-deps -T --name "$probe" --entrypoint sh "$SERVICE" -c "$PRINT_DATABASE_URL" 2>>"$LOG_FILE"); then
        docker rm -f "$probe" >/dev/null 2>&1
        log ERROR "Could not read the database setting of the new version."
        return 1
    fi
    host_db_file "$url" "$probe"
    rc=$?
    NEW_CONTAINER_DB=$RESOLVED_CONTAINER_PATH
    docker rm -f "$probe" >/dev/null 2>&1
    return "$rc"
}

# --- state for recovering an interrupted run -----------------------------------

write_state() {
    {
        printf 'OLD_REV=%s\n' "$OLD_REV"
        printf 'NEW_REV=%s\n' "$NEW_REV"
        printf 'DB_FILE=%s\n' "$DB_FILE"
        printf 'BACKUP_FILE=%s\n' "$BACKUP_FILE"
        printf 'RETRY=%s\n' "$RETRY"
        printf 'PHASE=%s\n' "$PHASE"
        printf 'BUILD_STARTED=%s\n' "$BUILD_STARTED"
    } >"$STATE_FILE.tmp" && mv -f "$STATE_FILE.tmp" "$STATE_FILE" && sync
}

state_value() {
    sed -n "s/^$1=//p" "$STATE_FILE" | head -n 1
}

is_commit_id() {
    case "$1" in
        *[!0-9a-f]*|'') return 1 ;;
    esac
    [ "${#1}" -eq 40 ] && git cat-file -e "$1^{commit}" 2>/dev/null
}

load_state() {
    OLD_REV=$(state_value OLD_REV)
    NEW_REV=$(state_value NEW_REV)
    DB_FILE=$(state_value DB_FILE)
    BACKUP_FILE=$(state_value BACKUP_FILE)
    RETRY=$(state_value RETRY)
    case "$RETRY" in ''|retry) ;; *) return 1 ;; esac
    # A record without a phase may come from after the stop: roll back fully.
    PHASE=$(state_value PHASE)
    case "$PHASE" in
        before_stop|stopping) ;;
        '') PHASE=stopping ;;
        *) return 1 ;;
    esac
    BUILD_STARTED=$(state_value BUILD_STARTED)
    case "$BUILD_STARTED" in
        0|1) ;;
        '') BUILD_STARTED=1 ;;
        *) return 1 ;;
    esac
    is_commit_id "$OLD_REV" || return 1
    if [ -n "$BACKUP_FILE" ]; then
        case "$BACKUP_FILE" in
            "$BACKUP_DIR"/wedding_organizer_pre_update_*.db) ;;
            *) return 1 ;;
        esac
        [ -f "$BACKUP_FILE" ] && [ -f "$DB_FILE" ] || return 1
    fi
    return 0
}

# --- SQLite side files ----------------------------------------------------------
# SQLite keeps uncommitted state in "<db>-journal" (or "-wal"/"-shm") beside
# the database. A hot journal left by a killed process is rolled back the next
# time SQLite takes a lock on the file; until then the file alone is not the
# whole database. Taking (and releasing) a write lock with SQLite itself
# settles it: a hot journal is rolled back and removed, a WAL is checkpointed,
# and an inactive journal, which SQLite ignores, is left harmlessly in place.
SETTLE_PY='import sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("BEGIN IMMEDIATE")
c.execute("ROLLBACK")
c.close()'

# --- rollback -----------------------------------------------------------------

# Put back the code and database from before the update and restart the
# previous version. Ends the script.
# make_private FILE: leave FILE readable by its owner only. The container
# runs as root, so a side file it wrote may belong to root when this script
# does not; chmod then fails. Such a file is fine as it is if neither its
# group nor others can read it. Otherwise it is replaced by a private copy
# owned by this user (renaming over it needs only the directory's write
# permission, which moving it here already needed).
make_private() {
    chmod 600 "$1" 2>/dev/null && return 0
    if [ -z "$(find "$1" -prune \( -perm -040 -o -perm -004 \) -print)" ]; then
        return 0
    fi
    private_tmp="$1.private.$$"
    if (umask 077 && cp "$1" "$private_tmp") && cmp -s "$1" "$private_tmp" && mv -f "$private_tmp" "$1"; then
        return 0
    fi
    rm -f "$private_tmp"
    return 1
}

roll_back() {
    trap '' INT TERM
    ROLLING_BACK=1
    log ERROR "$1 Rolling back to ${OLD_REV}."
    # With "retry" as $2 the refusal was about this server's state, not the
    # new code, so the commit is not marked failed.
    # Record the disposition, so a later run that finishes this rollback
    # keeps it.
    if [ "${2:-}" = retry ] && [ "$RETRY" != retry ]; then
        RETRY=retry
        write_state || log WARN "Could not record in $REPO_DIR/$STATE_FILE that this update may be retried."
    fi
    if [ "${2:-}" != retry ] && [ -n "$NEW_REV" ]; then
        printf '%s\n' "$NEW_REV" >"$FAILED_FILE"
    fi

    # The database file must not be replaced under a process that has it open.
    if ! run_logged compose stop "$SERVICE" || ! stop_one_offs || app_is_running; then
        log ERROR "ROLLBACK FAILED: could not confirm the app is stopped (and no one-off container of this script running), so the database and code were left as they are. Stop it, then run this script again to finish the rollback."
        finish 2
    fi
    if [ -n "$BACKUP_FILE" ]; then
        failed_copy="$BACKUP_DIR/wedding_organizer_failed_update_${TIMESTAMP}.db"
        # Changes saved by the new version exist only in this copy once the
        # backup is restored, so the restore waits until the copy is whole.
        if ! (umask 077 && cp "$DB_FILE" "$failed_copy") || ! sync || ! cmp -s "$DB_FILE" "$failed_copy"; then
            rm -f "$failed_copy"
            log ERROR "ROLLBACK FAILED: could not keep a copy of the database as the failed update left it (in $BACKUP_DIR), so the backup was not restored over it. The app is stopped. Free up space there, then run this script again."
            finish 2
        fi
        log INFO "Kept the database as it was after the failed update: $failed_copy"
        # Move the failed database's side files away with its copy, so they
        # cannot be replayed into the restored database when it is opened.
        for suffix in -journal -wal -shm; do
            [ -e "$DB_FILE$suffix" ] || continue
            if ! mv -f "$DB_FILE$suffix" "$failed_copy$suffix" || ! make_private "$failed_copy$suffix"; then
                log ERROR "ROLLBACK FAILED: could not move $DB_FILE$suffix aside, so the database was not restored. The app is stopped."
                finish 2
            fi
            log INFO "Moved $DB_FILE$suffix aside to $failed_copy$suffix"
        done
        # Plain cp writes into the existing file, keeping its owner and mode.
        # sync makes the restored file durable before the record of the
        # restore is cleared, so a power loss cannot leave the record saying
        # "restored" over a half-written database.
        if ! cp "$BACKUP_FILE" "$DB_FILE" || ! sync || ! cmp -s "$BACKUP_FILE" "$DB_FILE"; then
            log ERROR "ROLLBACK FAILED: could not restore the database from $BACKUP_FILE. The app is stopped. Run this script again, or restore it by hand."
            finish 2
        fi
        log INFO "Restored the database from $BACKUP_FILE"
        # Record that the restore is done, so a later run that retries the
        # restart does not restore again over changes saved in between.
        BACKUP_FILE=''
        if ! write_state; then
            log ERROR "ROLLBACK FAILED: the database was restored, but $REPO_DIR/$STATE_FILE could not be updated to say so. The app is stopped. Delete that file, then start the app with the previous code ($OLD_REV)."
            finish 2
        fi
    fi
    if ! run_logged git reset --hard --quiet "$OLD_REV"; then
        log ERROR "ROLLBACK FAILED: could not return the code to $OLD_REV. The app is stopped."
        finish 2
    fi
    if run_logged compose build "$SERVICE" && run_logged compose up -d "$SERVICE" && wait_until_healthy; then
        rm -f "$STATE_FILE"
        if [ "${2:-}" = retry ]; then
            log INFO "Rolled back. The previous version ($OLD_REV) is running again. The next run will try this update again."
        else
            log INFO "Rolled back. The previous version ($OLD_REV) is running again. Updates to ${NEW_REV:-this commit} will not be retried; delete $REPO_DIR/$FAILED_FILE to retry."
        fi
        finish 1
    fi
    log ERROR "ROLLBACK FAILED: the previous version did not start. Check '$REPO_DIR/$LOG_FILE' and the container logs. The next run will try the rollback again."
    finish 2
}

# Undo an update that never stopped the app: the old container is still
# serving, so only the code and the image need putting back.
# With "retry" as $2 the commit is not marked failed: the refusal was about
# this server's settings, so the next run tries again once they are fixed.
abandon_before_stop() {
    # A signal from here on must not start a second rollback; the record
    # stays until this finishes, so an interrupted run is recovered later.
    ROLLING_BACK=1
    log ERROR "$1"
    # After a failed build the image is still the previous one, so only a
    # new image that was built must be replaced.
    put_back=1
    if run_logged git reset --hard --quiet "$OLD_REV"; then
        if run_logged compose build "$SERVICE" || [ "$NEW_IMAGE_BUILT" -eq 0 ]; then
            put_back=0
        fi
    fi
    if [ "$put_back" -ne 0 ]; then
        # Keep the record: the next run finishes putting the previous
        # version back instead of seeing the new code as already deployed.
        if [ "${2:-}" = retry ]; then
            RETRY=retry
            write_state || log WARN "Could not record in $REPO_DIR/$STATE_FILE that this update may be retried."
        fi
        log ERROR "Could not put the previous code ($OLD_REV) and image back. The current version is still running; the next run will finish putting it back."
        finish 2
    fi
    rm -f "$STATE_FILE"
    if [ "${2:-}" = retry ]; then
        log INFO "The current version is still running. The next run will try this update again."
    else
        [ -n "$NEW_REV" ] && printf '%s\n' "$NEW_REV" >"$FAILED_FILE"
        log INFO "The current version is still running. Updates to $NEW_REV will not be retried; delete $REPO_DIR/$FAILED_FILE to retry."
    fi
    finish 1
}

# shellcheck disable=SC2329  # called from the INT/TERM trap
on_signal() {
    if [ "$UPDATING" -eq 1 ] && [ "$ROLLING_BACK" -eq 0 ]; then
        if [ "$PHASE" = before_stop ]; then
            # The signal may have arrived after a build finished but before
            # this script recorded it, so once a build has started the old
            # image must be rebuilt.
            NEW_IMAGE_BUILT=$BUILD_STARTED
            abandon_before_stop "The update was interrupted."
        fi
        roll_back "The update was interrupted."
    fi
    finish 1
}

# --- main ---------------------------------------------------------------------

exec 8>&1

# Files this script and git create are never writable by group or others,
# whatever umask the scheduler starts it with, so they pass
# check_code_ownership on the next run.
umask "$(printf '%03o' "$(( $(umask) | 022 ))")"

if ! cd "$REPO_DIR"; then
    printf '%s\n' "auto-update: cannot enter $REPO_DIR" >&2
    exit 1
fi

# Before the script writes anything in the clone (log, lock, state) and before
# git or Docker runs anything from it. A refusal is only printed, not logged
# to the file. A run interrupted mid-update leaves a state file: refusing then
# leaves the app in that state.
if ! set_up_git_user || ! check_code_ownership; then
    if [ -f "$STATE_FILE" ]; then
        log ERROR "An unfinished update was not rolled back. Fix the above and run this script again."
        exit 2
    fi
    exit 1
fi
LOG_TO_FILE=1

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
case "$LOCK_MODE" in
    auto|mkdir) ;;
    *)
        log ERROR "AUTO_UPDATE_LOCK must be 'auto' or 'mkdir', got '$LOCK_MODE'."
        exit 1 ;;
esac

# Traps first, so a run stopped while taking the lock still releases what it
# holds of it.
trap 'release_lock' EXIT
trap 'on_signal' INT TERM
acquire_lock || exit 1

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

if [ -n "$GIT_DROP" ]; then
    log INFO "Running git as user ID $CLONE_UID, the owner of $REPO_DIR."
fi

if ! git rev-parse --git-dir >/dev/null 2>&1; then
    log ERROR "$REPO_DIR is not a usable git checkout. If git reports 'dubious ownership', see the auto-update section of INSTALL.md."
    finish 1
fi

# A previous run that was killed (power loss, kill -9) leaves its state file
# behind. Finish its rollback before anything else.
if [ -f "$STATE_FILE" ]; then
    if ! load_state; then
        log ERROR "Found $REPO_DIR/$STATE_FILE from an unfinished update, but it is not valid. Check the app and database by hand, then delete the file."
        finish 2
    fi
    # The rollback resets the checkout. Do that only to the checkout the
    # interrupted update left: on the branch, without local edits, at either
    # of its commits.
    recovery_branch=$(git symbolic-ref --short -q HEAD || true)
    recovery_head=$(git rev-parse HEAD 2>/dev/null || true)
    if [ "$recovery_branch" != "$BRANCH" ] \
        || [ -n "$(git status --porcelain --untracked-files=no)" ] \
        || { [ "$recovery_head" != "$OLD_REV" ] && [ "$recovery_head" != "$NEW_REV" ]; }; then
        log ERROR "Found $REPO_DIR/$STATE_FILE from an unfinished update, but the checkout has changed since (branch, local edits or commit), so it was not rolled back automatically. Put the checkout back on '$BRANCH' at $OLD_REV without local edits and run this script again, or finish by hand and delete the file."
        finish 2
    fi
    UPDATING=1
    if [ "$PHASE" = before_stop ]; then
        # The app was never stopped: put the code and image back around it.
        # If the build had started, the image may have been replaced.
        NEW_IMAGE_BUILT=$BUILD_STARTED
        abandon_before_stop "The previous update (to ${NEW_REV:-unknown}) did not finish; the app was not stopped." "$RETRY"
    fi
    roll_back "The previous update (to ${NEW_REV:-unknown}) did not finish." "$RETRY"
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

if [ -f "$FAILED_FILE" ] && [ "$(cat "$FAILED_FILE")" = "$NEW_REV" ]; then
    log WARN "Updating to $NEW_REV failed before (see earlier entries in this log), so it was not retried. It will be once newer commits arrive, or delete $REPO_DIR/$FAILED_FILE to retry now."
    finish 1
fi

if ! git merge-base --is-ancestor "$OLD_REV" "$NEW_REV"; then
    log ERROR "The checkout has commits that are not on $REMOTE/$BRANCH. Not updating."
    finish 1
fi

if ! app_is_running; then
    log WARN "No running '$SERVICE' container was found for this Compose project, so the update was skipped. If the app is running, set COMPOSE_PROJECT_NAME to its project name (INSTALL.md)."
    finish 0
fi

resolve_db_file || finish 1

# A rollback restores the database and moves its side files from here, so
# refuse now rather than find out after migrating. The container runs as
# root, so its files may belong to root when this script does not.
db_dir=$(dirname -- "$DB_FILE")
if [ ! -w "$DB_FILE" ] || [ ! -w "$db_dir" ]; then
    log ERROR "$(id -un 2>/dev/null || id -u) cannot write $DB_FILE or $db_dir, so a failed update could not be rolled back. Not updating. Run this script as root or as the owner of both."
    finish 1
fi

log INFO "Updating $OLD_REV -> $NEW_REV (database: $DB_FILE):"
git log --oneline "$OLD_REV..$NEW_REV" >>"$LOG_FILE" 2>&1

if ! write_state; then
    rm -f "$STATE_FILE.tmp"
    log ERROR "Could not write $REPO_DIR/$STATE_FILE, which a rollback after an interruption needs. Not updating."
    finish 1
fi
UPDATING=1
if ! run_logged git merge --ff-only --quiet "$NEW_REV"; then
    abandon_before_stop "Could not fast-forward to $NEW_REV."
fi

# Build while the current version keeps serving. A failed build leaves the
# running container untouched.
BUILD_STARTED=1
if ! write_state; then
    BUILD_STARTED=0
    abandon_before_stop "Could not record in $REPO_DIR/$STATE_FILE that the new image is being built, so it was not." retry
fi
log INFO "Building the new image."
if ! run_logged compose build "$SERVICE"; then
    abandon_before_stop "Building the new version failed."
fi
NEW_IMAGE_BUILT=1

if ! new_config_db_file; then
    abandon_before_stop "Could not confirm which database the new version will use."
fi
if [ "$RESOLVED_DB" != "$DB_FILE" ]; then
    abandon_before_stop "The new version would use $RESOLVED_DB, but the running app uses $DB_FILE (DATABASE_URL in .env or the volume changed). Restart the app with its current settings first, then update." retry
fi

PHASE=stopping
if ! write_state; then
    PHASE=before_stop
    abandon_before_stop "Could not record in $REPO_DIR/$STATE_FILE that the app is being stopped, so it was not." retry
fi
log INFO "Stopping the app."
if ! run_logged compose stop "$SERVICE" || app_is_running; then
    roll_back "Could not stop the app."
fi

# The app is stopped. Let SQLite settle any side files a crash left, so the
# main file alone is the whole database and a plain copy is consistent.
log INFO "Checking the database with SQLite."
if ! run_logged compose run --label "$ONEOFF_LABEL" --rm -T --no-deps --entrypoint python "$SERVICE" -c "$SETTLE_PY" "$NEW_CONTAINER_DB" \
    || [ -e "$DB_FILE-wal" ]; then
    roll_back "SQLite could not settle the database before the backup (details above), so it was not backed up or migrated." retry
fi
# The backup holds personal data, so only its owner may read it.
candidate="$BACKUP_DIR/wedding_organizer_pre_update_${TIMESTAMP}.db"
if ! (umask 077 && mkdir -p "$BACKUP_DIR" && cp "$DB_FILE" "$candidate") || ! cmp -s "$DB_FILE" "$candidate"; then
    rm -f "$candidate"
    roll_back "Backing up the database failed."
fi
BACKUP_FILE=$candidate
if ! write_state; then
    # Nothing has changed the database yet, so there is nothing to restore.
    BACKUP_FILE=''
    roll_back "Could not record the backup in $REPO_DIR/$STATE_FILE, so the database was not migrated."
fi
# write_state has synced, so the backup and the record of it are on disk
# before migrations change the database.
log INFO "Backed up the database to $BACKUP_FILE"

# Migrate before the new version starts. SKIP_DB_CREATE_ALL stops the app's
# startup create_all() from creating new tables ahead of the migrations that
# create them; SKIP_REMINDER_THREAD stops these one-off commands from sending
# reminders.
if [ -f scripts/baseline_migrations.py ]; then
    log INFO "Checking the database's migration history."
    if ! run_logged compose run --label "$ONEOFF_LABEL" --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 "$SERVICE" python scripts/baseline_migrations.py; then
        roll_back "The database has no migration history, and none could be recorded safely (details above; see TROUBLESHOOTING.md)."
    fi
fi

log INFO "Applying database migrations."
if ! run_logged compose run --label "$ONEOFF_LABEL" --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 "$SERVICE" flask db upgrade; then
    roll_back "Database migration failed."
fi

log INFO "Starting the new version."
if ! run_logged compose up -d "$SERVICE"; then
    roll_back "Could not start the new version."
fi

if ! wait_until_healthy; then
    roll_back "The new version did not pass its health check."
fi

UPDATING=0
rm -f "$STATE_FILE" "$FAILED_FILE"
log INFO "Update complete. Now running $NEW_REV."
finish 0
