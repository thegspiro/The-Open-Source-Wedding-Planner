"""Task dependency links stay inside their wedding and never outlive their target.

No form sets ``Task.depends_on_id`` today, but the Tasks page already renders
"Depends on: <title>" for any task that has one. Two gaps would turn a future
dependency feature into a leak:

* The bulk deletes in ``ceremony_idea_remove`` and ``clear_milestones`` use
  ``Query.delete()``, which bypasses the ORM, so a dependent task's link is not
  cleared. SQLite foreign-key checks are off, so the database keeps the stale
  id, and SQLite can hand that id to the next task created -- possibly in
  another wedding.
* The page followed the link without checking that the target belongs to the
  same wedding.

These tests plant links directly, the way a future feature or a hand-edited
database would.
"""

from datetime import datetime, timedelta

from models import db, Task, TraditionalElement, WeddingElement


def _login(client, user_id):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id


def _task(wedding_id, title, **kwargs):
    task = Task(wedding_id=wedding_id, title=title,
                due_date=datetime.utcnow() + timedelta(days=30), **kwargs)
    db.session.add(task)
    db.session.flush()
    return task


class TestBulkDeletesClearDependencyLinks:
    def test_clearing_milestones_clears_links_to_them(self, app, client, two_tenants):
        wid = two_tenants["victim_wedding_id"]
        with app.app_context():
            milestone = _task(wid, "Book the venue", is_milestone=True)
            dependent = _task(wid, "Send save-the-dates", depends_on_id=milestone.id)
            dependent_id = dependent.id
            db.session.commit()

        _login(client, two_tenants["victim_id"])
        resp = client.post(f"/wedding/{wid}/milestones/clear")
        assert resp.status_code == 302

        with app.app_context():
            survivor = db.session.get(Task, dependent_id)
            assert survivor is not None
            assert survivor.depends_on_id is None

    def test_removing_ceremony_element_tasks_clears_links_to_them(self, app, client, two_tenants):
        wid = two_tenants["victim_wedding_id"]
        with app.app_context():
            element = TraditionalElement(category="ceremony", name="Unity Candle")
            db.session.add(element)
            db.session.flush()
            db.session.add(WeddingElement(wedding_id=wid, element_id=element.id))
            generated = _task(wid, "Buy unity candle", assigned_to="[Unity Candle]")
            dependent = _task(wid, "Rehearse candle lighting", depends_on_id=generated.id)
            element_id, generated_id, dependent_id = element.id, generated.id, dependent.id
            db.session.commit()

        _login(client, two_tenants["victim_id"])
        resp = client.post(f"/wedding/{wid}/ceremony/ideas/{element_id}/remove",
                           data={"delete_tasks": "true"})
        assert resp.status_code == 302

        with app.app_context():
            assert db.session.get(Task, generated_id) is None
            survivor = db.session.get(Task, dependent_id)
            assert survivor is not None
            assert survivor.depends_on_id is None

    def test_clearing_milestones_leaves_other_links_alone(self, app, client, two_tenants):
        wid = two_tenants["victim_wedding_id"]
        with app.app_context():
            _task(wid, "Old milestone", is_milestone=True)
            target = _task(wid, "Choose caterer")
            dependent = _task(wid, "Plan menu tasting", depends_on_id=target.id)
            target_id, dependent_id = target.id, dependent.id
            db.session.commit()

        _login(client, two_tenants["victim_id"])
        client.post(f"/wedding/{wid}/milestones/clear")

        with app.app_context():
            assert db.session.get(Task, dependent_id).depends_on_id == target_id


class TestTasksPageShowsOnlyOwnDependencies:
    def test_same_wedding_dependency_is_shown(self, app, client, two_tenants):
        wid = two_tenants["victim_wedding_id"]
        with app.app_context():
            target = _task(wid, "Choose caterer")
            _task(wid, "Plan menu tasting", depends_on_id=target.id)
            db.session.commit()

        _login(client, two_tenants["victim_id"])
        resp = client.get(f"/wedding/{wid}/tasks")
        assert resp.status_code == 200
        assert b"Depends on: Choose caterer" in resp.data

    def test_link_to_another_weddings_task_is_not_shown(self, app, client, two_tenants):
        wid = two_tenants["victim_wedding_id"]
        other_wid = two_tenants["outsider_wedding_id"]
        with app.app_context():
            foreign = _task(other_wid, "Outsider secret errand")
            _task(wid, "Plan menu tasting", depends_on_id=foreign.id)
            db.session.commit()

        _login(client, two_tenants["victim_id"])
        resp = client.get(f"/wedding/{wid}/tasks")
        assert resp.status_code == 200
        assert b"Plan menu tasting" in resp.data
        assert b"Outsider secret errand" not in resp.data
        assert b"Depends on:" not in resp.data
