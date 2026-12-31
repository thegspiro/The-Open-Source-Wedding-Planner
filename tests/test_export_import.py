"""Full-plan export and import.

This is the highest blast-radius code in the repository -- it is how a couple
moves their plan between installations, and how they get it back after a
mistake -- and none of it was executed by the suite: not the export, not the
import, not one of the parse helpers (_parse_dt, _parse_date, _parse_time,
_safe_int, _safe_float, _safe_bool, _serialize_model, _serialize_date).

Import merges into the wedding named in the URL rather than replacing it, and
it only reads the sections listed in its model_map. TestKnownAsymmetry pins the
sections the export writes but the import ignores, so the gap is visible in the
test output instead of being discovered by someone whose ceremony details
vanished.
"""

import json
import pytest
from io import BytesIO
from datetime import datetime, timedelta

from models import (db, Wedding, WeddingAccess, Guest, Task, TipItem,
                    GuestGroup, Vendor, VendorNote, SpeechToast, InspirationIdea,
                    PhotoShot, Person, Ceremony, Reception, SeatingTable)


EXPORT = "/wedding/{wid}/export/full"
IMPORT = "/wedding/{wid}/import/full"


def upload(client, wedding_id, payload, filename="plan.json"):
    """POST a file to the import endpoint. `payload` may be dict, str or bytes."""
    if isinstance(payload, dict):
        body = json.dumps(payload).encode("utf-8")
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
    else:
        body = payload
    return client.post(
        IMPORT.format(wid=wedding_id),
        data={"file": (BytesIO(body), filename)},
        content_type="multipart/form-data",
        follow_redirects=True,
    )


@pytest.fixture
def empty_target(app, populated_wedding):
    """A second, empty wedding owned by the same user, to import into."""
    with app.app_context():
        wedding = Wedding(
            couple_names="Empty Target",
            wedding_date=datetime.utcnow() + timedelta(days=200),
            email="target@example.com",
        )
        db.session.add(wedding)
        db.session.flush()
        db.session.add(WeddingAccess(user_id=populated_wedding["user_id"],
                                     wedding_id=wedding.id, role="owner"))
        db.session.commit()
        target_id = wedding.id
    yield target_id


class TestExport:
    """The file has to be a real, complete, parseable export."""

    def test_export_is_json_and_offers_a_download(self, populated_client):
        client, populated = populated_client
        response = client.get(EXPORT.format(wid=populated["wedding_id"]))
        assert response.status_code == 200
        assert response.headers["Content-Type"] == "application/json"
        assert "attachment" in response.headers["Content-Disposition"]
        assert ".json" in response.headers["Content-Disposition"]

    def test_export_parses_and_is_versioned(self, populated_client):
        client, populated = populated_client
        data = json.loads(
            client.get(EXPORT.format(wid=populated["wedding_id"])).get_data(as_text=True)
        )
        assert data["export_version"] == "1.0"
        assert data["wedding"]["couple_names"] == "Populated Couple"

    def test_export_carries_the_children_it_claims_to(self, populated_client):
        client, populated = populated_client
        data = json.loads(
            client.get(EXPORT.format(wid=populated["wedding_id"])).get_data(as_text=True)
        )
        assert len(data["guests"]) == 12
        assert len(data["tasks"]) == 2
        assert len(data["tips"]) == 2
        assert len(data["vendors"]) == 1
        assert data["ceremony"] is not None
        assert data["reception"] is not None
        assert data["budget"] is not None
        assert len(data["budget"]["expenses"]) == 3

    def test_export_omits_the_wedding_id(self, populated_client):
        """The importer assigns its own; a stale id in the file is a trap."""
        client, populated = populated_client
        data = json.loads(
            client.get(EXPORT.format(wid=populated["wedding_id"])).get_data(as_text=True)
        )
        assert "id" not in data["wedding"]
        for guest in data["guests"]:
            assert "wedding_id" not in guest

    def test_dates_are_serialised_as_strings(self, populated_client):
        client, populated = populated_client
        data = json.loads(
            client.get(EXPORT.format(wid=populated["wedding_id"])).get_data(as_text=True)
        )
        dated = [t for t in data["tasks"] if t.get("due_date")]
        assert dated, "the fixture has dated tasks; the export dropped them"
        for task in dated:
            assert isinstance(task["due_date"], str)


