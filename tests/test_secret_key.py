"""The app must not serve with a SECRET_KEY anyone can read.

Flask signs session cookies with SECRET_KEY, so with a key published in this
repository (an example file, docker-compose.yml's fallback or the Unraid
template's old default) anyone can forge a login cookie. Under gunicorn,
which is how the Docker image serves the app, such a key stops the app from
starting. Tests, `flask db` commands and `python app.py` only warn.
"""

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import KNOWN_DEFAULT_SECRET_KEYS, check_secret_key, resolve_secret_key

ROOT = Path(__file__).resolve().parent.parent
GUNICORN = {'SERVER_SOFTWARE': 'gunicorn/22.0.0'}


@pytest.mark.parametrize('key', sorted(KNOWN_DEFAULT_SECRET_KEYS) + [None, '  ', ' change-me-to-a-random-string\n'])
def test_known_default_is_refused_under_gunicorn(key):
    with pytest.raises(RuntimeError, match='Refusing to start'):
        check_secret_key(key, GUNICORN)


def test_known_default_only_warns_outside_gunicorn(caplog):
    check_secret_key('dev-secret-key-change-in-production', {})
    assert 'Using default SECRET_KEY' in caplog.text


def test_a_real_key_is_accepted_quietly(caplog):
    check_secret_key('9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08', GUNICORN)
    assert caplog.text == ''


REAL_KEY = 'a-real-random-key-0123456789abcdef0123456789abcdef'


def test_secret_key_file_is_read_when_secret_key_is_unset(tmp_path):
    """Docker secrets, as the Swarm guide uses them: the file ends in a newline."""
    secret = tmp_path / 'secret_key'
    secret.write_text(REAL_KEY + '\n')
    assert resolve_secret_key({'SECRET_KEY_FILE': str(secret)}) == REAL_KEY
    assert resolve_secret_key({'SECRET_KEY': '', 'SECRET_KEY_FILE': str(secret)}) == REAL_KEY


def test_secret_key_wins_over_secret_key_file(tmp_path):
    secret = tmp_path / 'secret_key'
    secret.write_text('from-the-file')
    assert resolve_secret_key({'SECRET_KEY': REAL_KEY, 'SECRET_KEY_FILE': str(secret)}) == REAL_KEY


@pytest.mark.parametrize('placeholder', ['your-secret-key-change-in-production', '', 'dev-secret-key-change-in-production'])
def test_secret_key_file_wins_over_an_example_secret_key(tmp_path, placeholder):
    """docker-compose.yml sets SECRET_KEY to its example whenever .env leaves it out."""
    secret = tmp_path / 'secret_key'
    secret.write_text(REAL_KEY + '\n')
    assert resolve_secret_key({'SECRET_KEY': placeholder, 'SECRET_KEY_FILE': str(secret)}) == REAL_KEY


def test_without_either_the_development_default_is_used():
    assert resolve_secret_key({}) == 'dev-secret-key-change-in-production'


def test_unreadable_secret_key_file_stops_without_showing_contents(tmp_path):
    with pytest.raises(RuntimeError, match='could not be read.*Refusing to start'):
        resolve_secret_key({'SECRET_KEY_FILE': str(tmp_path / 'missing')})
    binary = tmp_path / 'binary'
    binary.write_bytes(b'\xff\xfe' + REAL_KEY.encode())
    with pytest.raises(RuntimeError) as raised:
        resolve_secret_key({'SECRET_KEY_FILE': str(binary)})
    assert REAL_KEY not in str(raised.value)


def test_empty_or_default_secret_key_file_is_refused_under_gunicorn(tmp_path):
    for content in ('\n', 'change-me-to-a-random-string\n'):
        secret = tmp_path / 'secret_key'
        secret.write_text(content)
        with pytest.raises(RuntimeError, match='Refusing to start'):
            check_secret_key(resolve_secret_key({'SECRET_KEY_FILE': str(secret)}), GUNICORN)


def test_every_key_published_in_the_repository_is_known():
    """A new example key elsewhere must be added to the list, or it would be accepted."""
    published = set()
    published |= set(re.findall(r'^SECRET_KEY=(.*)$', (ROOT / '.env.example').read_text(), re.M))
    published |= set(re.findall(r'SECRET_KEY:-([^}]*)\}', (ROOT / 'docker-compose.yml').read_text()))
    published |= set(re.findall(r"environ\.get\('SECRET_KEY', '([^']*)'\)", (ROOT / 'app.py').read_text()))
    guides = (ROOT / 'docs' / 'DEPLOYMENT-GUIDES.md').read_text()
    published |= set(re.findall(r'SECRET_KEY: *"([^"]*)"', guides))
    published |= set(re.findall(r'echo +"([^"]*)" *\| *docker secret create', guides))
    published.add('change-me-to-a-random-string')  # the Unraid template's former default
    assert published
    assert published <= KNOWN_DEFAULT_SECRET_KEYS


@pytest.mark.skipif(shutil.which('gunicorn') is None and not (Path(sys.executable).parent / 'gunicorn').exists(),
                    reason='gunicorn is not installed')
@pytest.mark.parametrize('key, key_file, starts', [
    ('your-secret-key-change-in-production', None, False),
    (None, None, False),
    (REAL_KEY, None, True),
    (None, REAL_KEY + '\n', True),
    (None, 'dev-secret-key-change-in-production\n', False),
    ('your-secret-key-change-in-production', REAL_KEY, True),  # Compose's fallback plus a secret file
])
def test_gunicorn_as_the_image_runs_it(tmp_path, key, key_file, starts):
    """Start gunicorn with --preload, as the Dockerfile does."""
    gunicorn = Path(sys.executable).parent / 'gunicorn'
    command = [str(gunicorn) if gunicorn.exists() else 'gunicorn',
               '--bind', '127.0.0.1:0', '--workers', '1', '--preload', 'app:app']
    env = {k: v for k, v in os.environ.items()
           if k not in ('SECRET_KEY', 'SECRET_KEY_FILE', 'SERVER_SOFTWARE')}
    env['DATABASE_URL'] = f'sqlite:///{tmp_path / "test.db"}'
    if key is not None:
        env['SECRET_KEY'] = key
    if key_file is not None:
        (tmp_path / 'secret_key').write_text(key_file)
        env['SECRET_KEY_FILE'] = str(tmp_path / 'secret_key')
    log = tmp_path / 'gunicorn.log'
    with log.open('w') as out:
        proc = subprocess.Popen(command, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.time() + 90
            while time.time() < deadline and proc.poll() is None:
                if 'Booting worker' in log.read_text():
                    break
                time.sleep(0.2)
        finally:
            running = proc.poll() is None
            if running:
                proc.terminate()
                proc.wait(timeout=30)
    output = log.read_text()
    if starts:
        assert running and 'Booting worker' in output, output
        assert 'Refusing to start' not in output
    else:
        assert not running and proc.returncode != 0, output
        assert 'Refusing to start' in output
