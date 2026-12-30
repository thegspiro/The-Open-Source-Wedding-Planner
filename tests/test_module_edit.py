"""Edit pages for the sections that used to be add-and-delete only."""

import re
from datetime import date, time

import pytest

from models import ActivityLog, Gift, HairMakeup, Song, WeddingAccess, WeddingFavor, db
from module_edit import SECTIONS, form_value

BY_ENDPOINT = {section.endpoint: section for section in SECTIONS}
section_ids = pytest.mark.parametrize("section", SECTIONS, ids=lambda s: s.segment)


# The song and gift pages group rows by these and list only the known groups.
_GROUPS = {"moment": "dinner", "event": "shower"}


def _sample(column, section):
    if column.name in _GROUPS:
        return _GROUPS[column.name]
    kind = type(column.type).__name__
    if column.name in section.urls:
        return "https://example.com/original"
    return {"Integer": 7, "Float": 12.5, "Boolean": True, "Date": date(2027, 5, 1),
            "Time": time(9, 30)}.get(kind, f"old {column.name}"[:20])


def _changed(column, section):
    kind = type(column.type).__name__
    if column.name in section.urls:
        return "https://example.com/changed"
    return {"Integer": "9", "Float": "20.25", "Boolean": "on", "Date": "2027-06-02",
            "Time": "14:45"}.get(kind, f"new {column.name}"[:20])


def _create(section, wedding_id):
    columns = section.model.__table__.columns
    row = section.model(wedding_id=wedding_id,
                        **{name: _sample(columns[name], section) for name in section.fields})
    db.session.add(row)
    db.session.commit()
    return row.id


def _url(section, wedding_id, row_id):
    return f"/wedding/{wedding_id}/{section.segment}/{row_id}/edit"


@section_ids
def test_list_page_links_to_the_edit_page(auth_client, section):
    client, seed = auth_client
    wid = seed["wedding_id"]
    url = _url(section, wid, _create(section, wid))
    # Follow the section's own page, the way a person would.
    pages = [rule.build({"wedding_id": wid})[1] for rule in client.application.url_map.iter_rules()
             if rule.endpoint == section.view]
    assert f'href="{url}"' in client.get(pages[0]).get_data(as_text=True)


@section_ids
def test_form_shows_stored_values_and_saving_it_unchanged_changes_nothing(auth_client, section):
    client, seed = auth_client
    wid = seed["wedding_id"]
    row_id = _create(section, wid)
    row = db.session.get(section.model, row_id)
    before = {name: getattr(row, name) for name in section.fields}

    page = client.get(_url(section, wid, row_id))
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Save Changes" in html
    for name, value in before.items():
        if value is not True:
            assert form_value(value) in html, name

    form = {name: "on" if value is True else form_value(value) for name, value in before.items()}
    assert client.post(_url(section, wid, row_id), data=form).status_code == 302
    db.session.expire_all()
    row = db.session.get(section.model, row_id)
    assert {name: getattr(row, name) for name in section.fields} == before


@section_ids
def test_every_field_can_be_changed(auth_client, section):
    client, seed = auth_client
    wid = seed["wedding_id"]
    row_id = _create(section, wid)
    columns = section.model.__table__.columns
    form = {name: _changed(columns[name], section) for name in section.fields}

    assert client.post(_url(section, wid, row_id), data=form).status_code == 302

    db.session.expire_all()
    row = db.session.get(section.model, row_id)
    for name in section.fields:
        expected = "on" if getattr(row, name) is True else form_value(getattr(row, name))
        assert expected == form[name], name
    assert ActivityLog.query.filter_by(wedding_id=wid, action="updated", entity_type=section.noun).count() == 1


@section_ids
def test_a_required_field_cannot_be_emptied(auth_client, section):
    client, seed = auth_client
    wid = seed["wedding_id"]
    row_id = _create(section, wid)
    columns = section.model.__table__.columns
    required = [name for name in section.fields if not columns[name].nullable]
    assert required
    response = client.post(_url(section, wid, row_id), data={name: "  " for name in required})
    assert response.status_code == 400
    db.session.expire_all()
    row = db.session.get(section.model, row_id)
    assert all(getattr(row, name) for name in required)