class TestRoundTrip:
    """Export then import must not quietly lose or mangle anything."""

    def _round_trip(self, app, client, source_id, target_id):
        payload = client.get(EXPORT.format(wid=source_id)).get_data()
        response = upload(client, target_id, payload)
        assert response.status_code == 200
        return response

    def test_guests_survive_the_trip(self, app, populated_client, empty_target):
        client, populated = populated_client
        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            source = Guest.query.filter_by(
                wedding_id=populated["wedding_id"]).order_by(Guest.name).all()
            landed = Guest.query.filter_by(
                wedding_id=empty_target).order_by(Guest.name).all()
            assert len(landed) == len(source) == 12
            assert [g.name for g in landed] == [g.name for g in source]
            assert [g.rsvp_status for g in landed] == [g.rsvp_status for g in source]
            assert [g.meal_choice for g in landed] == [g.meal_choice for g in source]

    def test_a_task_keeps_its_due_date_and_done_flag(self, app, populated_client,
                                                     empty_target):
        client, populated = populated_client
        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            source = {t.title: t for t in Task.query.filter_by(
                wedding_id=populated["wedding_id"]).all()}
            landed = {t.title: t for t in Task.query.filter_by(
                wedding_id=empty_target).all()}
            assert set(landed) == set(source)
            for title, task in landed.items():
                assert task.due_date is not None, f"{title} lost its due date"
                assert task.due_date.date() == source[title].due_date.date()
                assert task.completed == source[title].completed

    def test_money_survives_as_a_number(self, app, populated_client, empty_target):
        client, populated = populated_client
        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            landed = {t.recipient: t for t in TipItem.query.filter_by(
                wedding_id=empty_target).all()}
            assert landed["DJ"].suggested_amount == 150.0
            assert landed["Officiant"].actual_amount == 100.0

    def test_booleans_survive_as_booleans(self, app, populated_client, empty_target):
        client, populated = populated_client
        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            group = GuestGroup.query.filter_by(wedding_id=empty_target).one()
            assert group.name == "College Friends"
            assert group.seat_together is True

    def test_a_vendor_brings_its_communication_log(self, app, populated_client,
                                                  empty_target):
        client, populated = populated_client
        with app.app_context():
            vendor = Vendor.query.filter_by(
                wedding_id=populated["wedding_id"]).one()
            note = VendorNote.query.filter_by(vendor_id=vendor.id).one()
            note.subject = "Confirmed the delivery window"
            db.session.commit()

        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            landed = Vendor.query.filter_by(wedding_id=empty_target).one()
            assert landed.business_name == "Acme Flowers"
            assert landed.total_cost == 2400.0
            notes = VendorNote.query.filter_by(vendor_id=landed.id).all()
            assert len(notes) == 1
            assert notes[0].subject == "Confirmed the delivery window"

    def test_importing_twice_merges_rather_than_replaces(self, app, populated_client,
                                                        empty_target):
        """Import is documented as a merge. Two imports means two copies."""
        client, populated = populated_client
        self._round_trip(app, client, populated["wedding_id"], empty_target)
        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            assert Guest.query.filter_by(wedding_id=empty_target).count() == 24

    def test_the_import_never_touches_the_source(self, app, populated_client,
                                                empty_target):
        client, populated = populated_client
        with app.app_context():
            before = Guest.query.filter_by(
                wedding_id=populated["wedding_id"]).count()

        self._round_trip(app, client, populated["wedding_id"], empty_target)

        with app.app_context():
            after = Guest.query.filter_by(
                wedding_id=populated["wedding_id"]).count()
        assert after == before


