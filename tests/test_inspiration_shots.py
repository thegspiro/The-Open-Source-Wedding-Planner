"""Per-pose inspiration references on the photo shot list.

A photography idea can be attached to one shot so the photographer sees the
reference next to the pose: on the shot list page, the printout/PDF and the
CSV export. References are looked up by wedding, never through the shot's
backref, so a stale cross-wedding photo_shot_id can't leak another couple's
idea. Printouts show references as text only, so WeasyPrint is never handed a
user-supplied URL.
"""

import csv
import io
import re
from html import unescape
from unittest.mock import patch

import pytest

from models import ActivityLog, InspirationIdea, PhotoShot, db

EXTERNAL_IMG = re.compile(r'<img[^>]+src="https?:', re.IGNORECASE)


def _idea(app, idea_id):
    with app.app_context():
        return db.session.get(InspirationIdea, idea_id).photo_shot_id


def _make_idea(app, wid, **kwargs):
    with app.app_context():
        fields = {"title": "Loose idea", "area": "photography",
                  "link_url": "https://example.com/pose"}
        fields.update(kwargs)
        idea = InspirationIdea(wedding_id=wid, **fields)
        db.session.add(idea)
        db.session.commit()
        return idea.id


def _make_shot(app, wid, description="Another pose"):
    with app.app_context():
        shot = PhotoShot(wedding_id=wid, description=description, category="portraits")
        db.session.add(shot)
        db.session.commit()
        return shot.id


@pytest.fixture
def populated_client(app, populated_client):
    """The shared fixture's shot has no category; the shot list pages only
    render categorised shots (the add form always sets one), so give it one."""
    _, populated = populated_client
    # populated_wedding keeps its app context (and session) pushed, so edit
    # the shot there rather than through a fresh context it wouldn't see.
    db.session.get(PhotoShot, populated["shot_id"]).category = "portraits"
    db.session.commit()
    return populated_client


def _csv_rows(client, wid):
    resp = client.get(f"/wedding/{wid}/export/photos")
    assert resp.status_code == 200
    return list(csv.reader(io.StringIO(resp.get_data(as_text=True))))


def test_attach_and_detach_reference(app, populated_client):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    idea_id = _make_idea(app, wid, title="Swing pose")
    assert _idea(app, idea_id) is None

    resp = client.post(f"/wedding/{wid}/photos/{shot_id}/references/attach",
                       data={"idea_id": str(idea_id)})
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/wedding/{wid}/photos")
    assert _idea(app, idea_id) == shot_id

    resp = client.post(f"/wedding/{wid}/photos/{shot_id}/references/{idea_id}/detach")
    assert resp.status_code == 302
    assert _idea(app, idea_id) is None
    with app.app_context():
        assert db.session.get(InspirationIdea, idea_id) is not None  # kept on the board


def test_detach_idea_not_on_that_shot_404s(app, populated_client):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    other_shot = _make_shot(app, wid)
    attached = populated["idea_ids"][0]  # on shot_id

    resp = client.post(f"/wedding/{wid}/photos/{other_shot}/references/{attached}/detach")
    assert resp.status_code == 404
    assert _idea(app, attached) == shot_id


def test_attach_with_bad_idea_id_changes_nothing(app, populated_client):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    attached = populated["idea_ids"][0]
    loose = _make_idea(app, wid, title="Loose pose")
    for bad in ("", "abc", "0", "-1", "99999999999999999999999"):
        resp = client.post(f"/wedding/{wid}/photos/{shot_id}/references/attach",
                           data={"idea_id": bad})
        assert resp.status_code == 302, bad
    assert _idea(app, attached) == shot_id
    assert _idea(app, loose) is None


def _log_count(app, wid):
    with app.app_context():
        return ActivityLog.query.filter_by(wedding_id=wid).count()


def test_attach_does_not_move_idea_already_on_another_shot(app, populated_client):
    # Two tabs: the idea was attached to shot A in one; the other still offers it.
    client, populated = populated_client
    wid, shot_a = populated["wedding_id"], populated["shot_id"]
    shot_b = _make_shot(app, wid)
    idea_id = _make_idea(app, wid, title="Two tab idea")
    client.post(f"/wedding/{wid}/photos/{shot_a}/references/attach",
                data={"idea_id": str(idea_id)})
    assert _idea(app, idea_id) == shot_a
    logs = _log_count(app, wid)

    resp = client.post(f"/wedding/{wid}/photos/{shot_b}/references/attach",
                       data={"idea_id": str(idea_id)}, follow_redirects=True)
    assert resp.status_code == 200
    body = unescape(resp.get_data(as_text=True))
    assert '<div class="alert alert-error"' in body
    assert ("That idea is already attached to another shot. "
            "Detach it there first to move it here.") in body
    assert _idea(app, idea_id) == shot_a
    assert _log_count(app, wid) == logs


