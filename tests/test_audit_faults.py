"""Regression tests for the faults found by the line-by-line check of 2.10.0.

Each class names the action a couple takes and what used to go wrong with it.
"""

import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import pytest

from flask import g

import app as app_module
from models import (BridalPartyMember, Budget, BudgetExpense,
                    CustomRsvpAnswer, CustomRsvpQuestion, DayOfContact, Gift, Guest, InventoryBin,
                    InventoryItem, Invitation, PackingItem, Person, Reception, RegistryItem, SeatingTable, Song, Task,
                    Vendor, Wedding, db)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def bare(auth_client):
    """A signed-in owner whose wedding has none of the setup sections yet."""
    client, seed = auth_client
    wid = seed["wedding_id"]
    wedding = db.session.get(Wedding, wid)
    assert not (wedding.ceremony or wedding.reception or wedding.budget or wedding.honeymoon)
    return client, wid


def get(model, entity_id):
    db.session.expire_all()
    return db.session.get(model, entity_id)


def one(model, **filters):
    db.session.expire_all()
    return model.query.filter_by(**filters).one()


class TestSectionsMissingBeforeSetupIsFinished:
    @pytest.mark.parametrize("path, form", [
        ("onboarding/ceremony/customize", {"venue_name": "Hall"}),
        ("onboarding/reception/customize", {"venue_name": "Hall"}),
        ("onboarding/budget/start", {"custom_budget": "9000"}),
        ("ceremony/edit", {"venue_name": "Hall"}),
        ("ceremony/timeline/add", {"item_name": "Vows", "order": "1"}),
        ("ceremony/reading/add", {"title": "Sonnet 116"}),
        ("reception/edit", {"venue_name": "Hall"}),
        ("reception/timeline/add", {"item_name": "Toast", "order": "1"}),
        ("reception/menu/add", {"name": "Soup", "course": "starter"}),
        ("honeymoon/packing/add", {"item_name": "Hat"}),
        ("seating-chart/table/add", {"capacity": "8"}),
    ])
    def test_saving_creates_the_section(self, bare, path, form):
        client, wid = bare
        response = client.post(f"/wedding/{wid}/{path}", data=form)
        assert response.status_code == 302
        wedding = get(Wedding, wid)
        assert wedding.ceremony or wedding.reception or wedding.budget or wedding.honeymoon


class TestBudgetWizard:
    def test_choosing_a_tier_keeps_the_couples_own_lines(self, bare):
        client, wid = bare
        url = f"/wedding/{wid}/onboarding/budget/start"
        client.post(url, data={"template_key": "budget_15k"})
        budget = one(Budget, wedding_id=wid)
        db.session.add(BudgetExpense(budget_id=budget.id, category="Venue", item_name="Barn", estimated_cost=4000))
        edited = BudgetExpense.query.filter_by(budget_id=budget.id, category="Catering").one()
        edited.paid_amount = 500
        db.session.commit()

        client.post(url, data={"template_key": "budget_30k"})
        budget = one(Budget, wedding_id=wid)
        assert budget.total_budget == 30000
        assert [e.item_name for e in budget.expenses].count("Barn") == 1
        assert any(e.paid_amount == 500 for e in budget.expenses)
        # The untouched $15,000 suggestions are gone, not doubled up.
        assert len([e for e in budget.expenses if e.category == "Venue"]) == 2


