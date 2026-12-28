"""Inspiration board: add, edit, delete, toggles, filters and link safety.

Ideas carry two user-pasted URLs. These tests drive the board through its
forms and check what is stored and what is rendered: only http(s) links, https
images, long CDN URLs kept whole, foreign vendor/task/shot IDs refused, and the
board never leaking onto the share dashboard or redirecting off-site.
"""

import re
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import parse_qs, urlsplit

from models import db, ActivityLog, InspirationIdea, PhotoShot, Task, Vendor, Wedding


def _count(app, wid):
    with app.app_context():
        return InspirationIdea.query.filter_by(wedding_id=wid).count()


def _as(client, user_id):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
    return client


def _make_idea(app, wid, **kwargs):
    with app.app_context():
        fields = {"title": "Role idea", "link_url": "https://example.com/x", "area": "flowers"}
        fields.update(kwargs)
        idea = InspirationIdea(wedding_id=wid, **fields)
        db.session.add(idea)
        db.session.commit()
        return idea.id


class TestAdd:
    def test_add_stores_idea(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Peony arch",
            "link_url": "https://www.pinterest.com/pin/123/",
            "image_url": "https://i.pinimg.com/736x/peony.jpg",
            "area": "flowers",
            "notes": "Blush and white",
        })
        assert resp.status_code == 302
        with app.app_context():
            idea = InspirationIdea.query.filter_by(wedding_id=wid, title="Peony arch").one()
            assert idea.link_url == "https://www.pinterest.com/pin/123/"
            assert idea.image_url == "https://i.pinimg.com/736x/peony.jpg"
            assert idea.area == "flowers"
            assert idea.notes == "Blush and white"
            assert idea.is_favorite is False

    def test_add_requires_a_link_or_image(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        before = _count(app, wid)
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={"title": "Only a title"})
        assert resp.status_code == 200
        assert "Add a link or an image address" in resp.get_data(as_text=True)
        assert _count(app, wid) == before

    def test_add_rejects_javascript_url(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Sneaky", "link_url": "javascript:alert(1)",
        })
        assert resp.status_code == 200
        assert "Links must start with http:// or https://." in resp.get_data(as_text=True)
        with app.app_context():
            assert InspirationIdea.query.filter_by(title="Sneaky").count() == 0

    def test_add_rejects_http_image(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Plain image", "image_url": "http://x.example/a.jpg",
        })
        assert resp.status_code == 200
        assert "Image addresses must start with https://." in resp.get_data(as_text=True)
        with app.app_context():
            assert InspirationIdea.query.filter_by(title="Plain image").count() == 0

    def test_error_rerenders_with_user_values(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Keep my title", "image_url": "http://x.example/a.jpg", "notes": "keep these notes",
        })
        body = resp.get_data(as_text=True)
        assert 'value="Keep my title"' in body
        assert "keep these notes" in body

    def test_long_image_url_round_trips(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        base = "https://i.pinimg.com/originals/aa/bb/cc.jpg?"
        long_url = base + "q=" + "x" * (900 - len(base) - 2)
        assert len(long_url) == 900
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Long CDN", "image_url": long_url,
        })
        assert resp.status_code == 302
        with app.app_context():
            idea = InspirationIdea.query.filter_by(title="Long CDN").one()
            assert idea.image_url == long_url

    def test_unknown_area_becomes_other(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Odd area", "link_url": "https://example.com/a", "area": "spaceships",
        })
        with app.app_context():
            assert InspirationIdea.query.filter_by(title="Odd area").one().area == "other"

    def test_links_to_own_vendor_task_shot_are_kept(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        with app.app_context():
            task_id = Task.query.filter_by(wedding_id=wid).first().id
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Linked", "link_url": "https://example.com/a", "area": "photography",
            "vendor_id": str(populated["vendor_id"]), "task_id": str(task_id),
            "photo_shot_id": str(populated["shot_id"]),
        })
        assert resp.status_code == 302
        with app.app_context():
            idea = InspirationIdea.query.filter_by(title="Linked").one()
            assert idea.vendor_id == populated["vendor_id"]
            assert idea.task_id == task_id
            assert idea.photo_shot_id == populated["shot_id"]

    def test_foreign_vendor_task_shot_rejected(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        with app.app_context():
            other = Wedding(couple_names="Other Couple", email="other@example.com",
                            wedding_date=datetime.utcnow() + timedelta(days=60))
            db.session.add(other)
            db.session.flush()
            vendor = Vendor(wedding_id=other.id, category="florist", business_name="Elsewhere Florals")
            task = Task(wedding_id=other.id, title="Other task", due_date=datetime.utcnow())
            shot = PhotoShot(wedding_id=other.id, description="Other shot")
            db.session.add_all([vendor, task, shot])
            db.session.commit()
            foreign = {"vendor_id": vendor.id, "task_id": task.id, "photo_shot_id": shot.id}

        messages = {
            "vendor_id": "That vendor isn't part of this wedding.",
            "task_id": "That task isn't part of this wedding.",
            "photo_shot_id": "That shot isn't part of this wedding.",
        }
        for field, foreign_id in foreign.items():
            title = f"Foreign {field}"
            resp = client.post(f"/wedding/{wid}/inspiration/add", data={
                "title": title, "link_url": "https://example.com/a", field: str(foreign_id),
            })
            assert resp.status_code == 200
            assert messages[field] in unescape(resp.get_data(as_text=True))
            with app.app_context():
                assert InspirationIdea.query.filter_by(title=title).count() == 0

    def test_garbage_and_huge_ids_are_rejected_not_crashing(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        for bad in ("abc", "99999999999999999999999"):
            resp = client.post(f"/wedding/{wid}/inspiration/add", data={
                "title": "Bad id", "link_url": "https://example.com/a", "vendor_id": bad,
            })
            assert resp.status_code == 200
        assert client.get(f"/wedding/{wid}/inspiration/add?shot_id=99999999999999999999999").status_code == 200
        with app.app_context():
            assert InspirationIdea.query.filter_by(title="Bad id").count() == 0

    def test_add_get_prefills_area_and_shot(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.get(
            f"/wedding/{wid}/inspiration/add?area=photography&shot_id={populated['shot_id']}"
            "&return_to=photos_view"
        )
        body = resp.get_data(as_text=True)
        assert resp.status_code == 200
        assert 'value="photography" selected' in body
        assert f'value="{populated["shot_id"]}" selected' in body
        assert 'name="return_to" value="photos_view"' in body


class TestEdit:
    def test_edit_clearing_image_keeps_link(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][0]
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/edit", data={
            "title": "Grandparents portrait", "link_url": "https://pin.it/abc123",
            "image_url": "", "area": "photography",
        })
        assert resp.status_code == 302
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.image_url is None
            assert idea.link_url == "https://pin.it/abc123"

        board = client.get(f"/wedding/{wid}/inspiration").get_data(as_text=True)
        assert "i.pinimg.com/736x/aa/bb/cc.jpg" not in board
        assert "pin.it" in board

    def test_edit_clearing_both_is_rejected(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][0]
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/edit", data={
            "title": "Renamed", "link_url": "", "image_url": "", "area": "photography",
        })
        assert resp.status_code == 200
        assert "Add a link or an image address" in resp.get_data(as_text=True)
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.title == "Grandparents portrait"
            assert idea.link_url == "https://pin.it/abc123"
            assert idea.image_url == "https://i.pinimg.com/736x/aa/bb/cc.jpg"

    def test_edit_get_shows_current_values(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.get(f"/wedding/{wid}/inspiration/{populated['idea_ids'][0]}/edit")
        assert resp.status_code == 200
        assert 'value="Grandparents portrait"' in resp.get_data(as_text=True)
        # The form never renders the idea's picture, so it keeps the strict policy.
        assert "img-src 'self' data:;" in resp.headers["Content-Security-Policy"]

    SHOT_NEEDS_PHOTOGRAPHY = ("Only Photography ideas can be attached to a photo shot. "
                              "Set the area to Photography, or set Photo shot to None.")

    def test_moving_idea_out_of_photography_with_shot_still_chosen_is_refused(
            self, app, populated_client):
        """Nothing is dropped silently: the user must choose between the two."""
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][0]
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/edit", data={
            "title": "Grandparents portrait", "link_url": "https://pin.it/abc123",
            "area": "flowers", "photo_shot_id": str(populated["shot_id"]),
        })
        assert resp.status_code == 200
        assert self.SHOT_NEEDS_PHOTOGRAPHY in unescape(resp.get_data(as_text=True))
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.area == "photography"
            assert idea.photo_shot_id == populated["shot_id"]

    def test_moving_idea_out_of_photography_after_clearing_its_shot(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][0]
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/edit", data={
            "title": "Grandparents portrait", "link_url": "https://pin.it/abc123",
            "area": "flowers", "photo_shot_id": "",
        })
        assert resp.status_code == 302
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.area == "flowers"
            assert idea.photo_shot_id is None

    def test_adding_non_photography_idea_with_a_shot_is_refused(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Bouquet close-up", "link_url": "https://example.com/bouquet",
            "area": "other", "photo_shot_id": str(populated["shot_id"]),
        })
        assert resp.status_code == 200
        assert self.SHOT_NEEDS_PHOTOGRAPHY in unescape(resp.get_data(as_text=True))
        with app.app_context():
            assert InspirationIdea.query.filter_by(title="Bouquet close-up").count() == 0

    def test_title_with_control_characters_is_rejected(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        resp = client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": "Bell\x07title", "link_url": "https://example.com/a",
        })
        assert resp.status_code == 200
        assert "Titles can't contain control characters." in unescape(resp.get_data(as_text=True))
        with app.app_context():
            assert InspirationIdea.query.filter(InspirationIdea.title.like("Bell%")).count() == 0