def test_reattaching_to_the_same_shot_is_not_an_error(app, populated_client):
    # A stale tab re-submits an attach that already happened: nothing to refuse.
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    idea_id = _make_idea(app, wid, title="Already here idea")
    client.post(f"/wedding/{wid}/photos/{shot_id}/references/attach",
                data={"idea_id": str(idea_id)})
    logs = _log_count(app, wid)

    resp = client.post(f"/wedding/{wid}/photos/{shot_id}/references/attach",
                       data={"idea_id": str(idea_id)}, follow_redirects=True)
    body = unescape(resp.get_data(as_text=True))
    assert '<div class="alert alert-info"' in body
    assert "That idea is already attached to this shot." in body
    assert "alert-error" not in body
    assert _idea(app, idea_id) == shot_id
    assert _log_count(app, wid) == logs


def test_attach_rejects_non_photography_idea(app, populated_client):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    flowers = populated["idea_ids"][1]
    logs = _log_count(app, wid)
    resp = client.post(f"/wedding/{wid}/photos/{shot_id}/references/attach",
                       data={"idea_id": str(flowers)}, follow_redirects=True)
    assert ("Only Photography ideas can be attached to a photo shot."
            in unescape(resp.get_data(as_text=True)))
    assert _idea(app, flowers) is None
    assert _log_count(app, wid) == logs


def test_attach_picker_shows_host_and_saved_date(app, populated_client):
    client, populated = populated_client
    wid = populated["wedding_id"]
    loose = _make_idea(app, wid, title="Hosted pose", link_url=None,
                       image_url="https://images.example.org/p.jpg")
    with app.app_context():
        saved = db.session.get(InspirationIdea, loose).created_at.strftime('%b %d, %Y')
    body = unescape(client.get(f"/wedding/{wid}/photos").get_data(as_text=True))
    assert f'<option value="{loose}">Hosted pose — images.example.org ({saved})</option>' in body


def test_print_shot_list_keeps_strict_csp(populated_client):
    client, populated = populated_client
    resp = client.get(f"/wedding/{populated['wedding_id']}/print/shot-list")
    assert resp.status_code == 200
    csp = resp.headers["Content-Security-Policy"]
    assert "img-src 'self' data:;" in csp
    assert "https:" not in csp.split("img-src", 1)[1].split(";", 1)[0]


def test_attach_idea_from_other_wedding_404s(app, populated_client, two_tenants):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    foreign_idea = _make_idea(app, two_tenants["victim_wedding_id"], title="Foreign idea")

    resp = client.post(f"/wedding/{wid}/photos/{shot_id}/references/attach",
                       data={"idea_id": str(foreign_idea)})
    assert resp.status_code == 404
    assert _idea(app, foreign_idea) is None


def test_attach_to_shot_from_other_wedding_404s(app, populated_client, two_tenants):
    client, populated = populated_client
    wid = populated["wedding_id"]
    foreign_shot = _make_shot(app, two_tenants["victim_wedding_id"], "Foreign pose")
    idea_id = _make_idea(app, wid)

    resp = client.post(f"/wedding/{wid}/photos/{foreign_shot}/references/attach",
                       data={"idea_id": str(idea_id)})
    assert resp.status_code == 404
    assert _idea(app, idea_id) is None

    resp = client.post(f"/wedding/{wid}/photos/{foreign_shot}/references/{idea_id}/detach")
    assert resp.status_code == 404


def test_add_reference_prefills_shot(app, populated_client):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]

    body = client.get(f"/wedding/{wid}/inspiration/add?area=photography"
                      f"&shot_id={shot_id}&return_to=photos_view").get_data(as_text=True)
    assert re.search(rf'<option value="{shot_id}"\s+selected', body)

    resp = client.post(f"/wedding/{wid}/inspiration/add", data={
        "title": "Grandma dip", "area": "photography",
        "link_url": "https://example.com/dip", "photo_shot_id": str(shot_id),
        "return_to": "photos_view",
    })
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith(f"/wedding/{wid}/photos")
    with app.app_context():
        idea = InspirationIdea.query.filter_by(wedding_id=wid, title="Grandma dip").one()
        assert idea.photo_shot_id == shot_id


def test_shot_list_shows_reference_image(populated_client):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    resp = client.get(f"/wedding/{wid}/photos")
    body = resp.get_data(as_text=True)
    assert re.search(r'<img[^>]+src="https://i\.pinimg\.com/736x/aa/bb/cc\.jpg"[^>]*'
                     r'referrerpolicy="no-referrer"', body)
    assert "https:" in resp.headers["Content-Security-Policy"]
    assert "+ Add reference" in body
    add_href = re.search(r'href="([^"]*shot_id=%d[^"]*)"' % shot_id, body)
    assert add_href and "return_to=photos_view" in unescape(add_href.group(1))
    assert f"/photos/{shot_id}/references/{populated['idea_ids'][0]}/detach" in body
    assert re.search(r'<a href="https://pin\.it/abc123" class="idea-open-link"', body)


