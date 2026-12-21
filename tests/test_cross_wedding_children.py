"""Child records owned through a parent row stay inside their wedding.

SeatingTable, VenueFixture, BudgetExpense and friends have no wedding_id of
their own; they reach it through reception, ceremony, budget, honeymoon or
vendor. get_entity_or_404 used to skip the ownership check for them, and some
handlers called Model.query.get_or_404 directly. Here the owner of one wedding
aims every such route at the other wedding's ids, through their own wedding's
URL, and every one must 404 without touching the row.
"""

import pytest

from models import (
    db, Ceremony, CeremonyTimelineItem, CeremonyReading, Reception,
    ReceptionTimelineItem, MenuItem, SeatingTable, VenueFixture, Honeymoon,
    PackingItem, Budget, BudgetExpense, BudgetCategoryLimit, Vendor, VendorNote,
    VendorQuote, Guest, SeatingPreference,
)


@pytest.fixture
def victim_children(app, two_tenants):
    """One of each indirectly owned record, all in the victim's wedding."""
    wid = two_tenants["victim_wedding_id"]
    with app.app_context():
        ceremony = Ceremony(wedding_id=wid)
        reception = Reception(wedding_id=wid)
        honeymoon = Honeymoon(wedding_id=wid)
        budget = Budget(wedding_id=wid, total_budget=10000)
        vendor = Vendor(wedding_id=wid, category="florist", business_name="Victim Florist")
        db.session.add_all([ceremony, reception, honeymoon, budget, vendor])
        db.session.flush()

        rows = {
            "ceremony_timeline": CeremonyTimelineItem(ceremony_id=ceremony.id, order=1, item_name="Vows"),
            "reading": CeremonyReading(ceremony_id=ceremony.id, title="Sonnet 116"),
            "reception_timeline": ReceptionTimelineItem(reception_id=reception.id, order=1, item_name="Toast"),
            "menu": MenuItem(reception_id=reception.id, name="Cake"),
            "table": SeatingTable(reception_id=reception.id, table_number="1", capacity=8,
                                  x_position=10, y_position=20, rotation=0),
            "fixture": VenueFixture(reception_id=reception.id, fixture_type="dance_floor",
                                    width_inches=200, height_inches=200, x_position=5, y_position=5),
            "packing": PackingItem(honeymoon_id=honeymoon.id, item_name="Passport", packed=False),
            "expense": BudgetExpense(budget_id=budget.id, category="venue",
                                     item_name="Secret Venue", estimated_cost=4321),
            "limit": BudgetCategoryLimit(budget_id=budget.id, category="venue", limit_amount=5000),
            "note": VendorNote(vendor_id=vendor.id, subject="Contract"),
            "quote": VendorQuote(wedding_id=wid, category="florist", vendor_name="Q", is_selected=False),
            "guest": Guest(wedding_id=wid, name="Victim Guest"),
            "guest2": Guest(wedding_id=wid, name="Victim Guest Two"),
        }
        db.session.add_all(rows.values())
        db.session.commit()
        ids = {k: v.id for k, v in rows.items()}
        ids["vendor"] = vendor.id
        return ids


def _routes(ids, own_vendor_id):
    """(method, path suffix under /wedding/<own id>, kwargs) for each attack."""
    return [
        ("post", f"/honeymoon/packing/{ids['packing']}/toggle", {}),
        ("post", f"/honeymoon/packing/{ids['packing']}/delete", {}),
        ("post", f"/reception/timeline/{ids['reception_timeline']}/delete", {}),
        ("post", f"/reception/menu/{ids['menu']}/delete", {}),
        ("post", f"/reception/table/{ids['table']}/delete", {}),
        ("post", f"/ceremony/reading/{ids['reading']}/delete", {}),
        ("post", f"/ceremony/timeline/{ids['ceremony_timeline']}/delete", {}),
        ("get", f"/budget/expense/{ids['expense']}/edit", {}),
        ("post", f"/budget/expense/{ids['expense']}/edit",
         {"data": {"category": "x", "item_name": "pwned", "estimated_cost": "1"}}),
        ("post", f"/budget/expense/{ids['expense']}/delete", {}),
        ("post", f"/budget/category-limit/{ids['limit']}/delete", {}),
        ("post", f"/vendors/{ids['vendor']}/notes/{ids['note']}/delete", {}),
        ("post", f"/vendors/{own_vendor_id}/notes/{ids['note']}/delete", {}),
        ("post", f"/vendors/{ids['vendor']}/notes/add", {"data": {"subject": "fake"}}),
        ("post", f"/vendor-quotes/{ids['quote']}/select", {}),
        ("post", f"/vendor-quotes/{ids['quote']}/delete", {}),
        ("post", f"/seating-chart/table/{ids['table']}/edit", {"data": {"table_name": "pwned"}}),
        ("post", f"/seating-chart/table/{ids['table']}/delete", {}),
        ("post", f"/seating-chart/table/{ids['table']}/rotate", {}),
        ("post", "/seating-chart/update-position", {"json": {"table_id": ids["table"], "x": 99, "y": 99}}),
        ("post", f"/seating-chart/fixture/{ids['fixture']}/delete", {}),
        ("post", "/seating-chart/fixture/update-position",
         {"json": {"fixture_id": ids["fixture"], "x": 99, "y": 99}}),
        ("post", "/seating-chart/preferences/add",
         {"data": {"guest_id": ids["guest"], "other_guest_id": ids["guest2"]}}),
    ]


