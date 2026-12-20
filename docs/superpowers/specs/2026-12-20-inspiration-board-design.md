# Inspiration Board — Design

Status: awaiting approval · 2026-12-20

## Intent

Couples collect ideas (photos of poses, bouquets, dresses, table settings) from
Pinterest, Instagram and other sites while planning. They want to keep those
ideas inside the planner, for future reference, organized by the part of the
wedding they belong to, much like a Pinterest board.

For photography in particular, an idea should be attached to a specific pose on
the shot list, so the photographer knows exactly what shot to get.

## Goals

- A per-wedding **Inspiration board** listing saved ideas as cards with a picture.
- Ideas are saved by **pasting links**; images stay hosted on the original site.
- Ideas appear in the **module pages they belong to** (an "Ideas" section),
  not only on the board.
- On the **photo shot list**, an idea can be attached to an individual shot,
  and that reference shows on the shot list, its printout, and its CSV export.
- Protection against malicious links.

## Non-goals

- Uploading image files. No server-side image storage, no new Docker volume,
  no backup-script changes.
- The server fetching anything from a pasted URL (no link previews, no
  thumbnail generation, no "fetch the Pinterest pin's image" feature).
- Checking links against a reputation service (e.g. Google Safe Browsing):
  that would send every saved link to a third party.
- Showing ideas anywhere outside the authenticated app: not on the public RSVP
  pages, not on the read-only share-link dashboard (`shared_view`).

## Anti-goals (would make this a failure even if it works)

- A pasted value that runs script, navigates the app tab, or loads anything
  other than an image (e.g. `javascript:` / `data:` URLs).
- Relaxing the image Content-Security-Policy app-wide.
- The PDF generator (WeasyPrint) fetching user-supplied URLs server-side.
- Ideas from one wedding visible from another, or surviving wedding deletion.
- Silently dropping ideas from the whole-wedding JSON export/import.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Link cards, no images | Safest, no CSP change; not visual, not Pinterest-like. |
| **B (chosen)** | Optional **image address** per idea; the user's browser loads it directly from the hosting site, on idea-showing pages only | Visual, no storage, no server fetching. Hosting site sees the viewer's IP; a Pinterest *page* link alone shows no picture (user copies the image address); broken images fall back. |
| C | Server fetches the page's preview image and stores a copy | Most Pinterest-like; needs SSRF hardening, image storage, volume and backup changes, container egress. Rejected by the user's choice of pasted links and no stored files. |

The user picked **B**.

## Design

### Data model (new table `inspiration_idea`, new migration)

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `wedding_id` | FK `wedding.id`, not null, indexed | Wedding backref `inspiration_ideas`, `cascade='all, delete-orphan'` |
| `title` | String(200), not null | |
| `link_url` | String(2000), nullable | The page the idea came from |
| `image_url` | String(2000), nullable | Direct image address shown on the card |
| `notes` | Text | |
| `area` | String(50), not null, default `other` | Value from the fixed area list below |
| `is_favorite` | Boolean, default False | |
| `is_decided` | Boolean, default False | "We're going with this" |
| `vendor_id` | FK `vendor.id`, nullable, indexed | Optional link to this wedding's vendor |
| `task_id` | FK `task.id`, nullable, indexed | Optional link to this wedding's task |
| `photo_shot_id` | FK `photo_shot.id`, nullable, indexed | Pose this idea is a reference for |
| `created_at` / `updated_at` | DateTime | |

Rules:
- At least one of `link_url` / `image_url` is required. Title is required.
- A shot can have several reference ideas; an idea references at most one shot.
- `vendor_id`, `task_id`, `photo_shot_id` must belong to the **same wedding**
  as the idea (checked server-side on every create/edit; a foreign ID is
  rejected, not silently dropped).
