"""Features that had a working route but no button, and the pages that now offer them."""

import re
from datetime import datetime

import pytest

from models import (Attire, BridalPartyMember, BudgetExpense, CeremonyReading, CeremonyTimelineItem, Comment,
                    Guest, MenuItem, Person, ReceptionTimelineItem, Task, Vendor, Wedding, db)


@pytest.fixture
def owner(populated_client):
    client, populated = populated_client
    return client, populated["wedding_id"]


def fresh(model, entity_id):
    db.session.expire_all()
    return db.session.get(model, entity_id)


def page(client, path):
    response = client.get(path)
    assert response.status_code == 200
    return response.get_data(as_text=True)


class TestWeddingDetails:
    FORM = {"couple_names": "Ann & Lee", "wedding_date": "2028-02-29", "email": "a@example.com", "phone": "555-010-0000"}

    def test_the_details_can_be_changed(self, owner):
        client, wid = owner
        assert f"/wedding/{wid}/details" in page(client, f"/wedding/{wid}")
        assert client.post(f"/wedding/{wid}/details", data=self.FORM).status_code == 302
        wedding = fresh(Wedding, wid)
        assert (wedding.couple_names, wedding.wedding_date, wedding.email, wedding.phone) == (
            "Ann & Lee", datetime(2028, 2, 29), "a@example.com", "555-010-0000")

    @pytest.mark.parametrize("bad", [{"couple_names": " "}, {"wedding_date": ""}, {"wedding_date": "soon"},
                                     {"email": "nope"}, {"phone": "<script>"}])
    def test_a_bad_value_saves_nothing_and_keeps_what_was_typed(self, owner, bad):
        client, wid = owner
        before = fresh(Wedding, wid).couple_names
        response = client.post(f"/wedding/{wid}/details", data={**self.FORM, **bad})
        assert response.status_code == 200
        assert fresh(Wedding, wid).couple_names == before
        if "couple_names" not in bad:
            assert "Ann &amp; Lee" in response.get_data(as_text=True)

    def test_deleting_needs_the_names(self, owner):
        client, wid = owner
        client.post(f"/wedding/{wid}/delete", data={"confirm_name": "wrong"})
        assert fresh(Wedding, wid) is not None
        client.post(f"/wedding/{wid}/delete", data={"confirm_name": "populated  couple"})
        assert fresh(Wedding, wid) is None
        assert Guest.query.count() == 0

    def test_only_the_owner_is_offered_the_delete_button(self, client, roles):
        for role, offered in (("owner", True), ("planner", False)):
            with client.session_transaction() as sess:
                sess["user_id"] = roles[f"{role}_id"]
            from flask import g
            g.pop("user", None)
            body = page(client, f"/wedding/{roles['wedding_id']}/details")
            assert ("Delete Wedding" in body) is offered


class TestPeople:
    def test_add_then_remove_keeps_what_was_linked(self, owner):
        client, wid = owner
        assert "/people/add" in page(client, f"/wedding/{wid}/people")
        client.post(f"/wedding/{wid}/people/add", data={"name": "Sam"})
        person = Person.query.filter_by(name="Sam").one()
        assert person.display_order == 2
        guest = Guest.query.first()
        member = BridalPartyMember.query.first()
        attire = Attire.query.first()
        guest.person_id = member.person_id = attire.person_id = person.id
        db.session.commit()
        action = re.search(rf'action="([^"]*/{person.id}/delete)"', page(client, f"/wedding/{wid}/people")).group(1)
        client.post(action)
        assert Person.query.filter_by(name="Sam").count() == 0
        for row in (guest, member, attire):
            assert fresh(type(row), row.id).person_id is None

    def test_a_blank_name_is_refused(self, owner):
        client, wid = owner
        client.post(f"/wedding/{wid}/people/add", data={"name": "  "})
        assert Person.query.count() == 1


class TestWeddingParty:
    def test_cards_have_edit_and_remove(self, owner):
        client, wid = owner
        member = BridalPartyMember.query.first()
        body = page(client, f"/wedding/{wid}/bridal-party")
        assert f"/bridal-party/{member.id}/edit" in body
        assert f"/bridal-party/{member.id}/delete" in body

    def test_a_side_nobody_has_any_more_is_kept(self, owner):
        client, wid = owner
        member = BridalPartyMember.query.first()
        member.side = "Old label"
        guest = Guest.query.first()
        guest.side, guest.guest_type = "Old label", "Neighbour"
        db.session.commit()
        for path in (f"bridal-party/{member.id}/edit", f"guests/{guest.id}/edit"):
            assert '<option value="Old label" selected>' in page(client, f"/wedding/{wid}/{path}")
        assert '<option value="Neighbour" selected>' in page(client, f"/wedding/{wid}/guests/{guest.id}/edit")