class TestBudgetTemplatesAndLimits:
    def test_each_button_on_the_page_works(self, bare):
        client, wid = bare
        client.post(f"/wedding/{wid}/budget/update", data={"total_budget": "1"})
        client.post(f"/wedding/{wid}/budget/expense/add",
                    data={"category": "flowers", "item_name": "Bouquets", "estimated_cost": "99999"})
        page = client.get(f"/wedding/{wid}/budget").get_data(as_text=True)
        fields = re.findall(r'name="(template\w*)" value="(\w+)"', page)
        assert [value for _, value in fields] == ["small", "medium", "large"]
        for name, value in fields:
            body = client.post(f"/wedding/{wid}/budget/apply-template", data={name: value},
                               follow_redirects=True).get_data(as_text=True)
            assert "applied!" in body
        budget = one(Budget, wedding_id=wid)
        assert budget.total_budget == 50000
        categories = [limit.category for limit in budget.category_limits]
        assert len(categories) == len({app_module.budget_category_key(c) for c in categories})

    def test_spending_counts_against_a_template_limit(self, bare):
        """'flowers' from the form and 'Flowers' from a template are one category."""
        client, wid = bare
        client.post(f"/wedding/{wid}/budget/apply-template", data={"template_name": "small"})
        client.post(f"/wedding/{wid}/budget/expense/add",
                    data={"category": "flowers", "item_name": "Bouquets", "estimated_cost": "4321"})
        page = client.get(f"/wedding/{wid}/budget").get_data(as_text=True)
        limits = page[page.index("Flowers</"):] if "Flowers</" in page else page
        assert "4,321" in limits


