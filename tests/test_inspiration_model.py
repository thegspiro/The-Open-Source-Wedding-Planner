from models import (
    db, InspirationIdea, Wedding, INSPIRATION_AREA_PAGES, INSPIRATION_AREA_LABELS,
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
