"""Public embed pages render the couple's details as they were entered."""

import re
from datetime import date, time

import pytest

from models import Accommodation, WeddingBranding, Ceremony, Reception, RehearsalDinner, Wedding, db


@pytest.fixture
def embed_wedding(database, seed_data):
    wedding = db.session.get(Wedding, seed_data["wedding_id"])
    wedding.embed_enabled = True
    wedding.embed_token = "embed-test-token"
    db.session.commit()
    return seed_data["wedding_id"]


def _replace(wedding_id, model, **values):
    model.query.filter_by(wedding_id=wedding_id).delete()
    db.session.add(model(wedding_id=wedding_id, **values))
    db.session.commit()


@pytest.mark.parametrize("rate", ("189", "$189 per night", "from €150"))
def test_travel_page_shows_the_rate_as_typed_and_the_deadline(client, embed_wedding, rate):
    _replace(embed_wedding, Accommodation, accommodation_type="hotel", name="Test Hotel", rate=rate, deadline=date(2027, 4, 1))
    response = client.get("/embed/embed-test-token/travel")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert rate in html
    assert "April" in html or "Apr" in html


def test_travel_page_escapes_the_rate(client, embed_wedding):
    _replace(embed_wedding, Accommodation, accommodation_type="hotel", name="Test Hotel", rate="<script>x</script>")
    response = client.get("/embed/embed-test-token/travel")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "<script>x</script>" not in html


def test_events_page_uses_twelve_hour_times(client, embed_wedding):
    _replace(embed_wedding, Ceremony, start_time=time(15, 30), venue_name="Chapel")
    _replace(embed_wedding, Reception, start_time=time(17, 5), end_time=time(0, 0), venue_name="Barn")
    _replace(embed_wedding, RehearsalDinner, start_time=time(18, 0), venue_name="Trattoria")
    response = client.get("/embed/embed-test-token/events")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for shown in ("3:30 PM", "5:05 PM", "12:00 AM", "6:00 PM"):
        assert shown in html
    assert "15:30" not in html and "17:05" not in html


def test_embed_headings_stay_readable_with_a_pale_secondary_colour(client, embed_wedding):
    _replace(embed_wedding, WeddingBranding, secondary_color="#fffff0")
    response = client.get("/embed/embed-test-token/events")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    heading = html.split(" h2 {")[1].split("}")[0]
    assert re.search(r"^\s*color: #3d3530;", heading, flags=re.M)