class TestEditFormsKeepWhatTheyShow:
    def test_an_imported_category_survives_an_unrelated_edit(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        expense = BudgetExpense.query.filter_by(category="Venue").first()
        page = client.get(f"/wedding/{wid}/budget/expense/{expense.id}/edit").get_data(as_text=True)
        assert '<option value="Venue" selected>' in page
        page = client.get(f"/wedding/{wid}/vendors/{populated['vendor_id']}/edit").get_data(as_text=True)
        assert '<option value="Florist" selected>' in page

    def test_a_task_keeps_its_assignee(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        task = Task.query.filter_by(wedding_id=wid).first()
        task.assigned_to = "Sam"
        db.session.commit()
        url = f"/wedding/{wid}/tasks/{task.id}/edit"
        assert 'name="assigned_to" value="Sam"' in client.get(url).get_data(as_text=True)
        client.post(url, data={"title": "T", "due_date": "2027-01-01"})
        assert get(Task, task.id).assigned_to == "Sam"

    def test_a_new_due_date_gets_a_new_reminder(self, populated_client):
        client, populated = populated_client
        wid = populated["wedding_id"]
        task = Task.query.filter_by(wedding_id=wid).first()
        task.reminder_sent = True
        db.session.commit()
        same = task.due_date.strftime("%Y-%m-%d")
        url = f"/wedding/{wid}/tasks/{task.id}/edit"
        client.post(url, data={"title": "T", "due_date": same})
        assert get(Task, task.id).reminder_sent is True
        client.post(url, data={"title": "T", "due_date": "2031-01-01"})
        assert get(Task, task.id).reminder_sent is False

    def test_a_date_can_be_cleared_and_a_missing_field_changes_nothing(self, populated_client):
        client, populated = populated_client
        vendor = get(Vendor, populated["vendor_id"])
        vendor.service_date = datetime(2027, 6, 1).date()
        vendor.final_payment_date = datetime(2027, 5, 1).date()
        db.session.commit()
        url = f"/wedding/{populated['wedding_id']}/vendors/{vendor.id}/edit"
        form = {"category": "Florist", "business_name": "Acme"}
        client.post(url, data={**form, "service_date": "", "final_payment_date": "nonsense"})
        vendor = get(Vendor, populated["vendor_id"])
        assert vendor.service_date is None
        assert vendor.final_payment_date == datetime(2027, 5, 1).date()
        vendor.service_date = datetime(2027, 6, 1).date()
        db.session.commit()
        client.post(url, data=form)
        assert get(Vendor, populated["vendor_id"]).service_date is not None

    def test_adding_a_vendor_keeps_its_website(self, bare):
        client, wid = bare
        client.post(f"/wedding/{wid}/vendors/add",
                    data={"category": "florist", "business_name": "Petal", "website": "https://petal.example"})
        assert one(Vendor, wedding_id=wid).website == "https://petal.example"


class TestGuestEmailResults:
    @pytest.fixture
    def guests(self, populated_client, monkeypatch):
        client, populated = populated_client
        monkeypatch.setenv("SMTP_USER", "x")
        monkeypatch.setenv("SMTP_PASSWORD", "x")
        for guest in Guest.query.all():
            guest.email = f"g{guest.id}@example.com"
            guest.rsvp_status = "accepted"
        db.session.commit()
        return client, populated["wedding_id"], populated["guest_ids"]

    def test_a_failed_email_is_reported_as_failed(self, guests, monkeypatch):
        client, wid, ids = guests
        monkeypatch.setattr(app_module, "send_guest_email", lambda *a, **k: False)
        body = client.post(f"/wedding/{wid}/guests/{ids[0]}/send-email", data={"email_type": "checkin"},
                           follow_redirects=True).get_data(as_text=True)
        assert "could not be sent" in body
        assert "Email sent to" not in body

    def test_a_dead_mail_server_is_not_tried_for_every_guest(self, guests, monkeypatch):
        client, wid, ids = guests
        calls = []
        monkeypatch.setattr(app_module, "send_guest_email", lambda *a, **k: calls.append(1) and False)
        body = client.post(f"/wedding/{wid}/guests/send-day-of-emails", data={"message": "Hi"},
                           follow_redirects=True).get_data(as_text=True)
        assert len(calls) == app_module.MAX_EMAIL_FAILURES_IN_A_ROW
        assert f"0 of {len(ids)} guests" in body

    def test_one_bad_address_does_not_stop_the_rest(self, guests, monkeypatch):
        client, wid, ids = guests
        results = iter([True, False] + [True] * len(ids))
        monkeypatch.setattr(app_module, "send_guest_email", lambda *a, **k: next(results))
        body = client.post(f"/wedding/{wid}/guests/send-day-of-emails", data={"message": "Hi"},
                           follow_redirects=True).get_data(as_text=True)
        assert f"{len(ids) - 1} of {len(ids)} guests; 1 not sent" in body


class TestWeddingParty:
    def test_every_member_is_listed(self, bare):
        client, wid = bare
        db.session.add_all([
            Person(wedding_id=wid, name="Ann", display_order=1),
            Person(wedding_id=wid, name="Ben", side_label="Groom", display_order=2),
            *[BridalPartyMember(wedding_id=wid, name=f"Member {i}", side=side, processional_order=order)
              for i, (side, order) in enumerate(
                  [("Ann's side", 2), ("Groom", None), ("Both", 1), (None, 3), ("Old label", None)])],
        ])
        db.session.commit()
        page = client.get(f"/wedding/{wid}/bridal-party").get_data(as_text=True)
        # Each once, by side: Ann, Ben, both, then sides nobody has any more.
        assert re.findall(r"<h3>(Member \d)</h3>", page) == ["Member 0", "Member 1", "Member 2", "Member 3", "Member 4"]


class TestDownloadsWithAnyName:
    @pytest.mark.parametrize("name", ["Михаил & 愛", 'Ann "A" Lee', "Zoë\r\nX-Bad: 1", "a/b"])
    def test_the_filename_is_a_valid_header(self, app, name):
        with app.test_request_context():
            response = app_module.make_response("x")
            app_module.set_download_filename(response, f"plan_{name}.json")
        value = response.headers["Content-Disposition"]
        value.encode("latin-1")
        assert value.startswith("attachment")
        assert "\n" not in value and "/" not in value.replace("UTF-8''", "")

    def test_exporting_a_non_latin_wedding(self, bare):
        client, wid = bare
        get(Wedding, wid).couple_names = "Михаил & 愛"
        db.session.commit()
        response = client.get(f"/wedding/{wid}/export/full")
        response.headers["Content-Disposition"].encode("latin-1")
        assert "filename*=UTF-8''" in response.headers["Content-Disposition"]


class TestMilestonesAndImports:
    @pytest.mark.parametrize("start, months, expected", [
        (datetime(2027, 3, 31), 1, datetime(2027, 2, 28)),
        (datetime(2028, 3, 31), 1, datetime(2028, 2, 29)),
        (datetime(2027, 1, 15), 1, datetime(2026, 12, 15)),
        (datetime(2027, 12, 1), 12, datetime(2026, 12, 1)),
    ])
    def test_months_are_subtracted_like_a_calendar(self, start, months, expected):
        assert app_module.subtract_months(start, months) == expected

    def test_generating_milestones(self, bare):
        client, wid = bare
        rule = next(r for r in app_module.app.url_map.iter_rules() if r.endpoint == "generate_milestones")
        response = client.post(rule.rule.replace("<int:wedding_id>", str(wid)))
        assert response.status_code == 302
        assert Task.query.filter_by(wedding_id=wid, is_milestone=True).count() > 0

    def test_vendors_become_day_of_contacts(self, bare):
        client, wid = bare
        db.session.add(Vendor(wedding_id=wid, category="hair_makeup", business_name="Glow",
                              contact_name="Kim", phone="555-0100"))
        db.session.commit()
        rule = next(r for r in app_module.app.url_map.iter_rules() if r.endpoint == "day_of_contacts_import_vendors")
        assert client.post(rule.rule.replace("<int:wedding_id>", str(wid))).status_code == 302
        assert one(DayOfContact, wedding_id=wid).role == "Hair Makeup"

    def test_uneven_csv_rows(self, bare):
        client, wid = bare
        content = b"Name,Email,Phone\nAnn\nBen,ben@example.com,555,extra,cells\n"
        response = client.post(f"/wedding/{wid}/import/guests",
                               data={"file": (BytesIO(content), "g.csv")}, content_type="multipart/form-data")
        assert response.status_code == 302
        assert {g.name: g.email for g in Guest.query.filter_by(wedding_id=wid)} == {
            "Ann": None, "Ben": "ben@example.com"}


class TestCustomRsvpAnswers:
    @pytest.fixture
    def answered(self, populated_client):
        client, populated = populated_client
        answer = CustomRsvpAnswer.query.first()
        answer.answer_text = "=HYPERLINK(Bus)"
        answer.guest.rsvp_notes = "So happy for you"
        db.session.commit()
        return client, populated["wedding_id"], answer.guest_id, answer.question.question_text

    def test_the_couple_can_read_them(self, answered):
        client, wid, guest_id, question = answered
        page = client.get(f"/wedding/{wid}/custom-rsvp-questions").get_data(as_text=True)
        assert "HYPERLINK(Bus)" in page
        page = client.get(f"/wedding/{wid}/guests/{guest_id}/edit").get_data(as_text=True)
        assert "HYPERLINK(Bus)" in page and "So happy for you" in page

    def test_the_guest_csv_has_them_and_they_cannot_run(self, answered):
        client, wid, _, question = answered
        body = client.get(f"/wedding/{wid}/export/guests").get_data(as_text=True)
        assert question in body.splitlines()[0]
        assert "'=HYPERLINK(Bus)" in body


class TestSmallPages:
    def test_the_honeymoon_page_lists_packing_items(self, populated_client):
        client, populated = populated_client
        page = client.get(f"/wedding/{populated['wedding_id']}/honeymoon").get_data(as_text=True)
        assert PackingItem.query.first().item_name in page
        assert "No packing items added yet" not in page

    def test_the_stationery_checklist_ticks_added_items(self, bare):
        client, wid = bare
        assert set(app_module.STATIONERY_ITEM_TYPES) == {name for name, _ in app_module.STATIONERY_CHECKLIST}
        db.session.add(Invitation(wedding_id=wid, item_type="save_the_date"))
        db.session.commit()
        rule = next(r for r in app_module.app.url_map.iter_rules() if r.endpoint == "stationery_checklist")
        page = client.get(rule.rule.replace("<int:wedding_id>", str(wid))).get_data(as_text=True)
        assert page.count('status-done">') == 1

    def test_the_personal_timeline_shows_hair_and_makeup(self, app, populated_client):
        source = app.jinja_env.loader.get_source(app.jinja_env, "print/personal_timeline.html")[0]
        assert "hair_makeup_appts" not in source

    def test_seating_scripts_send_the_csrf_token(self, app):
        source = app.jinja_env.loader.get_source(app.jinja_env, "seating/chart.html")[0]
        posts = re.findall(r"method: 'POST',\s+headers: (.+)", source)
        assert posts and all("X-CSRF-Token" in headers for headers in posts)


class TestRowsTheListsLeftOut:
    def test_songs_and_gifts_with_unusual_groups_are_listed(self, bare):
        client, wid = bare
        db.session.add_all([
            Song(wedding_id=wid, title="Imported song", moment="Grand entrance"),
            Song(wedding_id=wid, title="Loose song"),
            Song(wedding_id=wid, title="Plain song", moment="other"),
            Gift(wedding_id=wid, from_name="Aunt Bo", event="Brunch"),
        ])
        db.session.commit()
        page = client.get(f"/wedding/{wid}/music").get_data(as_text=True)
        assert [page.count(t) for t in ("Imported song", "Loose song", "Plain song")] == [1, 1, 1]
        assert "Aunt Bo" in client.get(f"/wedding/{wid}/gifts").get_data(as_text=True)

    def test_a_partly_bought_item_stays_on_the_embedded_registry(self, bare):
        client, wid = bare
        wedding = get(Wedding, wid)
        wedding.embed_enabled, wedding.embed_token = True, "tok"
        db.session.add_all([
            RegistryItem(wedding_id=wid, item_name="Plates", quantity_requested=8, quantity_purchased=3),
            RegistryItem(wedding_id=wid, item_name="Kettle", quantity_requested=1, quantity_purchased=1),
        ])
        db.session.commit()
        page = client.get("/embed/tok/registry").get_data(as_text=True)
        assert "Plates" in page and "Kettle" not in page


class TestFraming:
    @pytest.fixture
    def embedded(self, populated_client):
        client, populated = populated_client
        wedding = get(Wedding, populated["wedding_id"])
        wedding.embed_enabled, wedding.embed_token = True, "embed-token"
        wedding.rsvp_enabled, wedding.rsvp_token = True, "rsvp-token"
        db.session.commit()
        return client, wedding

    def _framable(self, client, url):
        g.pop("allow_framing", None)  # the test's app context shares g between requests
        response = client.get(url)
        assert response.status_code == 200
        policy = response.headers["Content-Security-Policy"]
        assert ("X-Frame-Options" in response.headers) == ("frame-ancestors 'none'" in policy)
        return "X-Frame-Options" not in response.headers

    def test_only_the_embed_pages_may_be_framed(self, app, embedded):
        client, wedding = embedded
        embeds = [r.rule.replace("<token>", "embed-token") for r in app.url_map.iter_rules()
                  if r.endpoint.startswith("embed_") and "<token>" in r.rule]
        assert embeds
        for url in [*embeds, "/rsvp/rsvp-token"]:
            assert self._framable(client, url), url
        for url in ["/settings", f"/wedding/{wedding.id}/guests"]:
            assert not self._framable(client, url), url

    def test_the_rsvp_page_is_protected_when_embedding_is_off(self, embedded):
        client, wedding = embedded
        wedding.embed_enabled = False
        db.session.commit()
        assert not self._framable(client, "/rsvp/rsvp-token")


class TestRsvpNames:
    @pytest.fixture
    def portal(self, bare):
        client, wid = bare
        wedding = get(Wedding, wid)
        wedding.rsvp_enabled, wedding.rsvp_token = True, "tok"
        db.session.add(Guest(wedding_id=wid, name="Zoë  O'Neil"))
        db.session.commit()
        return client, wid

    def test_case_and_spaces_do_not_make_a_second_guest(self, portal):
        client, wid = portal
        client.post("/rsvp/tok/submit", data={"guest_name": " zoË o'neil", "rsvp_status": "accepted"})
        assert one(Guest, wedding_id=wid).rsvp_status == "accepted"

    def test_an_exact_match_wins(self, portal):
        client, wid = portal
        db.session.add_all([Guest(wedding_id=wid, name="ann lee"), Guest(wedding_id=wid, name="Ann Lee")])
        db.session.commit()
        assert app_module.find_guest_by_name(get(Wedding, wid), "Ann Lee").name == "Ann Lee"

    def test_deadline_and_message_can_be_changed_and_cleared(self, portal):
        client, wid = portal
        url = f"/wedding/{wid}/rsvp/settings"
        client.post(url, data={"rsvp_deadline": "2027-05-01", "rsvp_message": "Hi"})
        wedding = get(Wedding, wid)
        assert (str(wedding.rsvp_deadline), wedding.rsvp_message) == ("2027-05-01", "Hi")
        page = client.get(f"/wedding/{wid}/guests").get_data(as_text=True)
        assert 'value="2027-05-01"' in page
        client.post(url, data={"rsvp_deadline": "", "rsvp_message": ""})
        wedding = get(Wedding, wid)
        assert (wedding.rsvp_deadline, wedding.rsvp_message) == (None, None)
        assert wedding.rsvp_enabled and wedding.rsvp_token == "tok"

    def test_only_the_owner_may_change_them(self, client, roles):
        with client.session_transaction() as sess:
            sess["user_id"] = roles["planner_id"]
        response = client.post(f"/wedding/{roles['wedding_id']}/rsvp/settings", data={"rsvp_message": "x"})
        assert response.status_code == 403


class TestCalendarExport:
    def test_the_file_follows_the_standard(self, bare):
        client, wid = bare
        wedding = get(Wedding, wid)
        wedding.wedding_date = datetime(2027, 6, 30)
        db.session.add(Task(wedding_id=wid, title="Pay; florist, " + "愛" * 40, description="a\r\nEND:VCALENDAR",
                            due_date=datetime(2027, 1, 31)))
        db.session.commit()
        raw = client.get(f"/wedding/{wid}/calendar/export.ics").get_data()
        assert raw.endswith(b"END:VCALENDAR\r\n")
        assert all(len(line) <= 75 for line in raw.split(b"\r\n"))
        text = raw.decode().replace("\r\n ", "")
        lines = text.split("\r\n")
        assert lines.count("END:VCALENDAR") == 1
        assert "DTSTART;VALUE=DATE:20270630" in lines and "DTEND;VALUE=DATE:20270701" in lines
        assert "SUMMARY:Pay\\; florist\\, " + "愛" * 40 in lines
        assert "DESCRIPTION:a\\nEND:VCALENDAR" in lines
        uids = [line for line in lines if line.startswith("UID:")]
        assert len(uids) == len(set(uids)) == 2
        assert sum(line.startswith("DTSTAMP:") for line in lines) == 2


class TestSeatingNumbersAndOwnership:
    def test_a_deleted_table_number_is_not_given_out_twice(self, bare):
        client, wid = bare
        for _ in range(3):
            client.post(f"/wedding/{wid}/seating-chart/table/add", data={"capacity": "8"})
        reception = one(Reception, wedding_id=wid)
        db.session.delete(SeatingTable.query.filter_by(table_number="1").one())
        db.session.commit()
        client.post(f"/wedding/{wid}/seating-chart/table/add", data={"capacity": "8"})
        db.session.expire_all()
        assert sorted(t.table_number for t in reception.seating_tables) == ["2", "3", "4"]

    def test_rows_of_another_wedding_cannot_be_linked(self, bare):
        client, wid = bare
        other = Wedding(couple_names="Other", wedding_date=datetime.utcnow() + timedelta(days=9), email="o@example.com")
        db.session.add(other)
        db.session.flush()
        foreign_bin = InventoryBin(wedding_id=other.id, label="Private")
        item = InventoryItem(wedding_id=wid, name="Candles")
        db.session.add_all([foreign_bin, item])
        db.session.commit()
        client.post(f"/wedding/{wid}/inventory/add", data={"name": "Vases", "bin_id": foreign_bin.id})
        assert one(InventoryItem, name="Vases").bin_id is None
        rule = next(r for r in app_module.app.url_map.iter_rules() if r.endpoint == "inventory_bin_assign")
        url = rule.rule.replace("<int:wedding_id>", str(wid)).replace("<int:bin_id>", str(foreign_bin.id))
        assert client.post(url, data={"item_ids": item.id}).status_code in (403, 404)
        assert get(InventoryItem, item.id).bin_id is None


class TestErrorPage:
    def test_a_database_error_still_gets_the_error_page(self, app, bare, monkeypatch):
        """The page reads the user's theme, which failed until the session was rolled back."""
        client, wid = bare
        monkeypatch.setitem(app.config, "PROPAGATE_EXCEPTIONS", False)

        def broken_save(*args, **kwargs):
            db.session.add(Task(wedding_id=wid))  # no title: the flush fails
            db.session.flush()

        monkeypatch.setitem(app.view_functions, "tasks_view", broken_save)
        response = client.get(f"/wedding/{wid}/tasks")
        assert response.status_code == 500
        assert "</html>" in response.get_data(as_text=True)


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
class TestBackupScript:
    @pytest.fixture
    def install(self, tmp_path):
        home = tmp_path / "app"
        (home / "scripts").mkdir(parents=True)
        (home / "instance").mkdir()
        shutil.copy(ROOT / "scripts" / "backup.sh", home / "scripts")
        self._write(home, "original")
        return home

    @staticmethod
    def _write(home, value):
        path = home / "instance" / "wedding_organizer.db"
        path.unlink(missing_ok=True)
        with sqlite3.connect(path) as connection:
            connection.execute("create table t (v)")
            connection.execute("insert into t values (?)", (value,))
        connection.close()

    @staticmethod
    def _read(home):
        connection = sqlite3.connect(home / "instance" / "wedding_organizer.db")
        try:
            return connection.execute("select v from t").fetchone()[0]
        finally:
            connection.close()

    @staticmethod
    def _run(home, *args, cwd="/"):
        return subprocess.run(["bash", str(home / "scripts" / "backup.sh"), *args],
                              cwd=cwd, capture_output=True, text=True, timeout=30)

    def test_it_works_from_any_folder_as_cron_runs_it(self, install, tmp_path):
        assert self._run(install).returncode == 0
        assert len(list((install / "backups").iterdir())) == 1
        assert self._run(install, "mine", cwd=tmp_path).returncode == 0
        assert len(list((tmp_path / "mine").iterdir())) == 1

    def test_restoring_latest_twice_does_not_undo_the_restore(self, install):
        self._run(install)
        self._write(install, "broken")
        for _ in range(2):
            assert self._run(install, "--restore", "latest").returncode == 0
            assert self._read(install) == "original"

    def test_no_backups_is_explained(self, install):
        result = self._run(install, "--restore")
        assert result.returncode == 1
        assert "No backups found" in result.stdout + result.stderr

    def test_only_the_newest_thirty_are_kept_and_safety_copies_do_not_count(self, install):
        backups = install / "backups"
        backups.mkdir()
        for i in range(32):
            (backups / f"wedding_organizer_202001{i:02d}_000000.db").write_text("x")
        safety = backups / "wedding_organizer_pre_restore_20190101_000000.db"
        safety.write_text("x")
        assert self._run(install).returncode == 0
        kept = sorted(p.name for p in backups.iterdir() if "pre_restore" not in p.name)
        assert len(kept) == 30
        assert kept[0] == "wedding_organizer_20200103_000000.db"
        assert safety.exists()

    def test_restoring_the_oldest_safety_copy_does_not_delete_it(self, install):
        backups = install / "backups"
        backups.mkdir()
        source = backups / "wedding_organizer_pre_restore_20200101_000000.db"
        shutil.copy(install / "instance" / "wedding_organizer.db", source)
        for i in range(2, 31):
            (backups / f"wedding_organizer_pre_restore_202001{i:02d}_000000.db").write_text("x")
        self._write(install, "broken")
        result = self._run(install, "--restore", f"backups/{source.name}", cwd=install)
        assert result.returncode == 0, result.stdout + result.stderr
        assert self._read(install) == "original"
        assert source.exists()
