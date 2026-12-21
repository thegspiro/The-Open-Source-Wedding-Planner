"""The Docker build context must not carry wedding data into the image.

The Dockerfile copies the whole clone (`COPY . .`). Backups written by
scripts/backup.sh and scripts/auto-update.sh, the SQLite side files a
rollback moves next to them, and the update script's logs and state all live
in the clone. Docker matches a pattern without a directory part, such as
`*.db`, against the top level only, so these need patterns of their own.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _patterns():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def test_databases_and_side_files_are_excluded_at_any_depth():
    patterns = _patterns()
    for suffix in ("db", "db-journal", "db-wal", "db-shm"):
        assert f"**/*.{suffix}" in patterns


def test_backup_log_and_update_state_paths_are_excluded():
    patterns = _patterns()
    assert {"instance/", "backups/", "logs/", ".auto-update*", ".env"} <= patterns


def test_nothing_is_re_included():
    """A "!" pattern could bring an excluded file back into the image."""
    assert not [p for p in _patterns() if p.startswith("!")]