@pytest.mark.parametrize("view, add, form, model", [
    ("ceremony", "ceremony/reading/add", {"title": "Sonnet 116", "author": "", "reader_name": ""}, CeremonyReading),
    ("ceremony", "ceremony/timeline/add", {"item_name": "Ring warming"}, CeremonyTimelineItem),
    ("reception", "reception/menu/add", {"name": "Mushroom risotto", "course": "entree"}, MenuItem),
    ("reception", "reception/timeline/add", {"item_name": "Sparkler exit", "scheduled_time": "late"},
     ReceptionTimelineItem),
])
def test_rows_can_be_added_and_removed_from_their_page(owner, view, add, form, model):
    client, wid = owner
    before = model.query.count()
    assert f'action="/wedding/{wid}/{add}"' in page(client, f"/wedding/{wid}/{view}")
    key = next(iter(form))
    client.post(f"/wedding/{wid}/{add}", data={**form, key: " "})
    assert model.query.count() == before
    client.post(f"/wedding/{wid}/{add}", data=form)
    assert model.query.count() == before + 1
    body = page(client, f"/wedding/{wid}/{view}")
    assert form[key] in body
    row = model.query.order_by(model.id.desc()).first()
    folder = add.removesuffix("/add")
    action = re.search(rf'action="(/wedding/{wid}/{folder}[^"]*/{row.id}/delete)"', body).group(1)
    client.post(action)
    assert model.query.count() == before


def test_an_entree_becomes_an_rsvp_meal_choice(owner):
    client, wid = owner
    wedding = fresh(Wedding, wid)
    wedding.rsvp_enabled, wedding.rsvp_token = True, "tok"
    db.session.commit()
    client.post(f"/wedding/{wid}/reception/menu/add", data={"name": "Mushroom risotto", "course": "entree"})
    assert "Mushroom risotto" in page(client, "/rsvp/tok")


def test_milestones_can_be_cleared_from_the_tasks_page(owner):
    client, wid = owner
    action = f'action="/wedding/{wid}/milestones/clear"'
    Task.query.update({"is_milestone": False})
    db.session.commit()
    assert action not in page(client, f"/wedding/{wid}/tasks")
    client.post(f"/wedding/{wid}/milestones/generate")
    assert action in page(client, f"/wedding/{wid}/tasks")


class TestComments:
    def _add(self, client, wid, kind, entity_id, content="Call back Tuesday"):
        return client.post(f"/wedding/{wid}/comment/add",
                           data={"entity_type": kind, "entity_id": entity_id, "content": content})

    @pytest.mark.parametrize("kind, model, path", [
        ("vendor", Vendor, "vendors/{}/edit"), ("task", Task, "tasks/{}/edit"),
        ("expense", BudgetExpense, "budget/expense/{}/edit"), ("guest", Guest, "guests/{}/edit"),
    ])
    def test_they_show_on_their_item_and_go_with_it(self, owner, kind, model, path):
        client, wid = owner
        Comment.query.delete()
        db.session.commit()
        row = model.query.first()
        self._add(client, wid, kind, row.id, "<b>Call</b> back")
        assert "&lt;b&gt;Call&lt;/b&gt; back" in page(client, f"/wedding/{wid}/{path.format(row.id)}")
        db.session.delete(fresh(model, row.id))
        db.session.commit()
        assert Comment.query.count() == 0

    def test_clearing_milestones_takes_their_comments(self, owner):
        client, wid = owner
        Comment.query.delete()
        client.post(f"/wedding/{wid}/milestones/generate")
        task = Task.query.filter_by(is_milestone=True).first()
        self._add(client, wid, "task", task.id)
        assert Comment.query.count() == 1
        client.post(f"/wedding/{wid}/milestones/clear")
        assert Comment.query.count() == 0

    def test_bad_targets_and_blank_comments_are_refused(self, owner):
        client, wid = owner
        before = Comment.query.count()
        task = Task.query.first()
        assert self._add(client, wid, "user", 1).status_code == 400
        assert self._add(client, wid, "task", 99999).status_code == 404
        self._add(client, wid, "task", task.id, "  ")
        other = Wedding(couple_names="Other", wedding_date=datetime(2028, 1, 1), email="o@example.com")
        db.session.add(other)
        db.session.flush()
        foreign = Vendor(wedding_id=other.id, category="x", business_name="Private")
        db.session.add(foreign)
        db.session.commit()
        assert self._add(client, wid, "vendor", foreign.id).status_code == 404
        assert Comment.query.count() == before


def test_every_checklist_line_can_be_picked_when_adding_stationery(owner):
    import app as app_module
    client, wid = owner
    body = page(client, f"/wedding/{wid}/invitations/add")
    for item_type in app_module.STATIONERY_ITEM_TYPES.values():
        assert f'<option value="{item_type}"' in body