def test_attach_select_lists_only_unattached_photography_ideas(app, populated_client):
    client, populated = populated_client
    wid = populated["wedding_id"]
    # The only photography idea is already attached, so no attach form yet.
    body = client.get(f"/wedding/{wid}/photos").get_data(as_text=True)
    assert "Attach existing idea" not in body

    loose = _make_idea(app, wid, title="Loose pose idea")
    _make_idea(app, wid, title="Flower idea", area="flowers")
    body = client.get(f"/wedding/{wid}/photos").get_data(as_text=True)
    assert "Attach existing idea" in body
    assert f'<option value="{loose}">Loose pose idea — example.com (' in unescape(body)
    assert "Flower idea" not in body
    assert f'<option value="{populated["idea_ids"][0]}">' not in body


def test_print_shot_list_has_links_not_images(populated_client):
    client, populated = populated_client
    wid = populated["wedding_id"]
    body = client.get(f"/wedding/{wid}/print/shot-list").get_data(as_text=True)
    assert "Grandparents portrait" in body
    assert "https://pin.it/abc123" in body
    assert not EXTERNAL_IMG.search(body)
    assert "url(http" not in body


def test_print_share_context_includes_references(app, populated_wedding):
    from app import _get_print_context
    from models import Wedding
    with app.test_request_context():
        wedding = db.session.get(Wedding, populated_wedding["wedding_id"])
        ctx = _get_print_context('shot_list', wedding)
        refs = ctx["shot_refs"][populated_wedding["shot_id"]]
        assert [i.id for i in refs] == [populated_wedding["idea_ids"][0]]


def test_print_pdf_does_not_fetch_external_urls(app, populated_client):
    weasyprint = pytest.importorskip("weasyprint")
    import weasyprint.urls as wp_urls
    client, populated = populated_client
    wid = populated["wedding_id"]
    _make_idea(app, wid, title="Second reference", photo_shot_id=populated["shot_id"],
               link_url="https://example.com/ref-link",
               image_url="https://images.example.com/ref.jpg")

    html = client.get(f"/wedding/{wid}/print/shot-list").get_data(as_text=True)
    assert "https://example.com/ref-link" in html  # shown as text
    assert not EXTERNAL_IMG.search(html)
    assert "url(http" not in html

    fetched = []

    def refuse(*args, **kwargs):
        # WeasyPrint swallows fetcher errors for images, so record as well.
        fetched.append(args)
        raise AssertionError(f"PDF renderer tried to fetch {args!r}")

    patches = [patch("urllib.request.urlopen", refuse)]
    if hasattr(wp_urls, "default_url_fetcher"):
        patches.append(patch.object(wp_urls, "default_url_fetcher", refuse))
    if hasattr(wp_urls, "URLFetcher") and hasattr(wp_urls.URLFetcher, "fetch"):
        patches.append(patch.object(wp_urls.URLFetcher, "fetch", refuse))
    for p in patches:
        p.start()
    try:
        resp = client.get(f"/wedding/{wid}/print/shot-list?format=pdf")
    finally:
        for p in reversed(patches):
            p.stop()
    assert resp.status_code == 200
    assert resp.content_type.startswith("application/pdf")
    assert resp.data.startswith(b"%PDF")
    assert fetched == []
    assert weasyprint  # imported for the skip check


def test_csv_appends_reference_links_column(app, populated_client):
    client, populated = populated_client
    wid = populated["wedding_id"]
    _make_idea(app, wid, title="Image only", link_url=None,
               image_url="https://images.example.com/only.jpg",
               photo_shot_id=populated["shot_id"])
    rows = _csv_rows(client, wid)
    assert rows[0] == ['Category', 'Description', 'People', 'Priority', 'Captured',
                       'Notes', 'Reference links']
    shot_row = next(r for r in rows[1:] if r[1] == "Couple with grandparents")
    assert shot_row[-1] == "https://pin.it/abc123\nhttps://images.example.com/only.jpg"
    other_rows = [r for r in rows[1:] if r[1] != "Couple with grandparents"]
    assert all(r[-1] == "" for r in other_rows)


def test_shot_outputs_ignore_other_weddings_ideas(app, populated_client, two_tenants):
    client, populated = populated_client
    wid, shot_id = populated["wedding_id"], populated["shot_id"]
    # A stale/corrupt row: wedding B's idea pointing at wedding A's shot.
    _make_idea(app, two_tenants["victim_wedding_id"], title="Leaked neighbour idea",
               link_url="https://leak.example/secret",
               image_url="https://leak.example/secret.jpg", photo_shot_id=shot_id)

    for path in ("photos", "print/shot-list"):
        body = client.get(f"/wedding/{wid}/{path}").get_data(as_text=True)
        assert "Leaked neighbour idea" not in body
        assert "leak.example" not in body
    rows = _csv_rows(client, wid)
    assert not any("leak.example" in cell for row in rows for cell in row)