@section_ids
def test_a_row_from_another_wedding_is_not_found(outsider_client, section):
    client, tenants = outsider_client
    row_id = _create(section, tenants["victim_wedding_id"])
    url = _url(section, tenants["outsider_wedding_id"], row_id)
    assert client.get(url).status_code == 404
    assert client.post(url, data={}).status_code == 404


@section_ids
def test_a_viewer_cannot_save(auth_client, section):
    client, seed = auth_client
    wid = seed["wedding_id"]
    row_id = _create(section, wid)
    WeddingAccess.query.filter_by(wedding_id=wid).one().role = "viewer"
    db.session.commit()
    assert client.post(_url(section, wid, row_id), data={}).status_code == 403


@section_ids
def test_add_form_still_renders_without_values(auth_client, section):
    client, seed = auth_client
    path = f"/wedding/{seed['wedding_id']}/{section.segment}/add"
    html = client.get(path).get_data(as_text=True)
    assert f'action="{path}"' in html
    assert "Save Changes" not in html
    assert not re.search(r'value="None"|>None<|Not set', html)


@pytest.mark.parametrize("field,value", [
    ("duration_minutes", "-1"), ("duration_minutes", "nan"), ("duration_minutes", "abc"),
    ("spotify_url", "javascript:alert(1)"), ("artist", "x" * 201),
])
def test_bad_values_are_refused_and_shown_back(auth_client, field, value):
    client, seed = auth_client
    section = BY_ENDPOINT["music_edit"]
    row_id = _create(section, seed["wedding_id"])
    response = client.post(_url(section, seed["wedding_id"], row_id), data={"title": "Changed", field: value})
    assert response.status_code == 400
    assert value in response.get_data(as_text=True)
    db.session.expire_all()
    assert db.session.get(Song, row_id).title == "old title"


def test_an_old_bad_link_does_not_block_other_edits(auth_client):
    client, seed = auth_client
    song = Song(wedding_id=seed["wedding_id"], title="Old", spotify_url="spotify:track:1")
    db.session.add(song)
    db.session.commit()
    song_id = song.id
    url = _url(BY_ENDPOINT["music_edit"], seed["wedding_id"], song_id)
    assert client.post(url, data={"title": "New", "spotify_url": "spotify:track:1"}).status_code == 302
    db.session.expire_all()
    assert db.session.get(Song, song_id).title == "New"


def test_favor_total_follows_quantity_and_price(auth_client):
    client, seed = auth_client
    favor = WeddingFavor(wedding_id=seed["wedding_id"], description="Jars", quantity=10, cost_per_item=2, total_cost=20)
    db.session.add(favor)
    db.session.commit()
    favor_id = favor.id
    url = _url(BY_ENDPOINT["favors_edit"], seed["wedding_id"], favor_id)
    client.post(url, data={"description": "Jars", "quantity": "30", "cost_per_item": "1.5"})
    db.session.expire_all()
    assert db.session.get(WeddingFavor, favor_id).total_cost == 45


def test_flags_and_ownership_cannot_be_set_through_the_form(auth_client):
    client, seed = auth_client
    gift = Gift(wedding_id=seed["wedding_id"], event="wedding", from_name="Ana", thank_you_sent=True)
    db.session.add(gift)
    db.session.commit()
    gift_id = gift.id
    client.post(_url(BY_ENDPOINT["gifts_edit"], seed["wedding_id"], gift_id),
                data={"event": "shower", "from_name": "Ana", "wedding_id": "999", "thank_you_sent": ""})
    db.session.expire_all()
    gift = db.session.get(Gift, gift_id)
    assert (gift.event, gift.wedding_id, gift.thank_you_sent) == ("shower", seed["wedding_id"], True)


def test_a_category_the_list_does_not_offer_is_kept_and_escaped(auth_client):
    client, seed = auth_client
    appt = HairMakeup(wedding_id=seed["wedding_id"], person_name="Ana", service_type="<b>nails")
    db.session.add(appt)
    db.session.commit()
    html = client.get(_url(BY_ENDPOINT["hair_makeup_edit"], seed["wedding_id"], appt.id)).get_data(as_text=True)
    assert '<option value="&lt;b&gt;nails" selected>' in html