- Deleting a vendor, task, or shot **keeps** the idea and clears the link
  (done explicitly; do not rely on SQLite FK enforcement). This must cover
  every delete path, not only the delete routes: tasks are also bulk-deleted
  with `Task.query...delete()` in `ceremony_idea_remove` and in milestone
  regeneration, which bypass ORM cascades. Audit vendor and shot deletes for
  similar bulk paths. Deleting the wedding deletes its ideas.
- Migration is additive only (new table + indexes), guarded so it is a no-op
  when `db.create_all()` already created the table, matching the pattern in
  `a1c4e7b90f21_index_foreign_keys.py`. Downgrade drops the new table. Must be
  verified on a fresh DB and on an existing DB at the current head.

### Areas (fixed list) and where each shows up

| Area key | Label | Module page with an "Ideas" section |
|---|---|---|
| `photography` | Photography | Photography (`photos_view`) — plus per-shot references |
| `flowers` | Flowers | Flowers |
| `attire` | Attire | Attire |
| `hair_makeup` | Hair & Makeup | Hair & Makeup |
| `ceremony` | Ceremony | Ceremony |
| `reception` | Reception & Décor | Reception |
| `cake` | Cake & Desserts | Reception |
| `invitations` | Invitations & Stationery | Invitations |
| `signage` | Signage | Signage |
| `favors` | Favors | Favors |
| `branding` | Colors & Style | Branding |
| `honeymoon` | Honeymoon | Honeymoon |
| `other` | Other | board only |

Defined once in Python (like other choice lists in `models.py`) and validated
server-side; templates never hard-code the list.

### Link safety (applies to both `link_url` and `image_url`)

Server-side validation in one helper, used by create, edit, and JSON import:
- Trim; reject if longer than 2000 characters or containing control
  characters / whitespace.
- Parse with `urllib.parse`; scheme must be `http` or `https`
  (case-insensitive); a host is required; reject embedded credentials
  (`user:pass@host`).
- `image_url` must be `https` (avoids mixed-content warnings and
  plaintext tracking). `link_url` may be `http` or `https`.
- URLs are validated by this helper, not `sanitize_string` (which truncates
  at 500 characters by default and would silently shorten long links).
- Invalid input re-renders the form with an error and the user's values;
  nothing is saved.

Rendering:
- All values go through Jinja autoescaping; no `|safe`.
- Links: `target="_blank" rel="noopener noreferrer nofollow"`, with the
  link's host name shown as text next to it ("pinterest.com") so the user sees
  the destination before clicking.
- Images: `<img src=… referrerpolicy="no-referrer" loading="lazy" alt="{{ title }}">`.
  If the image fails to load, the card shows the host name instead (small
  inline handler or CSS fallback; no new JS framework).

Content-Security-Policy:
- The global CSP in `security.py` stays `img-src 'self' data:`.
- Only responses that render ideas (the board and the module pages listed
  above) get `img-src 'self' data: https:`. Mechanism: the view sets a
  per-request flag (e.g. `g.allow_external_images = True`) that
  `set_security_headers` reads. Every other page, including public RSVP and
  the share dashboard, is unchanged.

### Board (new page, linked from "More modules")

- Grid of cards: picture (or host-name fallback), title, area badge,
  favorite/decided markers, notes preview, linked vendor/task/shot names.
- Filters: area (may repeat, so a module covering two areas can link to both), favorites only, decided only (query-string, server-side).
- Add / edit / delete pages; favorite and decided toggles are POST forms
  with CSRF, like `photos_toggle`.
- Follows existing module conventions: `@login_required`,
  `get_wedding_or_403`, `get_entity_or_404(..., wedding_id)`, flash messages,
  templates in `templates/inspiration/`, existing CSS classes. Activity-log
  entries if sibling modules log their writes.
- Empty state explains how to copy an image address.

### Ideas section on module pages

- The section is labelled "Saved inspiration" (not "Ideas") so it isn't
  confused with the Ceremony page's existing "ideas" page of traditional
  elements (`ceremony_ideas`, `/ceremony/ideas`). New routes live under
  `/wedding/<id>/inspiration/...`.