def _snapshot(ids):
    table = db.session.get(SeatingTable, ids["table"])
    fixture = db.session.get(VenueFixture, ids["fixture"])
    expense = db.session.get(BudgetExpense, ids["expense"])
    return {
        "ceremony_timeline": db.session.get(CeremonyTimelineItem, ids["ceremony_timeline"]) is not None,
        "reading": db.session.get(CeremonyReading, ids["reading"]) is not None,
        "reception_timeline": db.session.get(ReceptionTimelineItem, ids["reception_timeline"]) is not None,
        "menu": db.session.get(MenuItem, ids["menu"]) is not None,
        "table": table and (table.table_name, table.x_position, table.y_position, table.rotation),
        "fixture": fixture and (fixture.x_position, fixture.y_position),
        "packing": db.session.get(PackingItem, ids["packing"]).packed,
        "expense": expense and (expense.item_name, expense.estimated_cost),
        "limit": db.session.get(BudgetCategoryLimit, ids["limit"]) is not None,
        "notes": VendorNote.query.filter_by(vendor_id=ids["vendor"]).count(),
        "quote": db.session.get(VendorQuote, ids["quote"]).is_selected,
        "prefs": SeatingPreference.query.count(),
    }


def test_owner_of_another_wedding_cannot_touch_indirect_children(app, outsider_client, victim_children):
    client, tenants = outsider_client
    own = tenants["outsider_wedding_id"]
    with app.app_context():
        own_vendor = Vendor(wedding_id=own, category="florist", business_name="Mine")
        db.session.add(own_vendor)
        db.session.commit()
        own_vendor_id = own_vendor.id
        before = _snapshot(victim_children)

    for method, suffix, kwargs in _routes(victim_children, own_vendor_id):
        resp = getattr(client, method)(f"/wedding/{own}{suffix}", **kwargs)
        assert resp.status_code == 404, f"{method.upper()} {suffix} -> {resp.status_code}"
        assert b"Secret Venue" not in resp.data

    with app.app_context():
        assert _snapshot(victim_children) == before


def test_bulk_assign_ignores_other_weddings_guests_and_tables(app, outsider_client, victim_children):
    client, tenants = outsider_client
    own = tenants["outsider_wedding_id"]

    resp = client.post(f"/wedding/{own}/seating-chart/bulk-assign",
                       data={"table_id": victim_children["table"]})
    assert resp.status_code == 404

    with app.app_context():
        reception = Reception(wedding_id=own)
        db.session.add(reception)
        db.session.flush()
        own_table = SeatingTable(reception_id=reception.id, table_number="9", capacity=8)
        db.session.add(own_table)
        db.session.commit()
        own_table_id = own_table.id

    client.post(f"/wedding/{own}/seating-chart/bulk-assign",
                data={"table_id": own_table_id, "guest_ids": [victim_children["guest"]]})
    with app.app_context():
        assert db.session.get(Guest, victim_children["guest"]).table_id is None


def test_owner_can_still_manage_their_own_children(app, client, two_tenants, victim_children):
    with client.session_transaction() as sess:
        sess["user_id"] = two_tenants["victim_id"]
    wid = two_tenants["victim_wedding_id"]

    resp = client.get(f"/wedding/{wid}/budget/expense/{victim_children['expense']}/edit")
    assert resp.status_code == 200
    resp = client.post(f"/wedding/{wid}/seating-chart/table/{victim_children['table']}/rotate")
    assert resp.status_code == 200
    resp = client.post(f"/wedding/{wid}/vendors/{victim_children['vendor']}/notes/{victim_children['note']}/delete")
    assert resp.status_code == 302
    resp = client.post(f"/wedding/{wid}/ceremony/reading/{victim_children['reading']}/delete")
    assert resp.status_code == 302

    with app.app_context():
        assert db.session.get(SeatingTable, victim_children["table"]).rotation == 90
        assert db.session.get(VendorNote, victim_children["note"]) is None
        assert db.session.get(CeremonyReading, victim_children["reading"]) is None