class TestZeroIsAValue:
    """A zero amount means "nothing", not "unknown"; it must survive."""

    def test_a_zero_amount_is_not_turned_into_null(self, app, populated_client,
                                                  empty_target):
        client, populated = populated_client
        with app.app_context():
            db.session.add(TipItem(wedding_id=populated["wedding_id"],
                                   recipient="Cousin who helped",
                                   suggested_amount=0.0, actual_amount=0.0))
            db.session.commit()

        payload = client.get(
            EXPORT.format(wid=populated["wedding_id"])).get_data()
        upload(client, empty_target, payload)

        with app.app_context():
            landed = TipItem.query.filter_by(
                wedding_id=empty_target, recipient="Cousin who helped").one()
            assert landed.suggested_amount == 0.0, (
                "a deliberate zero came back as unknown"
            )

    def test_a_zero_count_is_not_turned_into_null(self, app, populated_client,
                                                 empty_target):
        """duration_minutes has no column default, so this really does test the
        converter rather than the schema filling the gap back in."""
        client, populated = populated_client
        with app.app_context():
            db.session.add(SpeechToast(wedding_id=populated["wedding_id"],
                                       speaker_name="Brief Speaker",
                                       duration_minutes=0))
            db.session.commit()

        payload = client.get(
            EXPORT.format(wid=populated["wedding_id"])).get_data()
        upload(client, empty_target, payload)

        with app.app_context():
            landed = SpeechToast.query.filter_by(
                wedding_id=empty_target, speaker_name="Brief Speaker").one()
            assert landed.duration_minutes == 0


