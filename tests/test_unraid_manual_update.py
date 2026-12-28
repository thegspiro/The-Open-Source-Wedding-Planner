"""The manual Unraid update commands in docs/DEPLOYMENT-GUIDES.md.

They are run as written, with a stand-in for ``docker`` that runs the one-off
SQLite step with this Python on the same data folder and records every call.
"""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / 'docs' / 'DEPLOYMENT-GUIDES.md'
SCRIPT = ROOT / 'scripts' / 'auto-update.sh'

pytestmark = pytest.mark.skipif(shutil.which('sh') is None, reason='needs a POSIX shell')

FAKE_DOCKER = r'''#!/bin/sh
# One line per call: the SQLite code argument spans several lines.
printf '%s' "$*" | tr '\n' ' ' >>"$DOCKER_CALLS"
echo >>"$DOCKER_CALLS"
[ "$1" = run ] || exit 0
shift
data=''
while [ "$#" -gt 0 ]; do
    case "$1" in
        --rm) shift ;;
        -e) shift 2 ;;
        -v) data=${2%%:*}; shift 2 ;;
        *) break ;;
    esac
done
shift  # the image
if [ "$1" = python ] && [ "$2" = -c ]; then
    exec "$PYTHON" -c "$3" "$data${4#/app/instance}"
fi
exit 0
'''


def _commands():
    """The bash block of the 'Updating Options A and B' section."""
    text = GUIDE.read_text()
    section = text[text.index('### Updating Options A and B'):]
    return re.search(r'```bash\n(.*?)```', section, re.S).group(1)


def _settle_code(text, name):
    start = text.index(f"{name}='") + len(f"{name}='")
    return text[start:text.index("'\n", start)]


@pytest.fixture
def unraid(tmp_path):
    data = tmp_path / 'appdata'
    data.mkdir()
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    docker = bin_dir / 'docker'
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    calls = tmp_path / 'calls'
    commands = _commands().replace('DATA=/mnt/user/appdata/wedding-organizer', f'DATA={data}')
    assert str(data) in commands

    def run():
        env = dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                   DOCKER_CALLS=str(calls), PYTHON=sys.executable)
        result = subprocess.run(['sh', '-c', commands], capture_output=True, text=True,
                                env=env, timeout=60)
        made = calls.read_text().splitlines() if calls.exists() else []
        return result, made

    return data, run


def _committed_db(path, rows=2000):
    conn = sqlite3.connect(path)
    conn.execute('create table t(x)')
    conn.executemany('insert into t values (?)', [('committed',)] * rows)
    conn.commit()
    conn.close()


def _backups(data):
    return sorted(data.glob('wedding_organizer.db.pre-update-*'))


def test_the_guide_settles_with_the_same_code_as_the_nightly_script():
    assert _settle_code(_commands(), 'SETTLE') == _settle_code(SCRIPT.read_text(), 'SETTLE_PY')


def test_settling_comes_after_the_stop_and_before_the_copy():
    lines = _commands().splitlines()
    order = [next(i for i, line in enumerate(lines) if line.startswith(prefix))
             for prefix in ('docker stop', '[ -f "$DATA/$DB" ]', 'docker run --rm -v "$DATA:/app/instance" "$IMAGE" python -c "$SETTLE"',
                            '[ ! -e "$DATA/$DB-wal" ]', 'cp "$DATA/$DB" "$BACKUP"')]
    assert order == sorted(order)


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='needs fork to leave a hot journal')
def test_a_crashed_write_is_rolled_back_before_the_backup(unraid):
    data, run = unraid
    db = data / 'wedding_organizer.db'
    _committed_db(db)
    pid = os.fork()
    if pid == 0:  # the app killed mid-write, leaving a hot journal
        crashed = sqlite3.connect(db, isolation_level=None)
        crashed.execute('pragma cache_size=1')
        crashed.execute('begin')
        crashed.execute("update t set x='uncommitted'")
        os._exit(0)
    os.waitpid(pid, 0)
    assert Path(f'{db}-journal').stat().st_size > 0

    result, calls = run()

    assert 'Migrated.' in result.stdout, result.stdout + result.stderr
    assert not Path(f'{db}-journal').exists()
    [backup] = _backups(data)
    rows = sqlite3.connect(backup).execute('select x, count(*) from t group by x').fetchall()
    assert rows == [('committed', 2000)]
    assert calls[1] == 'stop wedding-organizer'
    assert 'python -c import sqlite3' in calls[2]
    assert 'python scripts/baseline_migrations.py' in calls[3]
    assert 'flask db upgrade' in calls[4]


def test_an_ordinary_database_is_backed_up_and_migrated(unraid):
    data, run = unraid
    _committed_db(data / 'wedding_organizer.db', rows=3)

    result, calls = run()

    assert 'Backup verified' in result.stdout and 'Migrated.' in result.stdout, result.stderr
    [backup] = _backups(data)
    assert backup.read_bytes() == (data / 'wedding_organizer.db').read_bytes()
    assert len(calls) == 5


def test_a_missing_database_stops_before_anything_creates_it(unraid):
    data, run = unraid

    result, calls = run()

    assert 'STOPPED' in result.stdout
    assert 'Backup verified' not in result.stdout
    assert not (data / 'wedding_organizer.db').exists()
    assert calls == ['pull ghcr.io/thegspiro/the-open-source-wedding-planner:latest',
                     'stop wedding-organizer']


def test_a_failed_settle_stops_before_the_backup(unraid):
    data, run = unraid
    (data / 'wedding_organizer.db').write_bytes(b'not a database' * 100)

    result, calls = run()

    assert 'STOPPED' in result.stdout
    assert 'Backup verified' not in result.stdout
    assert _backups(data) == []
    assert not any('baseline_migrations' in c or 'flask db upgrade' in c for c in calls)


def test_a_wal_left_behind_stops_before_the_backup(unraid):
    data, run = unraid
    db = data / 'wedding_organizer.db'
    _committed_db(db, rows=3)
    # Another process still holding the database open keeps its WAL in place.
    holder = sqlite3.connect(db)
    holder.execute('pragma journal_mode=wal')
    holder.execute("insert into t values ('more')")
    holder.commit()
    try:
        assert Path(f'{db}-wal').exists()
        result, calls = run()
    finally:
        holder.close()

    assert 'STOPPED' in result.stdout
    assert _backups(data) == []
    assert not any('flask db upgrade' in c for c in calls)
