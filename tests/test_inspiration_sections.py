"""Saved-inspiration section on module pages.

Each module page that maps to inspiration areas shows up to six matching ideas,
opts in to external images, and links to the board filtered by every area.
"""

from html import unescape
from urllib.parse import parse_qs, urlparse

import pytest

from models import INSPIRATION_AREA_PAGES, InspirationIdea, db

PAGE_PATHS = {
    'photos_view': 'photos',
    'flowers_view': 'flowers',
    'attire_view': 'attire',
    'hair_makeup_view': 'hair-makeup',
    'ceremony_view': 'ceremony',
    'reception_view': 'reception',
    'invitations_view': 'invitations',
    'signage_view': 'signage',
    'favors_view': 'favors',
    'branding_view': 'branding',
    'honeymoon_view': 'honeymoon',
}


def _add_ideas(app, wid, area, count, prefix):
    with app.app_context():
        for i in range(count):
            db.session.add(InspirationIdea(
                wedding_id=wid, title=f"{prefix} {i}", area=area,
                link_url=f"https://example.com/{prefix}/{i}"))
        db.session.commit()


def test_page_map_is_covered():
    assert set(PAGE_PATHS) == set(INSPIRATION_AREA_PAGES)


@pytest.mark.parametrize('endpoint', sorted(INSPIRATION_AREA_PAGES))
def test_each_module_page_shows_its_section(populated_client, endpoint):
    client, populated = populated_client
    resp = client.get(f"/wedding/{populated['wedding_id']}/{PAGE_PATHS[endpoint]}")
    assert resp.status_code == 200
    assert "Saved inspiration" in resp.get_data(as_text=True)
    assert "https:" in resp.headers["Content-Security-Policy"]


def test_flowers_page_lists_flowers_idea_only(populated_client):
    client, populated = populated_client
    body = client.get(f"/wedding/{populated['wedding_id']}/flowers").get_data(as_text=True)
    assert "Wild meadow bouquet" in body
    assert "Grandparents portrait" not in body


def test_reception_page_includes_cake_ideas(app, populated_client):
    client, populated = populated_client
    _add_ideas(app, populated['wedding_id'], 'cake', 1, 'Tiered')
    body = client.get(f"/wedding/{populated['wedding_id']}/reception").get_data(as_text=True)
    assert "Tiered 0" in body


def test_section_caps_at_six_with_see_all_link(app, populated_client):
    client, populated = populated_client
    wid = populated['wedding_id']
    _add_ideas(app, wid, 'flowers', 7, 'Bloom')  # plus the fixture's one = 8
    body = client.get(f"/wedding/{wid}/flowers").get_data(as_text=True)
    assert body.count('class="dashboard-card idea-card') == 6
    assert "See all 8 on the board" in body


def test_see_all_link_keeps_every_area(app, populated_client):
    client, populated = populated_client
    wid = populated['wedding_id']
    _add_ideas(app, wid, 'cake', 8, 'Cake')
    body = client.get(f"/wedding/{wid}/reception").get_data(as_text=True)
    assert body.count('class="dashboard-card idea-card') == 6
    assert "See all 8" in body
    start = body.index('See all 8')
    href = unescape(body[body.rindex('href="', 0, start) + 6:body.index('"', body.rindex('href="', 0, start) + 6)])
    assert "area=reception" in href and "area=cake" in href
    assert sorted(parse_qs(urlparse(href).query)['area']) == ['cake', 'reception']
    board = client.get(href).get_data(as_text=True)
    for i in range(8):
        assert f"Cake {i}" in board


def test_add_button_prefills_area_and_return_to(populated_client):
    client, populated = populated_client
    wid = populated['wedding_id']
    body = unescape(client.get(f"/wedding/{wid}/reception").get_data(as_text=True))
    assert f"/wedding/{wid}/inspiration/add?" in body
    assert "area=reception" in body and "return_to=reception_view" in body


def test_empty_section_shows_hint(client, populated_wedding):
    # a second page with no ideas of its own
    with client.session_transaction() as sess:
        sess["user_id"] = populated_wedding["user_id"]
    body = client.get(f"/wedding/{populated_wedding['wedding_id']}/favors").get_data(as_text=True)
    assert "Saved inspiration" in body
    assert "+ Add idea" in body


def test_csp_unchanged_on_unrelated_page(populated_client):
    client, populated = populated_client
    resp = client.get(f"/wedding/{populated['wedding_id']}/guests")
    assert "img-src 'self' data:;" in resp.headers["Content-Security-Policy"]