class TestBadUploads:
    """A malformed file must be refused, not half-applied."""

    def _guest_count(self, app, wedding_id):
        with app.app_context():
            return Guest.query.filter_by(wedding_id=wedding_id).count()

    def test_no_file_is_refused(self, app, populated_client, empty_target):
        client, _ = populated_client
        response = client.post(IMPORT.format(wid=empty_target),
                               data={}, content_type="multipart/form-data",
                               follow_redirects=True)
        assert "No file uploaded" in response.get_data(as_text=True)
        assert self._guest_count(app, empty_target) == 0

    def test_a_non_json_filename_is_refused(self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, {"export_version": "1.0"},
                          filename="plan.exe")
        assert "Please upload a JSON file" in response.get_data(as_text=True)
        assert self._guest_count(app, empty_target) == 0

    def test_malformed_json_is_refused(self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, '{"export_version": "1.0", ')
        assert "Invalid JSON file" in response.get_data(as_text=True)
        assert self._guest_count(app, empty_target) == 0

    def test_a_truncated_export_is_refused(self, app, populated_client, empty_target):
        client, populated = populated_client
        payload = client.get(EXPORT.format(wid=populated["wedding_id"])).get_data()
        response = upload(client, empty_target, payload[: len(payload) // 2])
        assert "Invalid JSON file" in response.get_data(as_text=True)
        assert self._guest_count(app, empty_target) == 0

    def test_json_without_a_version_is_refused(self, app, populated_client,
                                              empty_target):
        """Some other application's JSON must not be treated as a plan."""
        client, _ = populated_client
        response = upload(client, empty_target,
                          {"guests": [{"name": "Should not land"}]})
        assert "does not appear to be a valid" in response.get_data(as_text=True)
        assert self._guest_count(app, empty_target) == 0

    def test_undecodable_bytes_are_refused(self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, b"\xff\xfe\x00\x01not utf-8")
        assert "Invalid JSON file" in response.get_data(as_text=True)
        assert self._guest_count(app, empty_target) == 0

    def test_a_valid_file_with_no_recognised_sections_says_so(self, app,
                                                             populated_client,
                                                             empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, {"export_version": "1.0"})
        assert "No data was imported" in response.get_data(as_text=True)


class TestMalformedFileShapes:
    """A file of the wrong shape is refused or skipped section by section, never a 500.

    The import assumed the file was a JSON object whose sections were lists of
    objects. A file that was a bare number or string, a section that was a
    number, or a vendor communication log that wasn't a list of objects raised
    TypeError or AttributeError, which nothing caught.
    """

    SKIPPED = "These sections were not in the expected format and were skipped:"

    @pytest.mark.parametrize("payload", ["5", '"export_version"', "null", "[]", "true"])
    def test_a_file_that_is_not_a_json_object_is_refused(self, app, populated_client,
                                                        empty_target, payload):
        client, _ = populated_client
        response = upload(client, empty_target, payload)
        assert response.status_code == 200
        assert "does not appear to be a valid" in response.get_data(as_text=True)

    @pytest.mark.parametrize("bad_guests", [5, "Ann, Bob", {"name": "Ann"}, True])
    def test_a_section_that_is_not_a_list_is_skipped(self, app, populated_client,
                                                    empty_target, bad_guests):
        client, _ = populated_client
        response = upload(client, empty_target, {
            "export_version": "1.0",
            "guests": bad_guests,
            "tasks": [{"title": "Still lands", "due_date": "2027-05-01T00:00:00"}],
        })
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert f"{self.SKIPPED} guests." in body
        with app.app_context():
            assert Guest.query.filter_by(wedding_id=empty_target).count() == 0
            assert [t.title for t in Task.query.filter_by(wedding_id=empty_target)] == ["Still lands"]

    def test_vendors_and_ideas_sections_that_are_not_lists_are_skipped(
            self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, {
            "export_version": "1.0",
            "vendors": 5,
            "inspiration_ideas": {"title": "x"},
        })
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert f"{self.SKIPPED} vendors, inspiration ideas." in body
        assert "No data was imported" in body

    def test_a_communication_log_that_is_not_a_list_keeps_the_vendor(
            self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, {
            "export_version": "1.0",
            "vendors": [{"category": "florist", "business_name": "Petal Co",
                         "communication_log": 5}],
        })
        assert response.status_code == 200
        assert f"{self.SKIPPED} vendor communication log." in response.get_data(as_text=True)
        with app.app_context():
            vendor = Vendor.query.filter_by(wedding_id=empty_target).one()
            assert vendor.business_name == "Petal Co"
            assert VendorNote.query.filter_by(vendor_id=vendor.id).count() == 0

    def test_communication_log_entries_that_are_not_objects_are_skipped(
            self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, {
            "export_version": "1.0",
            "vendors": [{"category": "florist", "business_name": "Petal Co",
                         "communication_log": ["called them", 7,
                                               {"subject": "Quote", "content": "Sent"}]}],
        })
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert "2 rows could not be imported" in body
        assert "vendor notes" in body
        with app.app_context():
            vendor = Vendor.query.filter_by(wedding_id=empty_target).one()
            notes = VendorNote.query.filter_by(vendor_id=vendor.id).all()
            assert [n.subject for n in notes] == ["Quote"]


class TestRowsMissingRequiredFields:
    """A hand-edited or older file can drop a NOT NULL field; that row is
    skipped, the rest still import, and the user never sees a 500."""

    def test_task_without_due_date_is_skipped_not_a_500(self, app, populated_client,
                                                        empty_target):
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "tasks": [{"title": "No due date"},
                      {"title": "Has due date", "due_date": "2027-05-01T00:00:00"}],
            "guests": [{"name": "Valid Guest"}],
        }
        response = client.post(IMPORT.format(wid=empty_target),
                               data={"file": (BytesIO(json.dumps(payload).encode()), "p.json")},
                               content_type="multipart/form-data")
        assert response.status_code == 302
        body = client.get(response.headers["Location"]).get_data(as_text=True)
        assert ("1 row could not be imported because it was incomplete or not in "
                "the expected format (tasks).") in body
        with app.app_context():
            assert [t.title for t in Task.query.filter_by(wedding_id=empty_target)] == ["Has due date"]
            assert Guest.query.filter_by(wedding_id=empty_target).count() == 1

    def test_database_error_rolls_back_and_flashes_safely(self, app, populated_client,
                                                          empty_target, monkeypatch):
        from sqlalchemy.exc import IntegrityError
        client, _ = populated_client
        real_commit = db.session.commit

        def failing_commit():
            raise IntegrityError("INSERT secret-statement", {"p": "secret-param"}, Exception("x"))

        real_rollback = db.session.rollback
        rollbacks = []

        def spying_rollback():
            rollbacks.append(True)
            real_rollback()

        monkeypatch.setattr(db.session, "commit", failing_commit)
        monkeypatch.setattr(db.session, "rollback", spying_rollback)
        # The task is flushed mid-import (to map its id), so it is written to
        # the open transaction before the commit fails; only an explicit
        # rollback discards it inside the request.
        payload = {"export_version": "1.0",
                   "tasks": [{"id": 7, "title": "Should Not Land",
                              "due_date": "2027-05-01T00:00:00"}],
                   "guests": [{"name": "Should Not Land"}]}
        response = client.post(IMPORT.format(wid=empty_target),
                               data={"file": (BytesIO(json.dumps(payload).encode()), "p.json")},
                               content_type="multipart/form-data")
        monkeypatch.setattr(db.session, "commit", real_commit)
        monkeypatch.setattr(db.session, "rollback", real_rollback)
        assert rollbacks, "the import must roll back its own transaction on a database error"
        assert response.status_code == 302
        body = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "The import could not be completed" in body
        assert "secret" not in body
        with app.app_context():
            assert Guest.query.filter_by(wedding_id=empty_target).count() == 0
            assert Task.query.filter_by(wedding_id=empty_target).count() == 0


class TestImportCannotBeAimedElsewhere:
    """The file supplies content; the URL supplies the destination."""

    def test_ids_in_the_file_are_ignored(self, app, populated_client, empty_target):
        """A hand-edited file naming another wedding must not reach it."""
        client, populated = populated_client
        payload = {
            "export_version": "1.0",
            "guests": [{"name": "Injected", "wedding_id": populated["wedding_id"],
                        "id": 1}],
        }
        upload(client, empty_target, payload)

        with app.app_context():
            assert Guest.query.filter_by(wedding_id=empty_target,
                                         name="Injected").count() == 1
            assert Guest.query.filter_by(wedding_id=populated["wedding_id"],
                                         name="Injected").count() == 0

    def test_markup_in_an_imported_name_cannot_reach_the_page(self, app,
                                                             populated_client,
                                                             empty_target):
        """An import file is untrusted input: it arrives by email or off a USB
        stick, and nothing about it has been through the app's forms.

        sanitize_string only trims and truncates -- stripping markup is
        validate_text_field's job -- so the raw string does land in the column.
        What matters is that it cannot become markup again on the way out, which
        is Jinja's autoescaping. Assert the rendered page, not the column.
        """
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "guests": [{"name": "<script>alert(1)</script>Mallory"}],
        }
        upload(client, empty_target, payload)

        response = client.get(f"/wedding/{empty_target}/guests")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert "<script>alert(1)</script>" not in body
        assert "&lt;script&gt;" in body, (
            "the name should render escaped; if it is missing entirely, this "
            "test is no longer proving anything"
        )


