#!/bin/bash
# Wedding Organizer - Database Backup Script
#
# Usage:
#   ./scripts/backup.sh                    # Backup to ./backups/
#   ./scripts/backup.sh /path/to/backups   # Backup to custom directory
#   ./scripts/backup.sh --restore latest   # Restore most recent backup
#   ./scripts/backup.sh --restore FILE     # Restore specific backup
#
# Automate with cron (daily at 2am):
#   0 2 * * * /path/to/wedding-organizer/scripts/backup.sh

set -euo pipefail

# Paths given on the command line are relative to where the script was called
# from; everything else is relative to the application folder. Cron starts jobs
# in the home folder, so the defaults must not depend on the current one.
absolute_path() {
    case "$1" in
        /*) printf '%s\n' "$1" ;;
        *)  printf '%s/%s\n' "$PWD" "$1" ;;
    esac
}
APP_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

# Configuration
DB_PATH="$APP_DIR/instance/wedding_organizer.db"
DEFAULT_BACKUP_DIR="$APP_DIR/backups"
if [[ -n "${1:-}" && "${1:-}" != "--restore" ]]; then
    BACKUP_DIR=$(absolute_path "$1")
else
    BACKUP_DIR="$DEFAULT_BACKUP_DIR"
fi
MAX_BACKUPS=30  # Keep last 30 backups
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
BACKUP_FILE="$BACKUP_DIR/wedding_organizer_${TIMESTAMP}.db"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; exit 1; }

# Print files, newest first. $1 is "backups" or "safety" (the copies made just
# before a restore), $2 the folder. Prints nothing when there are none.
list_newest_first() {
    local file kind
    for file in "$2"/wedding_organizer_*.db; do
        [[ -f "$file" ]] || continue
        kind=backups
        case "${file##*/}" in *_pre_restore_*) kind=safety ;; esac
        if [[ "$kind" == "$1" ]]; then printf '%s\n' "${file##*/}"; fi
    done | sort -r | while IFS= read -r file; do printf '%s/%s\n' "$2" "$file"; done
}

# Keep the newest $MAX_BACKUPS files of one kind, and never delete $3 (optional).
rotate() {
    local removed=0 file
    while IFS= read -r file; do
        if [[ -n "${3:-}" && "$file" -ef "$3" ]]; then continue; fi
        rm -f -- "$file"
        removed=$((removed + 1))
    done < <(list_newest_first "$1" "$2" | tail -n "+$((MAX_BACKUPS + 1))")
    if [[ "$removed" -gt 0 ]]; then
        info "Cleaned up $removed old backup(s), keeping last $MAX_BACKUPS"
    fi
}

# Restore mode
if [[ "${1:-}" == "--restore" ]]; then
    RESTORE_FILE="${2:-latest}"

    if [[ "$RESTORE_FILE" == "latest" ]]; then
        # Safety copies hold the data a restore replaced, so "latest" skips them.
        RESTORE_FILE=$(list_newest_first backups "$BACKUP_DIR" | sed -n 1p)
        [[ -z "$RESTORE_FILE" ]] && error "No backups found in $BACKUP_DIR/"
    else
        RESTORE_FILE=$(absolute_path "$RESTORE_FILE")
    fi

    [[ ! -f "$RESTORE_FILE" ]] && error "Backup file not found: $RESTORE_FILE"

    info "Restoring from: $RESTORE_FILE"

    # Safety backup of current database before restore
    if [[ -f "$DB_PATH" ]]; then
        SAFETY="$BACKUP_DIR/wedding_organizer_pre_restore_${TIMESTAMP}.db"
        mkdir -p "$BACKUP_DIR"
        cp "$DB_PATH" "$SAFETY"
        info "Current database backed up to: $SAFETY"
    fi

    cp "$RESTORE_FILE" "$DB_PATH"
    info "Database restored successfully!"
    # Only now: the copy being restored may itself be the oldest safety copy.
    rotate safety "$BACKUP_DIR" "$RESTORE_FILE"
    info "Restart the container: docker-compose restart"
    exit 0
fi

# Backup mode
[[ ! -f "$DB_PATH" ]] && error "Database not found at $DB_PATH"

mkdir -p "$BACKUP_DIR"

# Use SQLite backup command if available (safer for running databases)
if command -v sqlite3 &>/dev/null; then
    sqlite3 "$DB_PATH" ".backup '$BACKUP_FILE'"
else
    cp "$DB_PATH" "$BACKUP_FILE"
fi

# Verify backup
if [[ -f "$BACKUP_FILE" ]] && [[ -s "$BACKUP_FILE" ]]; then
    SIZE=$(du -h "$BACKUP_FILE" | cut -f1)
    info "Backup created: $BACKUP_FILE ($SIZE)"
else
    error "Backup failed!"
fi

# Cleanup old backups
rotate backups "$BACKUP_DIR"

info "Backup complete!"
