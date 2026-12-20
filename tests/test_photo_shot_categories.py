"""Every shot on the list shows up, whatever its category.

The shot list page and its printout walk a fixed list of five categories and
render only the shots whose category matches one of them. A shot with no
category, an empty one, or any other value -- all of which a JSON import or a
hand-built POST can store -- vanished from both, though it still counted
toward the list and appeared in the CSV export. The photographer never saw it.
"""

import pytest

from models import db, InspirationIdea, PhotoShot


def _login(client, user_id):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id


@pytest.fixture
def mixed_shots(app, seed_data):
    wid = seed_data["wedding_id"]
    with app.app_context():
        db.session.add_all([
            PhotoShot(wedding_id=wid, category="ceremony", description="First kiss"),
            PhotoShot(wedding_id=wid, category=None, description="Shot with no category"),
            PhotoShot(wedding_id=wid, category="", description="Shot with empty category"),
            PhotoShot(wedding_id=wid, category="family", description="Shot from an import"),
        ])
        db.session.commit()
    return seed_data


ALL_DESCRIPTIONS = [b"First kiss", b"Shot with no category",
                    b"Shot with empty category", b"Shot from an import"]


class TestShotListShowsEveryShot:
    def test_page_shows_uncategorized_shots_under_other(self, client, mixed_shots):
        _login(client, mixed_shots["user_id"])
        resp = client.get(f"/wedding/{mixed_shots['wedding_id']}/photos")
        assert resp.status_code == 200
        for desc in ALL_DESCRIPTIONS:
            assert desc in resp.data
        assert b"<h2>Other</h2>" in resp.data
        assert resp.data.index(b"<h2>Ceremony</h2>") < resp.data.index(b"<h2>Other</h2>")

    def test_printout_shows_uncategorized_shots_under_other(self, client, mixed_shots):
        _login(client, mixed_shots["user_id"])
        resp = client.get(f"/wedding/{mixed_shots['wedding_id']}/print/shot-list")
        assert resp.status_code == 200
        for desc in ALL_DESCRIPTIONS:
            assert desc in resp.data
        assert b"<h2>Other</h2>" in resp.data

    def test_no_other_heading_when_every_shot_is_categorized(self, app, client, seed_data):
        wid = seed_data["wedding_id"]
        with app.app_context():
            db.session.add(PhotoShot(wedding_id=wid, category="portraits",
                                     description="Couple portrait"))
            db.session.commit()
        _login(client, seed_data["user_id"])
        for url in (f"/wedding/{wid}/photos", f"/wedding/{wid}/print/shot-list"):
            resp = client.get(url)
            assert b"Couple portrait" in resp.data
            assert b"<h2>Other</h2>" not in resp.data

    def test_other_shot_keeps_its_reference_links(self, app, client, seed_data):
        wid = seed_data["wedding_id"]
        with app.app_context():
            shot = PhotoShot(wedding_id=wid, category=None, description="Sparkler exit")
            db.session.add(shot)
            db.session.flush()
            db.session.add(InspirationIdea(wedding_id=wid, title="Sparkler tunnel idea",
                                           area="photography",
                                           link_url="https://example.com/sparklers",
                                           photo_shot_id=shot.id))
            db.session.commit()
        _login(client, seed_data["user_id"])
        for url in (f"/wedding/{wid}/photos", f"/wedding/{wid}/print/shot-list"):
            resp = client.get(url)
            assert b"Sparkler exit" in resp.data
            assert b"Sparkler tunnel idea" in resp.data
