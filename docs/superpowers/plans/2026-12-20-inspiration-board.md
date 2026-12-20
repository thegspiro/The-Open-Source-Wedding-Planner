# Inspiration Board Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let couples save ideas (pasted links plus an optional externally hosted image) on a per-wedding Inspiration board, see them in the matching module pages, and attach them to individual poses on the photo shot list.

**Architecture:** One new SQLAlchemy model (`InspirationIdea`) and an additive Alembic migration. Routes are added to `app.py` next to the Photography routes. A shared URL validator goes in `security.py`. `set_security_headers` loosens `img-src` only when a view sets `g.allow_external_images`. Templates live in `templates/inspiration/`, and module pages include one partial.

**Tech Stack:** Python 3.10+, Flask, Flask-SQLAlchemy, Flask-Migrate/Alembic, Jinja2, vanilla CSS/JS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-20-inspiration-board-design.md`

## Global Constraints

- URLs: only `http`/`https`, a host is required, no `user:pass@`, no whitespace or control characters, at most 2000 characters. `image_url` must be `https`.
- URLs are never passed through `sanitize_string`, which truncates at 500 characters.
- The global CSP stays `img-src 'self' data:`. Only views that render ideas send `img-src 'self' data: https:`.
- No server-side fetching of any user-supplied URL, including by WeasyPrint. Printouts show reference links as text, never `<img>`.
- Links render with `target="_blank" rel="noopener noreferrer nofollow"` and the host name shown as text. Images render with `referrerpolicy="no-referrer" loading="lazy"`.
- No `|safe` on idea fields. Jinja autoescaping is relied on.
- Ideas never appear on `shared_view` or the public RSVP pages.
- `vendor_id`, `task_id` and `photo_shot_id` must belong to the idea's wedding. A foreign ID is rejected with a form error, not dropped silently.
- Deleting a vendor, task or shot keeps the idea and nulls the link, on every delete path. Deleting the wedding deletes its ideas.
- The migration is additive, idempotent against `db.create_all()`-built databases, and `down_revision = '9acbe1e907c8'`.
- The shot list CSV keeps its existing columns in order and adds one trailing column, `Reference links`.
- Section label on module pages: "Saved inspiration". Routes live under `/wedding/<id>/inspiration/...`.
- No new dependencies and no new frontend framework.
- Commits end with the session's attribution lines. Never commit `instance/*.db`.

## Review Focus

1. **Pasted URL with surrounding whitespace or an upper-case scheme** (`"  HTTPS://Pin.it/abc\n"`): it is accepted, stored stripped, and the host is shown lower-case. Test in Task 1.
2. **Long CDN image URLs** (a 900-character `https://i.pinimg.com/...?...` URL): stored whole, not truncated. Test in Task 1 (validator) and Task 4 (form round-trip).
3. **Editing an idea and clearing the image field**: the image is removed and the card falls back to the host name. Clearing both the link and the image gives an error and changes nothing. Test in Task 4.
4. **A viewer collaborator**: can GET the board and module sections, and gets 403 on every idea POST. Test in Task 4.
5. **A tampered `return_to`** (`return_to=https://evil.example` or an unknown endpoint): after saving, the user is redirected to the board, never off-site. Test in Task 4.

---

### Task 1: URL validator

**Files:**
- Modify: `security.py` (add near `sanitize_string`)
- Test: `tests/test_inspiration_urls.py` (create)

**Interfaces:**
- Produces: `validate_external_url(value, *, require_https=False, max_length=2000) -> str` in `security.py`. It returns the stripped URL, or `''` when the value is empty or None. It raises `ValueError(message)` with a user-facing message when the value is invalid.
- Produces: `url_host(url) -> str` in `security.py`. It returns the lower-cased hostname without a leading `www.`, or `''`.

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from security import validate_external_url, url_host

@pytest.mark.parametrize("raw,expected", [
    ("https://www.pinterest.com/pin/123/", "https://www.pinterest.com/pin/123/"),
    ("http://example.com/a", "http://example.com/a"),
    ("  HTTPS://Pin.it/abc\n", "HTTPS://Pin.it/abc"),
    ("", ""), (None, ""),
])
def test_accepts_http_and_https(raw, expected):
    assert validate_external_url(raw) == expected

@pytest.mark.parametrize("raw", [
    "javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "vbscript:x",
    "file:///etc/passwd", "//evil.example/x", "ftp://example.com", "https://",
    "https://user:pw@example.com/", "https://exa mple.com/", "https://example.com/\x00",
    "https://example.com/" + "a" * 2000,
])
def test_rejects_unsafe_values(raw):
    with pytest.raises(ValueError):
        validate_external_url(raw)

def test_image_urls_must_be_https():
    with pytest.raises(ValueError):
        validate_external_url("http://i.example.com/a.jpg", require_https=True)
    assert validate_external_url("https://i.example.com/a.jpg", require_https=True)

def test_long_urls_are_not_truncated():
    url = "https://i.pinimg.com/originals/" + "a" * 850 + ".jpg?x=1"
    assert validate_external_url(url, require_https=True) == url

def test_url_host():
    assert url_host("HTTPS://WWW.Pinterest.com/pin/1") == "pinterest.com"
    assert url_host("") == ""
```

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_urls.py -v`
Expected: FAIL with `ImportError: cannot import name 'validate_external_url'`

- [ ] **Step 3: Implement both functions in `security.py`**

Strip the value first. Then reject any value that contains a character with `ord < 32`, `ord == 127`, or any whitespace. Parse with `urllib.parse.urlsplit`, compare `scheme.lower()` against the allowed set, and require `hostname`. Reject the value when `username` or `password` is set. Error messages: "Links must start with http:// or https://.", "Image addresses must start with https://.", "That link is too long (2000 characters max).", "That doesn't look like a valid web address."

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_inspiration_urls.py -v && ruff check security.py`
Expected: all PASS; ruff reports no errors.

- [ ] **Step 5: Commit**

```bash
git add security.py tests/test_inspiration_urls.py
git commit -m "Add external URL validator for inspiration links"
```

---

### Task 2: Model, area list, migration

**Files:**
- Modify: `models.py` (add after `PhotoShot`; add area constants next to `INVENTORY_AREAS`)
- Create: `migrations/versions/b7e2c4d91a05_add_inspiration_idea.py`
- Modify: `conftest.py` (`populated_wedding`: add one idea per relationship)
- Modify: `app.py` import list (line ~10) to import the new names
- Test: `tests/test_inspiration_model.py` (create)

**Interfaces:**
- Produces in `models.py`:
  - `INSPIRATION_AREAS: list[tuple[str, str]]` holds, in this order: `('photography','Photography'), ('flowers','Flowers'), ('attire','Attire'), ('hair_makeup','Hair & Makeup'), ('ceremony','Ceremony'), ('reception','Reception & Décor'), ('cake','Cake & Desserts'), ('invitations','Invitations & Stationery'), ('signage','Signage'), ('favors','Favors'), ('branding','Colors & Style'), ('honeymoon','Honeymoon'), ('other','Other')`
  - `INSPIRATION_AREA_LABELS: dict[str, str]`, built as `dict(INSPIRATION_AREAS)`
  - `INSPIRATION_AREA_PAGES: dict[str, tuple[str, ...]]` maps endpoint to areas: `photos_view:('photography',)`, `flowers_view:('flowers',)`, `attire_view:('attire',)`, `hair_makeup_view:('hair_makeup',)`, `ceremony_view:('ceremony',)`, `reception_view:('reception','cake')`, `invitations_view:('invitations',)`, `signage_view:('signage',)`, `favors_view:('favors',)`, `branding_view:('branding',)`, `honeymoon_view:('honeymoon',)`
  - `class InspirationIdea(db.Model)`, table `inspiration_idea`, with the columns exactly as listed in the spec's data-model table. FK columns get `index=True`. `area` defaults to `'other'`; `is_favorite` and `is_decided` default to `False`. `created_at` defaults to `datetime.utcnow`; `updated_at` also sets `onupdate=datetime.utcnow`.
  - Relationships:
    - `wedding`: backref `inspiration_ideas`, `lazy=True`, `cascade='all, delete-orphan'`.
    - `vendor`: backref `inspiration_ideas`.
    - `task`: backref `inspiration_ideas`.
    - `photo_shot`: backref `reference_ideas`.
    - The vendor, task and photo_shot backrefs have no delete cascade, so an ORM delete of the parent nulls the FK.
  - `InspirationIdea.link_host` and `InspirationIdea.image_host` are properties that return `url_host(...)` of each URL.
  - `InspirationIdea.area_label` is a property that returns `INSPIRATION_AREA_LABELS.get(self.area, 'Other')`.

- [ ] **Step 1: Write the failing tests**

```python
from models import db, InspirationIdea, Wedding, PhotoShot, Vendor, Task, INSPIRATION_AREA_PAGES, INSPIRATION_AREA_LABELS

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
```

In `conftest.py`'s `populated_wedding`, add after the PhotoShot, Vendor and Task rows exist:
- one `InspirationIdea` with area `photography`, `image_url` and `link_url` set, linked to the "Couple with grandparents" shot, the Acme Flowers vendor and the "Book the DJ" task;
- one `flowers` idea that has only a `link_url`.

Yield `idea_ids` and `shot_id` as well.

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_model.py -v`
Expected: FAIL with `ImportError: cannot import name 'InspirationIdea'`

- [ ] **Step 3: Add the model and constants in `models.py`, and import `url_host` from `security`**

Check that `models.py` can import from `security` without a cycle. If it can't, put the host properties' logic in a plain `urlsplit(...).hostname` call inside `models.py` instead.

- [ ] **Step 4: Write the migration by hand**

Write `b7e2c4d91a05_add_inspiration_idea.py` with `revision='b7e2c4d91a05'` and `down_revision='9acbe1e907c8'`.
- `upgrade()` inspects the bind. When `inspiration_idea` is absent, it runs `op.create_table(...)` with the model's columns and FKs (`wedding.id`, `vendor.id`, `task.id`, `photo_shot.id`). Then it creates `ix_inspiration_idea_wedding_id`, `_vendor_id`, `_task_id` and `_photo_shot_id`, each only if missing, following the pattern in `a1c4e7b90f21_index_foreign_keys.py`.
- `downgrade()` drops the indexes if present, then the table.
- The docstring explains the create_all guard.

- [ ] **Step 5: Run the tests and the drift check, and check that both pass**

Run: `python -m pytest tests/test_inspiration_model.py tests/test_cascade_deletes.py -v && python scripts/check_migration_drift.py`
Expected: all PASS; the drift script prints `OK: the migration chain reproduces all N tables`.

- [ ] **Step 6: Verify the existing-database path**

Run:
```bash
rm -f /tmp/claude-0/s/505283623197/scratchpad/old.db
git stash -- models.py migrations/versions/b7e2c4d91a05_add_inspiration_idea.py
SKIP_DB_CREATE_ALL=1 DATABASE_URL=sqlite:////tmp/claude-0/s/505283623197/scratchpad/old.db flask db upgrade
git stash pop
SKIP_DB_CREATE_ALL=1 DATABASE_URL=sqlite:////tmp/claude-0/s/505283623197/scratchpad/old.db flask db upgrade
SKIP_DB_CREATE_ALL=1 DATABASE_URL=sqlite:////tmp/claude-0/s/505283623197/scratchpad/old.db flask db downgrade 9acbe1e907c8
SKIP_DB_CREATE_ALL=1 DATABASE_URL=sqlite:////tmp/claude-0/s/505283623197/scratchpad/old.db flask db upgrade
```
Expected: each command exits 0, and `sqlite3 …/old.db ".schema inspiration_idea"` shows the table after the final upgrade. Then run `flask db upgrade` against a DB built by `create_all()` (no `SKIP_DB_CREATE_ALL`), after `flask db stamp 9acbe1e907c8`. Expected: exit 0, with no duplicate-table error.

- [ ] **Step 7: Run the full suite and commit**

Run: `python -m pytest tests/ -q && ruff check .`
Expected: all PASS. `test_page_rendering` still passes with the new fixture rows.

```bash
git add models.py app.py conftest.py migrations/versions/b7e2c4d91a05_add_inspiration_idea.py tests/test_inspiration_model.py
git commit -m "Add InspirationIdea model and migration"
```

---

### Task 3: Per-request external-image CSP

**Files:**
- Modify: `security.py` (`set_security_headers`)
- Test: `tests/test_inspiration_csp.py` (create)

**Interfaces:**
- Produces: when `flask.g.allow_external_images` is truthy, the response CSP contains `img-src 'self' data: https:;`. Otherwise it is unchanged.
- Produces in `app.py`: `allow_external_images() -> None`, which sets `g.allow_external_images = True`. Views from Tasks 4–6 call it.

- [ ] **Step 1: Write the failing tests**

```python
from flask import g

def test_default_csp_blocks_external_images(app, client):
    csp = client.get("/login").headers["Content-Security-Policy"]
    assert "img-src 'self' data:;" in csp

def test_flag_allows_https_images(app):
    with app.test_request_context("/"):
        g.allow_external_images = True
        resp = app.process_response(app.make_response("ok"))
        assert "img-src 'self' data: https:;" in resp.headers["Content-Security-Policy"]
```

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_csp.py -v`
Expected: `test_flag_allows_https_images` FAILS.

- [ ] **Step 3: Implement the change in `set_security_headers` and add `allow_external_images()` to `app.py`**

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_inspiration_csp.py tests/test_session_security.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add security.py app.py tests/test_inspiration_csp.py
git commit -m "Allow external images only on views that opt in"
```

---

### Task 4: Board, add/edit/delete, toggles

**Files:**
- Modify: `app.py` (new section `# INSPIRATION BOARD ROUTES` after the Photography routes)
- Create: `templates/inspiration/view.html`, `templates/inspiration/form.html`, `templates/inspiration/_card.html`
- Modify: `templates/more_modules.html` (card in "Details & Design": icon 📌, title "Inspiration Board", label "Saved ideas &amp; photo inspiration")
- Modify: `static/` CSS file used by `base.html` (card image, fallback, grid). Extend existing classes and don't add a framework.
- Test: `tests/test_inspiration_routes.py` (create)

**Interfaces:**
- Consumes: `validate_external_url`, `url_host` (Task 1); `InspirationIdea`, `INSPIRATION_AREAS`, `INSPIRATION_AREA_PAGES` (Task 2); `allow_external_images()` (Task 3).
- Produces these routes. All are `@login_required`, use `get_wedding_or_403` / `get_entity_or_404(InspirationIdea, idea_id, wedding_id)`, and leave role checks to `enforce_wedding_access`:
  - `GET /wedding/<int:wedding_id>/inspiration` → `inspiration_view`. Query args: `area`, which may repeat (`request.args.getlist('area')`; unknown values are dropped; none means all areas), `favorites=1`, `decided=1`. Orders by `created_at` descending.
  - `GET, POST /wedding/<int:wedding_id>/inspiration/add` → `inspiration_add`. GET args `area`, `shot_id` and `return_to` prefill the form.
  - `GET, POST /wedding/<int:wedding_id>/inspiration/<int:idea_id>/edit` → `inspiration_edit`.
  - `POST /wedding/<int:wedding_id>/inspiration/<int:idea_id>/delete` → `inspiration_delete`.
  - `POST /wedding/<int:wedding_id>/inspiration/<int:idea_id>/favorite` → `inspiration_toggle_favorite`.
  - `POST /wedding/<int:wedding_id>/inspiration/<int:idea_id>/decided` → `inspiration_toggle_decided`.
- Produces: `_parse_idea_form(form, wedding_id) -> tuple[dict, list[str]]`. It returns the cleaned field values and a list of error messages.
  - `title` is required and at most 200 characters.
  - At least one of `link_url` / `image_url` is required.
  - `area` must be a key in `INSPIRATION_AREAS`, otherwise it becomes `'other'`.
  - `vendor_id`, `task_id` and `photo_shot_id` are optional ints. Each must match a row with this `wedding_id`; otherwise the error reads "That vendor/task/shot isn't part of this wedding."
  - `notes` uses `sanitize_string(..., max_length=5000)`.
- Produces: `_idea_return_url(wedding_id, return_to) -> str`. It returns `url_for(return_to, wedding_id=…)` only when `return_to` is a key of `INSPIRATION_AREA_PAGES`, and `url_for('inspiration_view', …)` otherwise.
- Produces: `templates/inspiration/_card.html`, an include that expects `idea`, `wedding` and `return_to`. It renders:
  - the image, if present, with `referrerpolicy="no-referrer" loading="lazy" alt="{{ idea.title }}"` and an inline `onerror` that hides the image and reveals a sibling `.idea-fallback` showing `idea.link_host or idea.image_host`;
  - the title and area label;
  - the favorite and decided markers;
  - the first 160 characters of the notes;
  - the linked vendor, task and shot names;
  - the link with `target="_blank" rel="noopener noreferrer nofollow"` and the host shown as text;
  - Edit, Delete (with `confirm()`), favorite and decided forms.
- Each successful write calls `log_activity(wedding_id, 'created'|'updated'|'deleted', 'inspiration idea', idea.title)`.
- `inspiration_view` and the GET of add/edit call `allow_external_images()`.

- [ ] **Step 1: Write the failing tests**

Use `populated_client`, `roles` and `two_tenants`/`outsider_client` from `conftest.py`. Required tests and their assertions:
- `test_add_stores_idea`: POST title, link_url, image_url, area=`flowers`, notes → 302. The row exists with those values and `is_favorite is False`.
- `test_add_requires_a_link_or_image`: POST with a title only → 200; the body contains "Add a link or an image address"; the row count is unchanged.
- `test_add_rejects_javascript_url`: `link_url="javascript:alert(1)"` → 200 with "Links must start with http:// or https://."; no row.
- `test_add_rejects_http_image`: `image_url="http://x.example/a.jpg"` → error "Image addresses must start with https://."
- `test_long_image_url_round_trips`: a 900-character https URL is stored whole (Review Focus 2).
- `test_unknown_area_becomes_other`.
- `test_foreign_vendor_task_shot_rejected`: create a second wedding with a vendor, task and shot. Posting their IDs gives 200 with the error, and no row.
- `test_edit_clearing_image_keeps_link` and `test_edit_clearing_both_is_rejected` (Review Focus 3).
- `test_toggles_flip_flags` (favorite, decided) and `test_delete_removes_row`.
- `test_board_filters`: `?area=flowers` shows only the flowers idea's title; `?area=flowers&area=photography` shows both; `?area=bogus` shows all; `?favorites=1` shows none until one is favorited.
- `test_board_renders_safe_markup`: the response contains `rel="noopener noreferrer nofollow"`, `referrerpolicy="no-referrer"`, and the host text `pinterest.com`. A title of `<script>alert(1)</script>` appears escaped as `&lt;script&gt;`.
- `test_board_csp_allows_https_images`: the CSP header contains `img-src 'self' data: https:;`.
- `test_viewer_can_read_but_not_write` (Review Focus 4): the viewer gets 200 on GET `/inspiration`, and 403 on POST add, edit, delete and both toggles.
- `test_outsider_gets_refused`: the outsider's GET and POST on the victim's board are refused, with the same status the existing `test_authorization.py` expects.
- `test_return_to_is_whitelisted` (Review Focus 5): `return_to=https://evil.example` and `return_to=delete_wedding` both redirect to `/wedding/<id>/inspiration`; `return_to=flowers_view` redirects to `/wedding/<id>/flowers`.
- `test_shared_view_has_no_ideas`: enable the share link (as in `test_share_link.py`), GET the shared dashboard, and check that no idea title appears.

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_routes.py -v`
Expected: FAIL with 404s / BuildError for `inspiration_view`.

- [ ] **Step 3: Implement the routes, helpers, templates and More-modules card**

`form.html` serves both add and edit. It contains:
- fields: title, link_url, image_url (help text: "Right-click a picture and choose 'Copy image address'"), area select from `INSPIRATION_AREAS`, notes, favorite and decided checkboxes;
- optional vendor, task and shot selects, listing only this wedding's rows;
- a hidden `return_to`.

On an error, the form re-renders with the user's values. The board's empty state explains how to copy an image address.

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_inspiration_routes.py tests/test_authorization.py tests/test_page_rendering.py tests/test_template_accessibility.py tests/test_csrf.py -v`
Expected: all PASS. `test_authorization.py` picks up the new wedding-scoped routes automatically.

- [ ] **Step 5: Commit**

```bash
git add app.py templates/inspiration templates/more_modules.html static tests/test_inspiration_routes.py
git commit -m "Add Inspiration board with add, edit, delete and filters"
```

---

### Task 5: "Saved inspiration" section on module pages

**Files:**
- Create: `templates/inspiration/_section.html`
- Modify: the templates rendered by the 11 views in `INSPIRATION_AREA_PAGES` (`photos/view.html`, `flowers/view.html`, `attire/view.html`, `hair_makeup/…`, `ceremony/…`, `reception/view.html`, `invitations/…`, `signage/…`, `favors/…`, `branding/…`, `honeymoon/…`). Confirm each template name from its view's `render_template` call.
- Modify: `app.py`, those 11 view functions
- Test: `tests/test_inspiration_sections.py` (create)

**Interfaces:**
- Consumes: `INSPIRATION_AREA_PAGES`, `_card.html`, `allow_external_images()`.
- Produces: `_ideas_for_page(wedding, endpoint) -> tuple[list[InspirationIdea], int]`. It returns up to 6 ideas for that endpoint's areas, ordered favorites first and then newest first, together with the total count.
- Each of the 11 views calls `allow_external_images()` and passes `inspiration_ideas`, `inspiration_total` and `inspiration_endpoint` to its template.
- `_section.html` renders:
  - the heading "Saved inspiration";
  - the cards via `_card.html`, with `return_to=inspiration_endpoint`;
  - an "+ Add idea" button linking to `inspiration_add` with `area` set to the endpoint's first area and `return_to` set to the endpoint;
  - "See all N on the board" when total > 6, linking to `inspiration_view` filtered by **every** area of that endpoint (for example `?area=reception&area=cake`);
  - when there are no ideas, a one-line hint and the button.

- [ ] **Step 1: Write the failing tests**

- `test_each_module_page_shows_its_section`: parametrized over `INSPIRATION_AREA_PAGES`. GET the page as the populated owner → 200; the body contains "Saved inspiration"; the CSP contains `https:`.
- `test_flowers_page_lists_flowers_idea_only`: the flowers idea's title is on `/flowers`, and the photography idea's title isn't.
- `test_reception_page_includes_cake_ideas`.
- `test_see_all_link_keeps_every_area`: with 8 cake ideas and no reception ideas, `/reception` shows 6 cards and a "See all 8" link whose URL has both `area=reception` and `area=cake`. Following that link shows all 8 titles.
- `test_section_caps_at_six_with_see_all_link`: with 8 flowers ideas, 6 cards render and the body contains "See all 8 on the board".
- `test_csp_unchanged_on_unrelated_page`: `/wedding/<id>/guests` still sends `img-src 'self' data:;`.

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_sections.py -v`
Expected: FAIL ("Saved inspiration" not in body).

- [ ] **Step 3: Implement `_ideas_for_page`, the partial, and the view and template edits**

The Ceremony page's existing "ideas" link to `ceremony_ideas` stays as it is.

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_inspiration_sections.py tests/test_page_rendering.py tests/test_template_accessibility.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app.py templates tests/test_inspiration_sections.py
git commit -m "Show saved inspiration on matching module pages"
```

---

### Task 6: Per-pose references on the shot list, printout and CSV

**Files:**
- Modify: `app.py` (Photography routes, `export_photos_csv`)
- Modify: `templates/photos/view.html`, `templates/print/shot_list.html`
- Test: `tests/test_inspiration_shots.py` (create)

**Interfaces:**
- Consumes: `PhotoShot.reference_ideas` (Task 2), `_card.html` (Task 4).
- Produces these routes:
  - `POST /wedding/<int:wedding_id>/photos/<int:shot_id>/references/attach` → `photos_attach_reference`, with form field `idea_id`. Both the shot and the idea must belong to the wedding (`get_entity_or_404`). Attaching sets `idea.photo_shot_id`.
  - `POST /wedding/<int:wedding_id>/photos/<int:shot_id>/references/<int:idea_id>/detach` → `photos_detach_reference`. It nulls `photo_shot_id` when the idea is attached to that shot, and 404s otherwise.
- Each shot card in `photos/view.html` shows:
  - its `reference_ideas` as small cards;
  - an "+ Add reference" link to `inspiration_add?area=photography&shot_id=<id>&return_to=photos_view`;
  - an "Attach existing idea" select-and-submit form listing this wedding's photography ideas whose `photo_shot_id` is null, hidden when there are none;
  - a Detach button on each reference.
- `print/shot_list.html` lists, under each shot, "Reference: {{ idea.title }} — {{ idea.link_url or idea.image_url }}" as text. It contains no `<img>` for references.
- `export_photos_csv` appends the header `Reference links`. Its cell holds the shot's reference URLs (`link_url or image_url`) joined with `"\n"`.

- [ ] **Step 1: Write the failing tests**

- `test_attach_and_detach_reference`: the photography idea attaches to a shot, then detaches; `photo_shot_id` follows.
- `test_attach_idea_from_other_wedding_404s`, and the reverse case for a shot from another wedding.
- `test_add_reference_prefills_shot`: GET `inspiration_add?shot_id=…` has that shot selected. POSTing saves `photo_shot_id`, and the redirect goes to `/photos`.
- `test_shot_list_shows_reference_image`: `/photos` contains the reference's `image_url` inside an `<img … referrerpolicy="no-referrer"`.
- `test_print_shot_list_has_links_not_images`: GET `/print/shot-list` contains the reference title and URL. It contains no `<img` whose `src` starts with `http` (parse with a regex over `<img[^>]+src="https?:`).
- `test_print_pdf_does_not_fetch_external_urls`: patch `urllib.request.urlopen` and `weasyprint.urls.default_url_fetcher` to raise. GET `/print/shot-list?format=pdf` → 200 `application/pdf`. Skip the test if `weasyprint` can't be imported, as existing print tests do.
- `test_csv_appends_reference_links_column`: the header row is exactly `['Category','Description','People','Priority','Captured','Notes','Reference links']`, and the shot's row ends with the reference URL.

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_shots.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement the routes, template edits and CSV column**

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_inspiration_shots.py tests/test_print_routes.py tests/test_export_import.py -v`
Expected: PASS. Update any existing assertion on the exact CSV header in `test_export_import.py` to include the new trailing column, and say so in the commit message.

- [ ] **Step 5: Commit**

```bash
git add app.py templates/photos/view.html templates/print/shot_list.html tests/test_inspiration_shots.py tests/test_export_import.py
git commit -m "Attach inspiration references to individual shots"
```

---

### Task 7: Keep ideas on bulk task deletes

**Files:**
- Modify: `app.py` (`ceremony_idea_remove` ~line 1699, `clear_milestones` ~line 3444)
- Test: `tests/test_inspiration_model.py` (extend)

**Interfaces:**
- Produces: `_detach_ideas_from_tasks(task_query) -> None`. It runs `InspirationIdea.query.filter(InspirationIdea.task_id.in_(task_query.with_entities(Task.id))).update({InspirationIdea.task_id: None}, synchronize_session=False)`. Call it before each `Task.query…delete()`.

- [ ] **Step 1: Write the failing tests**

- `test_clear_milestones_keeps_linked_idea`: link an idea to an `is_milestone=True` task, POST `/wedding/<id>/milestones/clear`, and check that the idea still exists with `task_id is None`.
- `test_ceremony_idea_remove_with_tasks_keeps_linked_idea`: same, using a task with `assigned_to=f'[{element.name}]'` and POST `delete_tasks=true`.

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_inspiration_model.py -k "milestones or ceremony_idea" -v`
Expected: FAIL (`task_id` still points at the deleted row).

- [ ] **Step 3: Implement the change**

Run `grep -n "query.*\.delete()" app.py` again. Apply the same treatment to any other bulk delete of `Vendor`, `Task` or `PhotoShot` rows the grep finds.

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_inspiration_model.py tests/test_crud_write_paths.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app.py tests/test_inspiration_model.py
git commit -m "Keep inspiration ideas when tasks are bulk-deleted"
```

---

### Task 8: Whole-wedding JSON export and import

**Files:**
- Modify: `app.py` (`export_wedding_json`, `import_wedding_json`)
- Test: `tests/test_export_import.py` (extend)

**Interfaces:**
- `_serialize_model(obj, exclude=None, keep_id=False) -> dict`: a new keyword. It still drops `id` by default; with `keep_id=True` it keeps `id`. Every existing call is unchanged.
- Export: the `tasks`, `photo_shots` and `vendors` entries pass `keep_id=True`. Today `_serialize_model` always strips `id`, so older export files have no IDs. Adds `'inspiration_ideas': [_serialize_model(i, exclude=exclude_fk, keep_id=True) for i in wedding.inspiration_ideas]`. `export_version` stays `'1.0'`: the new keys are additive, and import already ignores keys it doesn't know.
- Import:
  - Keep `id_maps = {'tasks': {}, 'photo_shots': {}, 'vendors': {}}`, mapping old id to new id.
  - In the generic `model_map` loop, for the `tasks` and `photo_shots` keys only: after `db.session.add(obj)`, if `item_data.get('id')` is an int, `db.session.flush()` and record the mapping.
  - The vendor loop records the mapping after its existing flush.
  - After vendors, import `inspiration_ideas`:
    - `title` uses `sanitize_string(max_length=200)` and `notes` uses `sanitize_string(max_length=5000)`;
    - URLs go through `validate_external_url` (`require_https=True` for the image);
    - an invalid URL becomes `''`;
    - skip the item if the title is empty or both URLs are empty;
    - an unknown area becomes `'other'`;
    - the booleans use `_safe_bool`;
    - `vendor_id`, `task_id` and `photo_shot_id` come from `id_maps`, and become None when they're not found.
  - `counts['inspiration ideas']` counts the imported ideas. Skipped ideas are counted too and added to the flash message as "N ideas skipped (invalid links)".

- [ ] **Step 1: Write the failing tests**

- `test_export_includes_inspiration_ideas`: the export JSON has `inspiration_ideas` with the populated ideas' titles, `photo_shot_id`, `vendor_id` and `task_id`.
- `test_export_includes_source_ids`: every entry in `tasks`, `photo_shots` and `vendors` has an integer `id`. Entries in other lists (for example `guests`) still have no `id`.
- `test_import_file_without_ids_clears_references`: a file whose tasks, shots and vendors have no `id` imports the ideas with all three references `None`, and doesn't crash.
- `test_round_trip_remaps_references`: export the populated wedding, then import into a fresh second wedding. The imported idea's `photo_shot`, `vendor` and `task` belong to the second wedding and have the same description, business name and title as the originals.
- `test_import_rejects_javascript_urls`: a crafted file with `link_url: "javascript:alert(1)"` and no image skips that idea and flashes "skipped".
- `test_import_old_file_without_key`: a file without `inspiration_ideas` imports exactly as before; the idea count is unchanged.
- `test_import_unmapped_reference_is_cleared`: `photo_shot_id: 99999` imports with `photo_shot_id is None`.

- [ ] **Step 2: Run the tests and check they fail**

Run: `python -m pytest tests/test_export_import.py -k inspiration -v`
Expected: FAIL.

- [ ] **Step 3: Implement the export and import changes**

- [ ] **Step 4: Run the tests and check they pass**

Run: `python -m pytest tests/test_export_import.py -v`
Expected: PASS, including every existing test.

- [ ] **Step 5: Commit**

```bash
git add app.py tests/test_export_import.py
git commit -m "Include inspiration ideas in wedding JSON export and import"
```

---

### Task 9: Documentation and final verification

**Files:**
- Modify: `README.md` (feature list), `docs/WIKI.md` (new numbered module section "Inspiration Board" covering the fields, areas, per-shot references, link rules, "copy image address" tip, and printouts showing links not pictures), `CHANGELOG.md` (an Unreleased entry that mentions the migration `b7e2c4d91a05` and that `flask db upgrade` is required on existing installs).

- [ ] **Step 1: Write the docs**

- [ ] **Step 2: Run the full verification**

Run:
```bash
ruff check .
python scripts/check_migration_drift.py
python -m pytest tests/ -v --cov --cov-report=term-missing --cov-fail-under=72
```
Expected: ruff clean; drift `OK`; all tests pass; coverage ≥ 72%.

- [ ] **Step 3: Check it in the running app**

Start the app with a scratch DB: `DATABASE_URL=sqlite:////tmp/claude-0/s/505283623197/scratchpad/manual.db python app.py`. With Playwright at `deviceScaleFactor: 1`:
- create a wedding;
- add an idea with a real https image address;
- confirm the image renders on the board, on `/flowers` and on `/photos` after attaching it to a shot;
- confirm a broken image shows the host fallback;
- confirm `/print/shot-list` shows only text;
- check a 390px-wide viewport for layout.

If Docker is available, also run `docker-compose up -d --build` and `curl http://localhost:4345/health`. Otherwise, report that as not run.

- [ ] **Step 4: Check `git status` and the full diff against `origin/main`**

Confirm that no `instance/*.db`, scratch DBs, coverage files or screenshots are tracked.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/WIKI.md CHANGELOG.md
git commit -m "Document the Inspiration board"
```