def test_add_form_keeps_strict_image_csp(populated_client):
    client, populated = populated_client
    resp = client.get(f"/wedding/{populated['wedding_id']}/inspiration/add")
    assert resp.status_code == 200
    assert "img-src 'self' data:;" in resp.headers["Content-Security-Policy"]


class TestTogglesAndDelete:
    def test_toggles_flip_flags(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][1]
        assert client.post(f"/wedding/{wid}/inspiration/{idea_id}/favorite").status_code == 302
        assert client.post(f"/wedding/{wid}/inspiration/{idea_id}/decided").status_code == 302
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.is_favorite is True
            assert idea.is_decided is True
        client.post(f"/wedding/{wid}/inspiration/{idea_id}/favorite")
        client.post(f"/wedding/{wid}/inspiration/{idea_id}/decided")
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.is_favorite is False
            assert idea.is_decided is False

    def test_toggles_do_not_write_activity_log(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][1]
        with app.app_context():
            before = ActivityLog.query.filter_by(wedding_id=wid).count()
        client.post(f"/wedding/{wid}/inspiration/{idea_id}/favorite")
        client.post(f"/wedding/{wid}/inspiration/{idea_id}/decided")
        with app.app_context():
            assert ActivityLog.query.filter_by(wedding_id=wid).count() == before

    def test_delete_removes_row(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][1]
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/delete")
        assert resp.status_code == 302
        with app.app_context():
            assert db.session.get(InspirationIdea, idea_id) is None

    def test_idea_from_another_wedding_is_404(self, app, populated_client, two_tenants):
        client, populated = populated_client
        wid = populated["wedding_id"]
        other_idea = _make_idea(app, two_tenants["victim_wedding_id"], title="Not yours")
        assert client.post(f"/wedding/{wid}/inspiration/{other_idea}/delete").status_code == 404
        assert client.get(f"/wedding/{wid}/inspiration/{other_idea}/edit").status_code == 404
        with app.app_context():
            assert db.session.get(InspirationIdea, other_idea) is not None


