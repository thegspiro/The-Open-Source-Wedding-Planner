from datetime import datetime

from models import (
    db, InspirationIdea, Task, TraditionalElement, Wedding,
    INSPIRATION_AREA_PAGES, INSPIRATION_AREA_LABELS,
)


def test_every_mapped_area_exists():
    for areas in INSPIRATION_AREA_PAGES.values():
        assert set(areas) <= set(INSPIRATION_AREA_LABELS)


def test_orm_delete_of_shot_vendor_task_keeps_idea(app, populated_wedding):
    # populated_wedding provides one idea linked to a shot, a vendor and a task
    with app.app_context():
        idea = InspirationIdea.query.filter_by(wedding_id=populated_wedding["wedding_id"]).filter(
            InspirationIdea.photo_shot_id.isnot(None)).one()
        for parent in (idea.photo_shot, idea.vendor, idea.task):
            db.session.delete(parent)
        db.session.commit()
        idea = db.session.get(InspirationIdea, idea.id)
        assert idea is not None
        assert (idea.photo_shot_id, idea.vendor_id, idea.task_id) == (None, None, None)


def test_wedding_delete_removes_ideas(app, populated_wedding):
    with app.app_context():
        db.session.delete(db.session.get(Wedding, populated_wedding["wedding_id"]))
        db.session.commit()
        assert InspirationIdea.query.count() == 0


def test_properties(app, populated_wedding):
    with app.app_context():
        idea = db.session.get(InspirationIdea, populated_wedding["idea_ids"][0])
        assert idea.area_label == "Photography"
        assert idea.link_host == "pin.it"
        assert idea.image_host == "i.pinimg.com"
        assert InspirationIdea(area="zzz").area_label == "Other"
        assert InspirationIdea().link_host == ""


# --- Bulk task deletes and same-wedding render guard ------------------------

def _login(client, user_id):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
    return client


def _linked_idea(app, wid, **task_fields):
    """Point the fixture's linked idea at a fresh task built from task_fields."""
    with app.app_context():
        task = Task(wedding_id=wid, title="Linked task", due_date=datetime.utcnow(), **task_fields)
        db.session.add(task)
        db.session.flush()
        idea = InspirationIdea.query.filter_by(wedding_id=wid).filter(
            InspirationIdea.task_id.isnot(None)).one()
        idea.task_id = task.id
        db.session.commit()
        return idea.id, task.id


def _other_wedding_task(app, title):
    with app.app_context():
        other = Wedding(couple_names="Other Couple", wedding_date=datetime.utcnow(),
                        email="other@example.com")
        db.session.add(other)
        db.session.flush()
        task = Task(wedding_id=other.id, title=title, due_date=datetime.utcnow())
        db.session.add(task)
        db.session.commit()
        return other.id, task.id


def test_clear_milestones_keeps_linked_idea(app, client, populated_wedding):
    wid = populated_wedding["wedding_id"]
    idea_id, task_id = _linked_idea(app, wid, is_milestone=True)
    _login(client, populated_wedding["user_id"])
    resp = client.post(f"/wedding/{wid}/milestones/clear")
    assert resp.status_code == 302
    with app.app_context():
        assert db.session.get(Task, task_id) is None
        idea = db.session.get(InspirationIdea, idea_id)
        assert idea is not None
        assert idea.task_id is None


def test_ceremony_idea_remove_with_tasks_keeps_linked_idea(app, client, populated_wedding):
    wid = populated_wedding["wedding_id"]
    with app.app_context():
        element = TraditionalElement.query.filter_by(name="Handfasting").one()
        element_id, element_name = element.id, element.name
    idea_id, task_id = _linked_idea(app, wid, assigned_to=f"[{element_name}]")
    _login(client, populated_wedding["user_id"])
    resp = client.post(f"/wedding/{wid}/ceremony/ideas/{element_id}/remove",
                       data={"delete_tasks": "true"})
    assert resp.status_code == 302
    with app.app_context():
        assert db.session.get(Task, task_id) is None
        idea = db.session.get(InspirationIdea, idea_id)
        assert idea is not None
        assert idea.task_id is None


def test_stale_task_id_never_shows_other_weddings_task(app, client, populated_wedding):
    wid = populated_wedding["wedding_id"]
    _, foreign_task_id = _other_wedding_task(app, "Other wedding secret task")
    with app.app_context():
        idea = db.session.get(InspirationIdea, populated_wedding["idea_ids"][0])
        idea.task_id = foreign_task_id  # as if a deleted id had been reused elsewhere
        db.session.commit()
    _login(client, populated_wedding["user_id"])
    resp = client.get(f"/wedding/{wid}/inspiration")
    assert resp.status_code == 200
    assert b"Other wedding secret task" not in resp.data
    with app.app_context():
        idea = db.session.get(InspirationIdea, populated_wedding["idea_ids"][0])
        assert idea.task is not None  # the raw relationship still resolves...
        assert idea.owned_task is None  # ...but the guarded one refuses it


def test_owned_properties_return_same_wedding_rows(app, populated_wedding):
    with app.app_context():
        idea = db.session.get(InspirationIdea, populated_wedding["idea_ids"][0])
        assert idea.owned_vendor is idea.vendor is not None
        assert idea.owned_task is idea.task is not None
        assert idea.owned_photo_shot is idea.photo_shot is not None
        bare = db.session.get(InspirationIdea, populated_wedding["idea_ids"][1])
        assert (bare.owned_vendor, bare.owned_task, bare.owned_photo_shot) == (None, None, None)


def test_clear_milestones_then_reused_id_does_not_leak(app, client, populated_wedding):
    wid = populated_wedding["wedding_id"]
    idea_id, _ = _linked_idea(app, wid, is_milestone=True)
    _login(client, populated_wedding["user_id"])
    assert client.post(f"/wedding/{wid}/milestones/clear").status_code == 302
    with app.app_context():
        assert db.session.get(InspirationIdea, idea_id).task_id is None
    _other_wedding_task(app, "Other wedding reused task")
    resp = client.get(f"/wedding/{wid}/inspiration")
    assert resp.status_code == 200
    assert b"Other wedding reused task" not in resp.data