- Access roles follow `enforce_wedding_access` as-is: viewers can see ideas,
  planners can create/edit/delete. No new owner-only endpoints.
- Each page in the area table shows its area's ideas (small cards) and an
  "Add idea" button that opens the add form with the area preset and returns
  to that module page after saving.

### Photo shot list — per-pose references

- Each shot row shows its reference ideas as thumbnails, and has
  "Add reference" (new idea with area `photography` and that shot preset) and
  "Attach existing idea" (choose from this wedding's unattached photography
  ideas).
- The idea form has an optional "Shot" dropdown listing this wedding's shots.
- **Printed shot list / PDF** (`print_shot_list`, `_get_print_context`
  `shot_list`, and the emailed print share): shows each reference's title and
  link URL as text, **no images**. WeasyPrint would otherwise fetch the
  image URLs from the server, which this design rules out. The PDF render
  must not be given any user-supplied URL to load.
- **Shot list CSV export** (`export_photos_csv`): one added trailing column,
  "Reference links", holding the shot's reference URLs. Existing columns keep
  their order.

### Whole-wedding JSON export / import

- `export_wedding_json` includes `inspiration_ideas`.
- `import_wedding_json` merges into the current wedding and today keeps no
  old-to-new ID maps (the generic `model_map` loop for tasks and photo shots
  doesn't flush; the vendor loop flushes but discards the mapping). Add those
  maps so ideas can be remapped. `_serialize_model` strips `id` from every
  exported row today, so the export must start including `id` for tasks,
  photo shots, vendors and ideas. That is additive: older files without IDs
  still import, with idea references cleared.
- `import_wedding_json` restores ideas, re-validating every URL with the same
  helper, and remaps `vendor_id` / `task_id` / `photo_shot_id` to the newly
  imported rows. A reference that can't be remapped is cleared, not imported
  pointing at the wrong row. Older export files without the key import
  unchanged.

### Documentation

README feature list, `docs/WIKI.md` (new module section), `CHANGELOG.md`,
and a short "copy an image address" note in the in-app empty state.

## Tests (pytest, existing `tests/` style)

- URL validator: accepts http/https; rejects `javascript:`, `data:`,
  `vbscript:`, `file:`, scheme-relative `//x`, credentials, control chars,
  over-length, `http` image URLs.
- CRUD + toggles, with CSRF; validation-error re-render.
- Authorization: another user's wedding → 403/404; vendor/task/shot IDs from
  another wedding are rejected.
- CSP: board and module ideas pages allow `https:` images; another page
  (e.g. dashboard, public RSVP) still sends `img-src 'self' data:`.
- Rendering: links carry `rel="noopener noreferrer nofollow"`, images carry
  `referrerpolicy="no-referrer"`; hostile titles are escaped.
- Shared dashboard and public RSVP pages contain no idea data.
- Cascade: wedding delete removes ideas (covered automatically by
  `test_cascade_deletes.py` once the relationship exists); vendor/task/shot
  delete keeps the idea and clears the link.
- Print shot list (HTML and PDF) shows reference links and contains no
  `<img>` with an external URL; CSV has the new trailing column.
- JSON export/import round-trip, including remapped references and an old
  export without the key.
- Migration: upgrade on a fresh DB and on an existing DB at current head;
  CI migration-drift job passes.

## Left to the builder

- Exact markup/CSS of cards, within existing styles; responsive grid.
- Ordering of cards (suggest newest first, favorites first on module pages).
- Whether module-page sections cap the number of cards with a "see all on
  the board" link.
- Route names/URLs, following the `/wedding/<id>/<module>/...` pattern.

## Calls made by Claude (not explicitly decided by the user)

- Fixed area list and its page mapping (above), including Cake → Reception
  page and Other → board only.
- `image_url` must be HTTPS.
- Deleting a vendor/task/shot keeps the idea and clears the link.
- Printouts show reference links as text, not pictures.
- Module-page section label "Saved inspiration"; routes under `/inspiration/`.
- CSV gets one trailing "Reference links" column.