class TestImportRestoresEverySection:
    """A couple who exports, reinstalls and imports gets the whole plan back.

    The import used to read guests, vendors and simple lists only, and dropped
    people, ceremony, reception, budget, honeymoon and more without a word.
    """

    @staticmethod
    def _plan(client, wedding_id):
        data = json.loads(client.get(EXPORT.format(wid=wedding_id)).get_data(as_text=True))
        for key in ("wedding", "exported_at"):
            data.pop(key)

        # Ids and access tokens are new in every copy; what they mean is not.
        def strip(value):
            if isinstance(value, dict):
                return {k: strip(v) for k, v in value.items()
                        if k != "id" and not k.endswith(("_id", "_token"))}
            return [strip(v) for v in value] if isinstance(value, list) else value
        return strip(data)

    def test_a_second_export_matches_the_first(self, app, populated_client, empty_target):
        client, populated = populated_client
        payload = client.get(EXPORT.format(wid=populated["wedding_id"])).get_data()
        body = upload(client, empty_target, payload).get_data(as_text=True)
        assert "could not be imported" not in body
        assert self._plan(client, empty_target) == self._plan(client, populated["wedding_id"])

    def test_links_follow_the_new_rows(self, app, populated_client, empty_target):
        client, _ = populated_client
        upload(client, empty_target, {
            "export_version": "1.0",
            "people": [{"id": 90, "name": "Ann"}],
            "reception": {"seating_tables": [{"id": 70, "table_number": "4", "capacity": 8}]},
            "guests": [{"name": "Seated", "table_id": 70, "person_id": 90},
                       {"name": "Stray", "table_id": 999}],
            "inventory_bins": [{"id": 50, "label": "Box A"}],
            "inventory_items": [{"name": "Candles", "bin_id": 50}],
            "tasks": [{"id": 1, "title": "Second", "due_date": "2027-01-01", "depends_on_id": 2},
                      {"id": 2, "title": "First", "due_date": "2027-01-01"}],
        })
        with app.app_context():
            wedding = db.session.get(Wedding, empty_target)
            guests = {g.name: g for g in wedding.guests}
            assert guests["Seated"].table_id == wedding.reception.seating_tables[0].id
            assert guests["Seated"].person_id == wedding.people[0].id
            assert guests["Stray"].table_id is None
            assert wedding.inventory_items[0].bin_id == wedding.inventory_bins[0].id
            tasks = {t.title: t for t in wedding.tasks}
            assert tasks["Second"].depends_on_id == tasks["First"].id

    def test_what_is_already_there_is_kept(self, app, populated_client, empty_target):
        client, _ = populated_client
        with app.app_context():
            wedding = db.session.get(Wedding, empty_target)
            wedding.phone = "555-0100"
            wedding.people.append(Person(name="Ann Lee", email="ann@example.com"))
            wedding.ceremony = Ceremony(venue_name="Town Hall")
            wedding.reception = Reception()
            db.session.flush()
            db.session.add(SeatingTable(reception_id=wedding.reception.id, table_number="1", capacity=8))
            db.session.commit()
        upload(client, empty_target, {
            "export_version": "1.0",
            "wedding": {"couple_names": "Someone Else", "phone": "555-9999",
                        "share_token": "stolen", "rsvp_message": "Join us"},
            "people": [{"id": 1, "name": "ann  lee", "email": "other@example.com", "phone": "555-0101"}],
            "ceremony": {"venue_name": "Church", "officiant_name": "Rev. Kim"},
            "reception": {"seating_tables": [{"id": 1, "table_number": "1", "capacity": 8}]},
        })
        with app.app_context():
            wedding = db.session.get(Wedding, empty_target)
            assert (wedding.couple_names, wedding.phone) == ("Empty Target", "555-0100")
            assert wedding.rsvp_message == "Join us"
            assert wedding.share_token != "stolen"
            assert [(p.name, p.email, p.phone) for p in wedding.people] == [
                ("Ann Lee", "ann@example.com", "555-0101")]
            assert (wedding.ceremony.venue_name, wedding.ceremony.officiant_name) == ("Town Hall", "Rev. Kim")
            assert sorted(t.table_number for t in wedding.reception.seating_tables) == ["1", "2"]

    def test_long_notes_are_not_cut(self, app, populated_client, empty_target):
        client, _ = populated_client
        notes = "x" * 3000
        upload(client, empty_target, {"export_version": "1.0",
                                      "tasks": [{"title": "T", "due_date": "2027-01-01", "description": notes}]})
        with app.app_context():
            assert Task.query.filter_by(wedding_id=empty_target).one().description == notes

    def test_script_links_and_huge_numbers_are_dropped(self, app, populated_client, empty_target):
        client, _ = populated_client
        response = upload(client, empty_target, {
            "export_version": "1.0",
            "vendors": [{"category": "florist", "business_name": "Petal", "website": " JavaScript:alert(1)"}],
            "registry_items": [{"item_name": "Pan", "quantity_requested": 10 ** 30}],
        })
        assert "Successfully imported" in response.get_data(as_text=True)
        with app.app_context():
            assert not Vendor.query.filter_by(wedding_id=empty_target).one().website

    @pytest.mark.parametrize("section", ["ceremony", "budget", "branding"])
    def test_a_section_of_the_wrong_shape_is_named(self, app, populated_client, empty_target, section):
        client, _ = populated_client
        response = upload(client, empty_target, {"export_version": "1.0", section: [1, 2]})
        assert response.status_code == 200
        assert f"skipped: {section}." in response.get_data(as_text=True)


