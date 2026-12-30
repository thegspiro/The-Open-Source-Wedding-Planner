#!/bin/sh
# Start the app with no more access than it needs.
#
# The container starts as root. This script switches to whichever account owns
# the folder holding the database, then starts the app. If root owns that
# folder the app stays user 0 but gives up every root capability, so it can
# write files root owns and nothing more. Nothing needs configuring: to run as
# another account, give that account the folder.
#
# If the switch isn't possible (a network share that refuses it, or a platform
# that already restricts the container), the app starts as before.

set -eu

INSTANCE_DIR=/app/instance

# Already started as another user (docker --user, Kubernetes runAsUser).
[ "$(id -u)" -eq 0 ] || exec "$@"

# Work out where SQLite keeps its file, the same way the app does: relative
# paths are under the instance folder.
url=${DATABASE_URL:-sqlite:///wedding_organizer.db}
url=${url%%\?*}
case $url in
    sqlite:////?*) database=/${url#sqlite:////} ;;
    sqlite:///?*) database=$INSTANCE_DIR/${url#sqlite:///} ;;
    *) database='' ;;
esac
data_dir=$INSTANCE_DIR
[ -z "$database" ] || data_dir=$(dirname "$database")

unchanged() {
    echo "docker-entrypoint: $1 Starting as root, as earlier versions did." >&2
    shift
    exec "$@"
}

[ -d "$data_dir" ] || unchanged "$data_dir does not exist." "$@"
uid=$(stat -c %u "$data_dir")
gid=$(stat -c %g "$data_dir")

as_owner() {
    setpriv --reuid="$uid" --regid="$gid" --clear-groups \
        --inh-caps=-all --bounding-set=-all --no-new-privs -- "$@"
}

as_owner test -w "$data_dir" 2>/dev/null ||
    unchanged "user $uid, the owner of $data_dir, cannot be used to write there." "$@"

# Earlier versions ran as root, so the database may belong to root even though
# the folder does not. Only the database's own files change hands, and links
# are never followed.
if [ -n "$database" ]; then
    for file in "$database" "$database-journal" "$database-wal" "$database-shm"; do
        if [ -f "$file" ] && [ ! -L "$file" ] && [ "$(stat -c %u "$file")" != "$uid" ]; then
            chown -h "$uid:$gid" "$file" 2>/dev/null || true
        fi
        if [ -e "$file" ] && ! as_owner test -w "$file"; then
            unchanged "user $uid cannot write to $file." "$@"
        fi
    done
fi

# A secret file may be readable only by root.
if [ -n "${SECRET_KEY_FILE:-}" ] && [ -r "$SECRET_KEY_FILE" ] && ! as_owner test -r "$SECRET_KEY_FILE"; then
    unchanged "user $uid cannot read SECRET_KEY_FILE." "$@"
fi

[ "$uid" -eq 0 ] || export HOME=/tmp
exec setpriv --reuid="$uid" --regid="$gid" --clear-groups \
    --inh-caps=-all --bounding-set=-all --no-new-privs -- "$@"