class TestBoard:
    def test_board_filters(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        photo, flowers = "Grandparents portrait", "Wild meadow bouquet"

        body = client.get(f"/wedding/{wid}/inspiration?area=flowers").get_data(as_text=True)
        assert flowers in body and photo not in body

        body = client.get(f"/wedding/{wid}/inspiration?area=flowers&area=photography").get_data(as_text=True)
        assert flowers in body and photo in body

        body = client.get(f"/wedding/{wid}/inspiration?area=bogus").get_data(as_text=True)
        assert flowers in body and photo in body

        body = client.get(f"/wedding/{wid}/inspiration?favorites=1").get_data(as_text=True)
        assert flowers not in body and photo not in body

        client.post(f"/wedding/{wid}/inspiration/{populated['idea_ids'][1]}/favorite")
        body = client.get(f"/wedding/{wid}/inspiration?favorites=1").get_data(as_text=True)
        assert flowers in body and photo not in body

        body = client.get(f"/wedding/{wid}/inspiration?decided=1").get_data(as_text=True)
        assert flowers not in body and photo not in body

    def test_area_filter_is_multi_select_checkboxes(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        _make_idea(app, wid, title="Long reception table", area="reception")
        _make_idea(app, wid, title="Naked cake", area="cake")
        body = client.get(f"/wedding/{wid}/inspiration?area=reception&area=cake").get_data(as_text=True)
        boxes = re.findall(r'<input[^>]*name="area"[^>]*>', body)
        checked = {re.search(r'value="([^"]+)"', b).group(1) for b in boxes if "checked" in b}
        assert checked == {"reception", "cake"}
        assert len(boxes) > 2  # one checkbox per area, not a single select
        assert "<select" not in body.split('class="module-section idea-filters"', 1)[1].split("</form>", 1)[0]
        assert "Long reception table" in body and "Naked cake" in body
        assert "Wild meadow bouquet" not in body

    def test_board_card_actions_keep_filters(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][1]
        body = client.get(f"/wedding/{wid}/inspiration?area=flowers&area=cake&favorites=0").get_data(as_text=True)
        form = body.split(f"/inspiration/{idea_id}/favorite", 1)[1].split("</form>", 1)[0]
        assert re.search(r'name="area" value="flowers"', form)
        assert re.search(r'name="area" value="cake"', form)

        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/favorite",
                           data={"area": ["flowers", "cake", "bogus"], "favorites": "1",
                                 "return_to": ""})
        location = urlsplit(resp.headers["Location"])
        assert location.path == f"/wedding/{wid}/inspiration"
        assert not location.netloc or location.netloc == "localhost"
        assert parse_qs(location.query) == {"area": ["flowers", "cake"], "favorites": ["1"]}

        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/decided",
                           data={"area": "https://evil.example", "return_to": "https://evil.example",
                                 "next": "https://evil.example"})
        assert resp.headers["Location"].endswith(f"/wedding/{wid}/inspiration")
        assert "evil" not in resp.headers["Location"]

    def test_board_delete_keeps_filters(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = _make_idea(app, wid, title="Delete me")
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/delete",
                           data={"area": "flowers", "decided": "1"})
        location = urlsplit(resp.headers["Location"])
        assert location.path == f"/wedding/{wid}/inspiration"
        assert parse_qs(location.query) == {"area": ["flowers"], "decided": ["1"]}

    def test_board_renders_safe_markup(self, app, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        _make_idea(app, wid, title="<script>alert(1)</script>",
                   link_url="https://www.pinterest.com/pin/999/")
        body = client.get(f"/wedding/{wid}/inspiration").get_data(as_text=True)
        assert 'rel="noopener noreferrer nofollow"' in body
        assert re.search(r'<a href="https://www\.pinterest\.com/pin/999/" class="idea-open-link"', body)
        assert 'referrerpolicy="no-referrer"' in body
        assert "pinterest.com" in body
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
        assert "<script>alert(1)</script>" not in body

    def test_board_csp_allows_https_images(self, populated_client):
        client, populated = populated_client
        resp = client.get(f"/wedding/{populated['wedding_id']}/inspiration")
        assert resp.status_code == 200
        assert "img-src 'self' data: https:;" in resp.headers["Content-Security-Policy"]

    def test_empty_board_explains_image_address(self, auth_client):
        client, seed = auth_client
        resp = client.get(f"/wedding/{seed['wedding_id']}/inspiration")
        assert resp.status_code == 200
        assert "Copy image address" in resp.get_data(as_text=True)

    def test_more_modules_links_to_board(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        body = client.get(f"/wedding/{wid}/more").get_data(as_text=True)
        assert "Inspiration Board" in body
        assert f"/wedding/{wid}/inspiration" in body


class TestAccess:
    def test_viewer_can_read_but_not_write(self, app, client, roles):
        wid = roles["wedding_id"]
        idea_id = _make_idea(app, wid)
        _as(client, roles["viewer_id"])

        assert client.get(f"/wedding/{wid}/inspiration").status_code == 200
        posts = [
            ("add", {"title": "Viewer idea", "link_url": "https://example.com/v"}),
            (f"{idea_id}/edit", {"title": "Hacked", "link_url": "https://example.com/v"}),
            (f"{idea_id}/delete", {}),
            (f"{idea_id}/favorite", {}),
            (f"{idea_id}/decided", {}),
        ]
        for path, data in posts:
            resp = client.post(f"/wedding/{wid}/inspiration/{path}", data=data)
            assert resp.status_code == 403, path
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.title == "Role idea"
            assert idea.is_favorite is False
            assert InspirationIdea.query.filter_by(wedding_id=wid).count() == 1

    def test_planner_can_write(self, app, client, roles):
        wid = roles["wedding_id"]
        _as(client, roles["planner_id"])
        resp = client.post(f"/wedding/{wid}/inspiration/add",
                           data={"title": "Planner idea", "link_url": "https://example.com/p"})
        assert resp.status_code == 302

    def test_outsider_gets_refused(self, app, outsider_client):
        client, tenants = outsider_client
        wid = tenants["victim_wedding_id"]
        idea_id = _make_idea(app, wid)
        assert client.get(f"/wedding/{wid}/inspiration").status_code == 403
        assert client.post(f"/wedding/{wid}/inspiration/add",
                           data={"title": "x", "link_url": "https://example.com"}).status_code == 403
        assert client.post(f"/wedding/{wid}/inspiration/{idea_id}/delete").status_code == 403
        assert _count(app, wid) == 1


class TestReturnTo:
    def _post(self, client, wid, return_to):
        return client.post(f"/wedding/{wid}/inspiration/add", data={
            "title": f"Return {return_to}", "link_url": "https://example.com/r",
            "return_to": return_to,
        })

    def test_return_to_is_whitelisted(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        for bad in ("https://evil.example", "delete_wedding", ""):
            resp = self._post(client, wid, bad)
            assert resp.status_code == 302
            assert resp.headers["Location"].endswith(f"/wedding/{wid}/inspiration"), bad

        resp = self._post(client, wid, "flowers_view")
        assert resp.headers["Location"].endswith(f"/wedding/{wid}/flowers")

    def test_card_actions_honour_return_to(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        idea_id = populated["idea_ids"][1]
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/favorite",
                           data={"return_to": "flowers_view"})
        assert resp.headers["Location"].endswith(f"/wedding/{wid}/flowers")
        resp = client.post(f"/wedding/{wid}/inspiration/{idea_id}/decided",
                           data={"return_to": "https://evil.example"})
        assert resp.headers["Location"].endswith(f"/wedding/{wid}/inspiration")


def test_shared_view_has_no_ideas(app, client, populated_wedding):
    with app.app_context():
        wedding = db.session.get(Wedding, populated_wedding["wedding_id"])
        wedding.share_token = "inspiration-share-token"
        db.session.commit()
    resp = client.get("/shared/inspiration-share-token")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Grandparents portrait" not in body
    assert "Wild meadow bouquet" not in body
    assert "img-src 'self' data:;" in resp.headers["Content-Security-Policy"]


def test_url_inputs_have_no_maxlength(populated_client):
    # Browsers silently cut a long paste at maxlength; the server enforces the limit instead.
    import re
    client, populated = populated_client
    resp = client.get(f"/wedding/{populated['wedding_id']}/inspiration/add")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    for name in ("link_url", "image_url"):
        tag = re.search(rf'<input[^>]*name="{name}"[^>]*>', body)
        assert tag is not None
        assert "maxlength" not in tag.group(0)