class TestInspirationExportImport:
    """Ideas survive the trip, with their shot/vendor/task links remapped."""

    def _export(self, client, wedding_id):
        return json.loads(client.get(EXPORT.format(wid=wedding_id)).get_data(as_text=True))

    def test_export_includes_inspiration_ideas(self, populated_client):
        client, populated = populated_client
        data = self._export(client, populated["wedding_id"])
        ideas = {i["title"]: i for i in data["inspiration_ideas"]}
        assert set(ideas) == {"Grandparents portrait", "Wild meadow bouquet"}
        linked = ideas["Grandparents portrait"]
        assert linked["photo_shot_id"] == populated["shot_id"]
        assert linked["vendor_id"] == populated["vendor_id"]
        assert isinstance(linked["task_id"], int)
        assert "wedding_id" not in linked

    def test_export_includes_source_ids(self, populated_client):
        client, populated = populated_client
        data = self._export(client, populated["wedding_id"])
        for key in ("tasks", "photo_shots", "vendors"):
            assert data[key], f"the fixture has {key}"
            for entry in data[key]:
                assert isinstance(entry.get("id"), int), key
        assert data["guests"]
        for guest in data["guests"]:
            assert "id" not in guest

    def test_import_file_without_ids_clears_references(self, app, populated_client,
                                                       empty_target):
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "tasks": [{"title": "Book DJ", "due_date": "2027-05-01T00:00:00"}],
            "photo_shots": [{"description": "Grandparents"}],
            "vendors": [{"business_name": "Snap Studio", "category": "photographer"}],
            "inspiration_ideas": [{"title": "Linked idea", "area": "photography",
                                   "link_url": "https://pin.it/abc123",
                                   "task_id": 1, "photo_shot_id": 1, "vendor_id": 1}],
        }
        response = upload(client, empty_target, payload)
        assert response.status_code == 200
        with app.app_context():
            idea = InspirationIdea.query.filter_by(wedding_id=empty_target).one()
            assert idea.title == "Linked idea"
            assert idea.task_id is None
            assert idea.photo_shot_id is None
            assert idea.vendor_id is None

    def test_round_trip_remaps_references(self, app, populated_client, empty_target):
        client, populated = populated_client
        with app.app_context():
            source = db.session.get(InspirationIdea, populated["idea_ids"][0])
            expected = (source.photo_shot.description, source.vendor.business_name,
                        source.task.title)
        payload = client.get(EXPORT.format(wid=populated["wedding_id"])).get_data()
        response = upload(client, empty_target, payload)
        assert "inspiration ideas" in response.get_data(as_text=True)

        with app.app_context():
            ideas = InspirationIdea.query.filter_by(wedding_id=empty_target).all()
            assert len(ideas) == 2
            idea = next(i for i in ideas if i.title == "Grandparents portrait")
            assert idea.image_url == "https://i.pinimg.com/736x/aa/bb/cc.jpg"
            assert idea.link_url == "https://pin.it/abc123"
            assert idea.area == "photography"
            assert idea.photo_shot.wedding_id == empty_target
            assert idea.vendor.wedding_id == empty_target
            assert idea.task.wedding_id == empty_target
            assert (idea.photo_shot.description, idea.vendor.business_name,
                    idea.task.title) == expected
            bare = next(i for i in ideas if i.title == "Wild meadow bouquet")
            assert bare.photo_shot_id is None and bare.vendor_id is None

    def test_import_rejects_javascript_urls(self, app, populated_client, empty_target):
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "inspiration_ideas": [
                {"title": "Evil", "link_url": "javascript:alert(1)"},
                {"title": "Fine", "link_url": "https://example.com/fine", "area": ["x"],
                 "image_url": "http://example.com/not-https.jpg"},
            ],
        }
        response = upload(client, empty_target, payload)
        body = response.get_data(as_text=True)
        assert "1 idea could not be imported" in body
        with app.app_context():
            assert InspirationIdea.query.filter_by(title="Evil").count() == 0
            fine = InspirationIdea.query.filter_by(wedding_id=empty_target,
                                                   title="Fine").one()
            assert fine.image_url is None
            assert fine.area == "other"

    def test_import_old_file_without_key(self, app, populated_client, empty_target):
        client, populated = populated_client
        data = self._export(client, populated["wedding_id"])
        del data["inspiration_ideas"]
        for key in ("tasks", "photo_shots", "vendors"):
            for entry in data[key]:
                entry.pop("id", None)
        with app.app_context():
            before = InspirationIdea.query.count()
        response = upload(client, empty_target, data)
        assert "Successfully imported" in response.get_data(as_text=True)
        with app.app_context():
            assert InspirationIdea.query.count() == before
            assert Task.query.filter_by(wedding_id=empty_target).count() == 2
            assert PhotoShot.query.filter_by(wedding_id=empty_target).count() == 1
            assert Vendor.query.filter_by(wedding_id=empty_target).count() == 1

    def test_import_unmapped_reference_is_cleared(self, app, populated_client,
                                                  empty_target):
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "photo_shots": [{"id": 5, "description": "Rings"}],
            "inspiration_ideas": [{"title": "Ring shot", "link_url": "https://example.com/r",
                                   "photo_shot_id": 99999, "is_favorite": "true"}],
        }
        upload(client, empty_target, payload)
        with app.app_context():
            idea = InspirationIdea.query.filter_by(wedding_id=empty_target).one()
            assert idea.photo_shot_id is None
            assert idea.is_favorite is True

    def test_import_keeps_idea_timestamps(self, app, populated_client, empty_target):
        client, _ = populated_client
        with app.app_context():
            for title in ("Newer one", "Newer two"):
                db.session.add(InspirationIdea(wedding_id=empty_target, title=title,
                                               area="flowers", link_url="https://example.com/n"))
            db.session.commit()
        old = "2024-03-01T09:30:00"
        payload = {
            "export_version": "1.0",
            "inspiration_ideas": [
                {"title": "Old favourite", "area": "flowers", "link_url": "https://example.com/o",
                 "created_at": old, "updated_at": "2024-03-02T10:00:00.500000"},
                {"title": "Future dated", "area": "flowers", "link_url": "https://example.com/f",
                 "created_at": "2999-01-01T00:00:00"},
                {"title": "Garbage dated", "area": "flowers", "link_url": "https://example.com/g",
                 "created_at": "not a date", "updated_at": 12345},
            ],
        }
        before = datetime.utcnow() - timedelta(seconds=5)
        upload(client, empty_target, payload)
        with app.app_context():
            from app import _ideas_for_page
            ideas = {i.title: i for i in InspirationIdea.query.filter_by(wedding_id=empty_target)}
            assert ideas["Old favourite"].created_at == datetime(2024, 3, 1, 9, 30)
            assert ideas["Old favourite"].updated_at == datetime(2024, 3, 2, 10, 0, 0, 500000)
            for title in ("Future dated", "Garbage dated"):
                assert before <= ideas[title].created_at <= datetime.utcnow(), title
                assert ideas[title].updated_at is not None
            wedding = db.session.get(Wedding, empty_target)
            shown, total = _ideas_for_page(wedding, "flowers_view")
            assert total == 5
            assert shown[-1].title == "Old favourite"
            assert {i.title for i in shown[:2]} <= {"Newer one", "Newer two", "Future dated",
                                                   "Garbage dated"}

    def test_import_skips_idea_with_non_string_title(self, app, populated_client, empty_target):
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "inspiration_ideas": [
                {"title": ["list"], "link_url": "https://example.com/a"},
                {"title": 42, "link_url": "https://example.com/b"},
                {"title": "Kept", "link_url": "https://example.com/c"},
            ],
        }
        body = upload(client, empty_target, payload).get_data(as_text=True)
        assert "2 ideas could not be imported" in body
        with app.app_context():
            titles = [i.title for i in InspirationIdea.query.filter_by(wedding_id=empty_target)]
            assert titles == ["Kept"]

    def test_import_replaces_control_characters_in_idea_titles(self, app, populated_client,
                                                               empty_target):
        """The idea form refuses control characters in a title. An import
        replaces each run of them with a space instead, so the idea can still
        be edited without touching its title."""
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "inspiration_ideas": [
                {"title": "Lace\tveil\r\nback", "link_url": "https://example.com/a",
                 "area": "attire"},
                {"title": "\x00Gold\x7farch\x1b", "link_url": "https://example.com/b"},
                {"title": "\x01\x02 \x03", "link_url": "https://example.com/c"},
            ],
        }
        body = upload(client, empty_target, payload).get_data(as_text=True)
        assert "1 idea could not be imported" in body
        with app.app_context():
            ideas = {i.title: i for i in InspirationIdea.query.filter_by(wedding_id=empty_target)}
            assert set(ideas) == {"Lace veil back", "Gold arch"}
            idea_id = ideas["Lace veil back"].id
        resp = client.post(f"/wedding/{empty_target}/inspiration/{idea_id}/edit", data={
            "title": "Lace veil back", "link_url": "https://example.com/a",
            "area": "attire", "notes": "Edited after import",
        })
        assert resp.status_code == 302
        with app.app_context():
            idea = db.session.get(InspirationIdea, idea_id)
            assert idea.notes == "Edited after import"

    def test_import_cleans_control_characters_before_the_length_limit(
            self, app, populated_client, empty_target):
        client, _ = populated_client
        payload = {
            "export_version": "1.0",
            "inspiration_ideas": [
                {"title": "A" * 100 + "\x00" * 50 + "B" * 150, "link_url": "https://example.com/a"},
            ],
        }
        upload(client, empty_target, payload)
        with app.app_context():
            idea = InspirationIdea.query.filter_by(wedding_id=empty_target).one()
            assert idea.title == "A" * 100 + " " + "B" * 99
