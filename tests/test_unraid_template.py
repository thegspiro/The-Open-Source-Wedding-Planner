"""The Unraid template points at an image that exists and settings the app reads.

The template named a Docker Hub image that was never published, so installing
it from Unraid failed at the pull. The image is now published to GHCR by
.github/workflows/publish-image.yml, which lowercases the repository path
because registry paths must be lowercase. These tests pin the template to
that same name, and check that every variable and path it offers is one the
app actually uses, so a renamed setting cannot leave the template silently
configuring nothing.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ET.parse(ROOT / 'unraid-template.xml').getroot()


def _project_path():
    project = TEMPLATE.findtext('Project')
    match = re.fullmatch(r'https://github\.com/([^/]+/[^/]+)', project or '')
    assert match, f'unexpected <Project>: {project!r}'
    return match.group(1)


def test_repository_is_the_published_ghcr_image():
    expected = 'ghcr.io/' + _project_path().lower()
    assert TEMPLATE.findtext('Repository') == expected


def test_publish_workflow_uses_ghcr_and_lowercases_the_name():
    workflow = (ROOT / '.github/workflows/publish-image.yml').read_text()
    assert 'name="ghcr.io/$(printf \'%s\' "$REPOSITORY" | tr \'[:upper:]\' \'[:lower:]\')"' in workflow
    assert 'imagetools create --tag "$NAME:latest"' in workflow
    # latest moves only to main's current tip, so re-runs cannot roll it back.
    assert 'commits/main' in workflow


def test_template_tag_is_published():
    assert TEMPLATE.findtext('Branch/Tag') == 'latest'


def test_variables_are_ones_the_app_reads():
    source = '\n'.join(
        (ROOT / name).read_text() for name in ('app.py', 'email_service.py')
    )
    read = set(re.findall(r"environ\.get\(\s*'([A-Z_]+)'", source))
    read |= set(re.findall(r"getenv\(\s*'([A-Z_]+)'", source))
    offered = {
        config.get('Target')
        for config in TEMPLATE.iter('Config')
        if config.get('Type') == 'Variable'
    }
    assert offered, 'template offers no variables'
    assert offered <= read, f'not read by the app: {sorted(offered - read)}'


def test_data_path_is_the_instance_directory():
    paths = [
        config.get('Target')
        for config in TEMPLATE.iter('Config')
        if config.get('Type') == 'Path'
    ]
    assert paths == ['/app/instance']
    compose = (ROOT / 'docker-compose.yml').read_text()
    assert ':/app/instance' in compose


def test_port_matches_the_image():
    ports = [
        config.get('Target')
        for config in TEMPLATE.iter('Config')
        if config.get('Type') == 'Port'
    ]
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert ports == ['4345']
    assert 'EXPOSE 4345' in dockerfile


def test_secret_key_has_no_default_to_keep():
    """A prefilled key is a published key: sessions signed with it can be forged."""
    configs = {c.get('Target'): c for c in TEMPLATE.iter('Config')}
    secret = configs['SECRET_KEY']
    assert secret.get('Default') == ''
    assert secret.get('Required') == 'true'
    assert secret.get('Mask') == 'true'
