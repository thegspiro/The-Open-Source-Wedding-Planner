# Changelog

All notable changes to the Wedding Organizer are documented in this file.

---

## [Unreleased]

### Added
- **Inspiration board** (`/wedding/<id>/inspiration`): save ideas with a title, link, optional externally hosted image, notes and area; filter by area, favorites and decided; add, edit and delete
- **Saved inspiration** section (up to 6 ideas, favorites first) on the matching module pages
- **Per-pose references** on the photo shot list: attach or detach an idea; printouts and the shot-list PDF show link text, not pictures
- Shot list CSV export has a trailing `Reference links` column
- Wedding JSON export/import includes `inspiration_ideas`; tasks, photo shots, vendors and ideas now carry `id` so links survive an import (ideas whose task, shot or vendor id isn't in the file are imported with that link cleared); ideas keep their saved dates

- **Pre-built image**: `ghcr.io/thegspiro/the-open-source-wedding-planner` (`latest` and `sha-<commit>`, `linux/amd64`) is published after CI passes on `main`
- **Edit buttons** for the 15 sections that could only add and delete: photo shots, music, flowers, stationery, accommodations, hair & makeup, contingency plans, tips, gifts, speeches, favors, signage, the wedding day packing list, day-of contacts and vendor quotes. Done, sent and packed marks are kept when an entry is edited. No schema change
- **Wedding Details page** (`/wedding/<id>/details`, from the dashboard and All Modules): change the names, date, email and phone after setup. Owners can delete the wedding there after typing its names
- **People**: add and remove people getting married. Guests, wedding party and attire linked to a removed person stay
- **Wedding party**: edit and remove members
- **Reception**: add and remove menu items and timeline items. Entrees become the meal choices on the online RSVP
- **Ceremony**: add and remove readings, remove timeline items
- **Tasks**: Clear Milestones button
- **Invitations**: reception cards, table numbers, signs, favor tags and rehearsal invitations can be picked as a type, so every line of the stationery checklist can be ticked
- **Comments** on vendors, tasks, expenses and guests, at the bottom of their edit pages. Deleting an item deletes its comments. No schema change for any of these
- **Password reset**: "Forgot your password?" on the log in page emails a link that works once, within an hour. It needs the email settings plus the new `APP_URL`. Without email, `flask reset-password you@example.com` on the server prints a link (see TROUBLESHOOTING.md). No schema change
- **Closing sign-ups**: set `ALLOW_REGISTRATION=false` to stop new accounts being created. The default stays open, and the first account can always be created
- **MIT License**: the project now has a `LICENSE` file

### Security
- **CI dependency audit** ignores Pillow advisory GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940) until Pillow releases a fix. It is a crash in `ImageMath`, which neither the app nor WeasyPrint (the only thing that installs Pillow) uses. The audit had failed on every run since 2026-12-22, which also kept the GHCR image from being published
- Ideas accept only `http`/`https` links (image addresses must be `https`), with no credentials, whitespace or more than 2000 characters
- Images load in the visitor's browser; the server never fetches them. Only pages that show ideas relax the CSP to `img-src 'self' data: https:`
- **The app refuses to start under gunicorn (the Docker image) when `SECRET_KEY` is unset or one of the keys published in this repository** (`.env.example`, `docker-compose.yml`'s fallback, the Unraid template's old `change-me-to-a-random-string`, the built-in development key, and the placeholders in the Swarm and Kubernetes guides). Anyone can read those keys, so sessions signed with them could be forged. `python app.py`, `flask db` commands and tests still only warn
- **Unraid template**: `SECRET_KEY` no longer has a prefilled value; it is required and masked
- **`SECRET_KEY_FILE` is now read** when `SECRET_KEY` is unset, empty or an example value (as `docker-compose.yml` fills in), as the Docker Swarm guide already documented. Before, the app ignored it and the documented Swarm stack ran with the built-in development key
- Docker images no longer pick up wedding data from the clone. `.dockerignore` matched `*.db` only at the top level, so backups in `backups/` (from `scripts/backup.sh` run with its default folder) were copied into images built from the clone. It now excludes databases and their SQLite `-journal`/`-wal`/`-shm` files at any depth, plus `backups/`, `logs/` and the update script's `.auto-update*` files. Rebuild the image to drop copies already in it
- **Nightly auto-update no longer needs a root-owned clone.** Run as root, `scripts/auto-update.sh` now runs every git command as the clone's owner (through `setpriv` or `runuser`), so git never runs as root, and only Docker runs as root. Before git or Docker runs anything, it refuses to update if any of the clone's code (everything but what is in `instance/`, the backup and the log folders, whose folders are checked themselves), or anything its links point to, belongs to an account other than root and the clone's owner, or can be written by its group or others, or if a data folder holds a symbolic link. The check runs before the script writes anything in the clone, so its refusal is printed rather than written to `logs/auto-update.log`. The cron and Unraid instructions now start it through a root-owned launcher that checks the script itself first. On Unraid the clone can belong to `nobody:users`; see INSTALL.md, "Who owns the clone"
- Changing or resetting a password now signs that account out on every other device. For that to cover every device, updating signs everyone out once
- Changing or resetting a password now signs that account out on every other device. Updating doesn't sign anyone out
- **The Docker container no longer runs with root's permissions.** It runs as whichever account owns the data folder; if that is root, it keeps user ID 0 but gives up every root capability. A database an earlier version created as root is handed to the folder's owner on first start. Nothing needs configuring, and where the switch isn't possible the app starts as before and logs why. Platforms that replace the image's entrypoint are unaffected

### Fixed
- **Sign-in at a plain `http://` server address** (such as `http://<server-ip>:4345`, which the Unraid WebUI button opens) no longer fails with "CSRF token missing or invalid". The session cookie was always marked `Secure`, so browsers dropped it. It is now marked `Secure` when the visitor is on HTTPS, directly or through a proxy that sends `X-Forwarded-Proto: https`, and works on plain HTTP otherwise. Setting `SESSION_COOKIE_SECURE` in the Flask config still forces it on. No schema change.
- Wedding JSON import no longer fails with a server error when a row is missing a required field (for example a task without `due_date`): that row is skipped and counted in the import message, and the rest of the file imports. If the database rejects the import, nothing from the file is kept and a plain error is shown
- **Tasks**: removing a ceremony element with its tasks, or clearing milestones, now also clears any other task's "depends on" link to the deleted tasks. Previously the bulk delete left the stale id behind, and the Tasks page could follow it to a task SQLite later created with the same id, possibly in another wedding. The Tasks page now shows "Depends on" only for a task in the same wedding. No form sets dependencies yet, so this closes the gap before one does. No schema change.
- **Photo shot list**: shots with no category, or a category outside the five standard ones (a JSON import can store either), were missing from the shot list page and the printed or PDF shot list, though they still appeared in the CSV export. They now appear under an "Other" heading after the standard categories, with their reference links. No schema change.
- Wedding JSON import no longer fails with a server error when the file has the wrong shape: a file that isn't a JSON object is refused as not a valid export, a section that isn't a list (for example `"guests": 5`) or a vendor communication log that isn't a list is skipped and named in the import message, and log entries that aren't objects are skipped and counted
- **Photo shot list**: re-attaching an idea to the shot it is already on (for example from a stale browser tab) now says so as information instead of showing an error; attaching an idea that is on another shot, or that isn't a Photography idea, explains which
- **Unraid template**: pointed at a Docker Hub image that was never published, so installs failed at the pull. It now uses the GHCR image. Updating a template install does not migrate the database by itself; see the Unraid update steps in docs/DEPLOYMENT-GUIDES.md.
- **Unraid manual update (Options A and B)**: the documented commands now let SQLite settle the database after stopping the container and before copying it, as the nightly auto-update already does. Before, if the app had been killed mid-write, the backup could be a damaged or half-written copy. The commands also stop if the database file is missing or a `-wal` file is left behind
- **Inspiration board**: a wedding JSON import no longer stores idea titles containing control characters (tabs, line breaks and similar), which the idea form refuses; editing such an idea failed until its title was retyped. Each run of them is now replaced with a space, and an idea whose title is left empty is skipped and counted. No schema change.
- **Inspiration board**: the "Open link" on idea cards and photo shot references used the browser's default link colours (blue, then purple once visited), which clashed with the theme and were hard to read in dark mode. It now uses the theme's colour with an underline, in every theme and in dark mode. No schema change.
- **Themes**: text in the Sage theme's darker accent colour (the inspiration "Open link", section toggles and portal headings) was below the WCAG AA contrast ratio of 4.5:1, at 3.9–4.3:1. The colour is now slightly darker (`#5f8263` → `#56765a`, 4.6–5.1:1). Ocean's was just short on the page background and its tinted panels (4.3–4.5:1) and is also slightly darker (`#487a91` → `#45748a`, 4.6–5.1:1). The same colour is used for button hover backgrounds and the seating chart outlines, which get slightly darker too. A new test checks this contrast for every theme in light and dark mode. No schema change.
- **Public Travel page** (website embed): no longer fails with a server error when a hotel has a rate. The rate is shown exactly as entered, and the booking deadline now appears
- **Public Events page** (website embed): section headings use a fixed dark colour, so a pale secondary brand colour can't make them vanish (the brand colour is now the line under them); times read `3:30 PM` instead of `15:30:00`; the rehearsal dinner's time now appears
- **Sign-up and Settings**: the "How will you be using" choice, colour themes and light/dark mode can be chosen with the keyboard. They were removed from the tab order, so sign-up could not be completed without a mouse
- **Main menu on computers**: Dashboard, Guests, Budget and the other links had no room and were invisible for most couples' names. They now have their own row under the top bar. The wedding search box and Log Out match the rest of the bar, and page titles no longer touch it
- **Phones**: wide tables and the seating floor plan scroll inside their own box instead of making the whole page scroll sideways; the inspiration board's area filter fits the screen
- **Readable text in all four themes**: small grey text, buttons, status colours and category tags meet the WCAG AA contrast ratio of 4.5:1. The main theme colours are a shade darker as a result. Colours a couple picks for their own printouts and public pages are unchanged
- **Dark mode**: pages that showed light boxes with near-white text (seating chart, ceremony ideas, setup, guides, calendar, wedding party, print center) now follow dark mode, as do native controls such as drop-downs, and text on filled buttons is dark enough to read
- **Wedding JSON import restores everything the export holds.** People, ceremony (timeline, readings), reception (timeline, menu, tables), budget (expenses, limits), honeymoon, branding, rehearsal dinner, marriage license, vendor quotes, inventory and many single fields were silently dropped. Links between rows (guest to table and person, item to bin, task to the task it waits on) are kept. What the wedding already has is never overwritten: blanks are filled, a person with the same name is completed, and a table whose number is taken gets the next free one. Older export files still import. Long notes are no longer cut at 500 characters. No schema change
- **Leaving setup early** no longer breaks the ceremony, reception, honeymoon and setup-wizard forms: saving creates the missing section instead of a server error
- **Budget setup**: choosing another tier replaces only its own untouched suggestions; it used to delete every expense, including ones the couple had entered
- **Budget templates**: the three buttons on the Budget page work, and spending is compared with a limit whether the category was typed, picked or came from a template
- **Editing an expense or vendor** whose category isn't in the list (from a CSV, a template or an older version) no longer changes the category to the first option
- **Task reminders** are marked as sent only when the mail server accepted them, are kept for later while email is off, and are sent again when the due date changes. **Existing installs:** if email was off or failing, reminders already marked as sent stay marked; change the due date to get one
- **Guest emails** report failures instead of "Email sent", and a day-of mailing stops after two failures in a row. Mail connections give up after 15 seconds
- **Custom RSVP answers and guests' notes** can be read: on the questions page, on the guest's edit page and as extra columns at the end of the guest CSV
- **RSVP names** match whatever the capitals and spacing, so a guest no longer ends up on the list twice. The RSVP deadline and message can be changed or removed while the portal is open
- **Embed codes** show up on other websites. Every page forbade being framed, including the ones made for it. Only the embed pages, and the RSVP page while embedding is on, allow it now
- **Clearing a date or time** on the ceremony, reception, budget, vendor, attire, honeymoon, rehearsal and license forms is saved
- **Wedding party page** lists every member, whichever side they are on
- **Seating chart**: moving and rotating tables is saved (the page sent no security token), and a new table never repeats a number in use
- **Tasks**: editing a task no longer erases who it is assigned to. **Generate milestones** no longer fails with a server error
- **Day-of contacts**: importing vendors no longer fails with a server error
- **Downloads** work when names contain non-Latin letters, quotes or slashes
- **Calendar export** (`.ics`) follows the standard: all-day events, escaped text, stable ids
- **CSV imports** accept rows with missing or extra cells
- **Music and gifts** pages list songs and gifts whose moment or event isn't a standard one (from an import) under Other
- **Embedded registry**: an item wanted several times stays listed until all of them are bought
- **Honeymoon packing list**, the **stationery checklist** ticks and **hair and makeup on personal timelines** are shown; a new vendor's website is saved; activity log entries for guest groups and tables are saved
- An inventory item or timeline participant can no longer be linked to a bin or person of another wedding
- The error page appears after a database error instead of failing itself
- **`scripts/backup.sh`** works from any folder, so the documented cron line does; `--restore latest` no longer picks the safety copy made by the previous restore; having no backups is explained

### Upgrade notes
- **Breaking: set a real `SECRET_KEY` before updating** if your install never changed it (for example Docker Compose with no `SECRET_KEY` in `.env`, or an Unraid template install left at `change-me-to-a-random-string`). Otherwise the new version will not start: the log says `Refusing to start`, and the nightly auto-update script, if you use it, rolls the update back. Generate a key with `openssl rand -hex 32`, set it (in `.env`, or in the Unraid container settings) and restart the app. Changing the key signs everyone out once.
- Adds the `inspiration_idea` table with migration `b7e2c4d91a05`. **Existing installs must run `flask db upgrade`** (see INSTALL.md; back up first).
- **Nightly auto-update**: a clone owned by root keeps working. If any of its code is writable by its group or others (for example after Unraid's *New Permissions* tool), or belongs to another account, the update is now refused until that is fixed; the log lists the first offending paths. Run the `chown`/`chmod` commands in INSTALL.md, "Who owns the clone", and switch the cron entry or Unraid User Script to the launcher shown there.

---

## [2.10.0] - 2026-04-06 — Enhanced Data Capture & Template Integration

### Added

#### New Model Fields
- **Wedding**: `phone` field for couple's primary contact number
- **Person**: `name_pronunciation`, `getting_ready_location`, `getting_ready_address`, `getting_ready_time` fields
- **Ceremony**: `venue_rules` (text), `venue_load_in_time` for vendor load-in scheduling
- **CeremonyTimelineItem**: `music` field for per-item music cues during ceremony
- **Reception**: `venue_rules`, `venue_load_in_time`, `after_party_venue`, `after_party_address`, `after_party_start_time`, `after_party_notes`
- **ReceptionTimelineItem**: `announcement_script` for MC/DJ speaking notes
- **BridalPartyMember**: `name_pronunciation` for correct introductions
- **Vendor**: `arrival_time`, `overtime_rate` for day-of coordination
- **WeddingParticipant**: `name_pronunciation`
- **EmergencyKitItem**: new model for user-customizable emergency kit items with category, packed status, and notes

#### Template Updates
- **Ceremony Program**: displays per-item music cues (♩ symbol) in ceremony order
- **Bridal Party**: shows name pronunciation guides next to member names
- **Emergency Kit Checklist**: integrates user's custom EmergencyKitItem records alongside the static checklist
- **Venue Information**: shows venue rules, vendor load-in times, and after-party details
- **Vendor Contacts**: includes arrival time and overtime rate columns
- **Reception Run Sheet**: displays announcement scripts inline with timeline events
- **Personal Timeline**: shows getting-ready location and time in personal note

---

## [2.9.0] - 2026-04-06 — Complete Wedding Day Document Suite & Print Center

### Added

#### Print Center
- **Print Center page** (`/wedding/<id>/print`) - a single hub linking to all 19 printable documents, organized by category (Day-Of Essentials, Ceremony & Reception, People & Vendors, Financial)
- **"Print Center" button** on the wedding dashboard replacing individual print links

#### 14 New Print Templates (all with wedding branding, PDF support)

**Day-Of Essentials:**
- **Ceremony Program** - processional order, readings with full text, ceremony music, officiant details, wedding party by side, ceremony script
- **Music Cue Sheet** - complete playlist organized by moment (processional, first dance, dinner, dancing, etc.) with do-not-play list and checkboxes
- **Guest List** - full guest list with RSVP status, meal choices, dietary restrictions, table assignments, and summary counts (landscape)
- **Tips & Payment Tracker** - vendor tip amounts, envelope status, payment method, with totals row
- **Hair & Makeup Schedule** - time-ordered appointments with stylist contacts, service badges, and style notes

**Coordinator & Vendor Documents:**
- **Wedding Party Info Sheet** - names, roles, contact info, processional order, responsibilities, grouped by side
- **Venue Information Sheet** - ceremony & reception venue details consolidated with addresses, contacts, timing, parking
- **Decor & Setup Plan** - reception theme, centerpieces, lighting, floral arrangements table, and setup instructions from inventory
- **MC/DJ Reception Run Sheet** - reception timeline, key music cues, speeches/toast order, catering and bar details
- **Emergency Kit Checklist** - comprehensive supplies packing list (60+ items across 6 categories: fashion fixes, health, beauty, tools, food, documents)

**Planning & Reference:**
- **Rehearsal Schedule** - rehearsal dinner venue details, ceremony walkthrough order, processional lineup
- **Transportation & Accommodations** - hotel blocks with booking codes, recommended hotels, shuttles, parking, organized by type
- **Contingency/Backup Plans** - all backup plans organized by category (weather, vendor, venue, emergency, etc.)
- **Budget Summary** - budget overview cards (total/estimated/actual/paid/remaining), expenses by category with payment status

### Changed
- Dashboard "Export & Print" section now links to Print Center instead of individual print pages
- Fixed `wedding.date` references to `wedding.wedding_date` across all print templates

---

## [2.8.0] - 2026-04-06 — Beautiful Personalized Print Templates

### Changed
- **Redesigned all 5 print templates** (timeline, seating chart, emergency contacts, vendor contacts, shot list) with elegant wedding-appropriate styling
- **Wedding branding integration** - print templates now use the couple's custom colors (primary, secondary, accent), fonts, and monogram from Wedding Branding settings
- **Elegant typography** - switched from generic Georgia to Palatino/Optima font stack with proper letter-spacing and hierarchy
- **Decorative elements** - ornamental dividers, accent-colored borders, monogram display in headers
- **Contextual design** - seating chart styled as guest-facing display ("Please Find Your Seat"), shot list as a working photographer checklist, emergency contacts as a quick-reference card layout
- **Smart defaults** - templates look beautiful even without branding configured (warm gold/champagne palette)
- **Consistent footer** - simplified footers show couple names and date without "Printed from" branding

---

## [2.7.0] - 2026-04-06 — Server-Side PDF Generation

### Added
- **WeasyPrint PDF generation** for all 8 print-ready pages (timeline, vendor contacts, shot list, emergency contacts, seating chart, inventory bins, inventory all, inventory labels)
- **"Download PDF" button** on all print pages alongside existing "Print" button
- **`?format=pdf` query parameter** on all print routes - append to any print URL to get a PDF download
- WeasyPrint system dependencies in Dockerfile (libpango, libcairo, libharfbuzz, libgdk-pixbuf)

### Changed
- Updated `requirements.txt` with `weasyprint==62.3`
- Updated Dockerfile to install system libraries needed for PDF rendering
- All print routes now use `_render_or_pdf()` helper for consistent HTML/PDF output

---

## [2.6.0] - 2026-04-06 — Comprehensive Import/Export System

### Added

#### CSV Imports (4 modules)
- **Guest CSV import** with file upload - bulk add guests from spreadsheets
- **Vendor CSV import** - batch add vendors from CSV files
- **Task CSV import** - import task lists with flexible date parsing (YYYY-MM-DD, MM/DD/YYYY, etc.)
- **Budget CSV import** - import expenses with auto-creation of budget if needed
- **Sample CSV templates** - downloadable template files with example data for guests, vendors, tasks, and budget
- **"Download Template" buttons** on guests, vendors, tasks, and budget pages

#### CSV Exports (9 new modules)
- **Bridal party export** - name, role, side, contact, responsibilities, gift tracking
- **Registry export** - items, stores, prices, purchase status
- **Music/playlist export** - songs, artists, moments, Spotify URLs
- **Photography shot list export** - categories, descriptions, priority, capture status
- **Attire export** - garments, designers, sizes, fittings
- **Gift tracking export** - events, givers, values, thank-you status
- **Flowers/decor export** - arrangements, recipients, quantities, costs
- **Speeches/toasts export** - speakers, types, order, duration
- **Wedding favors export** - descriptions, quantities, costs, assembly status

#### Full Wedding JSON Export/Import
- **Export entire wedding** as a single JSON file from the dashboard - includes ALL modules (ceremony, reception, honeymoon, guests, vendors, budget, tasks, bridal party, registry, music, photos, flowers, attire, gifts, speeches, favors, tips, contingency plans, accommodations, timeline, hair/makeup, guest groups, inventory, seating tables, vendor communication logs, and more)
- **Import wedding from JSON** - restore or transfer a complete wedding plan between instances
- **Export/Import buttons** on the wedding dashboard

#### UI Updates
- Export CSV buttons added to 9 additional module pages (bridal party, registry, music, photos, attire, gifts, flowers, speeches, favors)
- Import CSV buttons with inline file upload on guests, vendors, tasks, and budget pages
- All import buttons use hidden file inputs for clean UX - click to browse, auto-submit on selection

---

## [2.5.0] - 2026-04-06 — Installation Docs, Deployment Guides & Infrastructure

### Added
- **`.env.example`** - Environment configuration reference with all supported variables and examples for Gmail, Outlook, SendGrid, and Amazon SES
- **`INSTALL.md`** - Comprehensive installation guide covering Docker, local development, production deployment, database backups, and updating
- **`docs/DEPLOYMENT-GUIDES.md`** - Platform-specific deployment guides for Unraid (3 methods), Proxmox (LXC, VM, bare metal), Synology NAS, Kubernetes (full manifests), Raspberry Pi, VPS (DigitalOcean/Linode/Hetzner), TrueNAS Scale, and Docker Swarm
- **`docs/REVERSE-PROXY.md`** - Ready-to-use reverse proxy configurations for Nginx + Let's Encrypt, Traefik (automatic SSL), Caddy (simplest SSL), and Cloudflare Tunnel
- **`scripts/backup.sh`** - Automated database backup and restore script with rotation (keeps last 30 backups), cron-ready
- **`CONTRIBUTING.md`** - Developer guide with local setup, project structure, code style, database migration guidance, and PR process
- **`/health` endpoint** - Returns application and database health status (200 healthy / 503 unhealthy) for monitoring and container orchestration
- **`HEALTHCHECK` in Dockerfile** - Container health monitoring that polls `/health` every 30 seconds
- **Multi-architecture Docker build instructions** - Documentation for building images for amd64, arm64, and armv7 using Docker Buildx
- **Startup SECRET_KEY warning** - Application logs a warning with fix instructions when running with a default insecure secret key

### Changed
- **`docker-compose.yml`** - Added optional `.env` file support (`required: false` for backwards compatibility), SECRET_KEY now reads from environment with fallback
- **`app.py`** - Activated `python-dotenv` (`load_dotenv()`) so `.env` files work for both Docker and local development
- **`README.md`** - Updated Quick Start with git clone and `.env` setup, reorganized documentation section with links to all new guides, added backup instructions
- **`QUICKSTART.md`** - Updated email section to use `.env` instead of editing `docker-compose.yml`, added setup instructions for Outlook, SendGrid, and Amazon SES, updated help links
- **`TROUBLESHOOTING.md`** - Added sections for health check usage, SECRET_KEY warning resolution, and backup/restore documentation
- **`docs/WIKI.md`** - Updated project structure to include new files and directories
- **`.gitignore`** - Added `backups/` directory

---

## [2.4.0] - 2026-03-04 — Social Group Tagging for Smarter Seating

### Added
- **Social Groups field** on guest profiles (comma-separated tags like "Church Group, Work Colleagues")
- **GuestGroup model** with name, color, seat_together flag, and priority (1-10)
- **Group management page** (`/wedding/<id>/guests/groups`): create, delete, bulk-assign guests
- **14 suggested group types**: Church, Work, College, Neighbors, Sports Team, Book Club, etc.
- **Orphan tag detection**: tags on guests without a corresponding group definition show quick-create buttons
- **Remove individual guests** from a group via the group card UI
- **Affinity scoring** in auto-assign algorithm: clusters guests sharing social tags at the same table
- **Group priority levels** (1-10) control clustering strength
- **Same-side bonus**: guests from the same wedding side get a slight affinity boost during table assignment
- Social group tags displayed on seating chart table detail cards and unassigned guest list

### Changed
- Auto-assign algorithm now selects tables by highest affinity score rather than first-fit
- Guest add and edit forms include social groups input
- More Modules page includes Guest Groups link

---

## [2.3.0] - 2026-03-04 — Comprehensive Seating Chart Builder

### Added
- **Table management**: add/edit/delete individual tables or bulk-create up to 50 at once
- **9 table presets**: 48"/60"/72"/84" round, 6ft/8ft banquet, King's table, sweetheart table, custom
- **6 table roles**: head table, sweetheart, King's, VIP/family, kids, general guest
- **Visual floor plan** with drag-and-drop table positioning (positions saved via AJAX)
- **Table shape visualization**: round, rectangular, square, oval, serpentine
- **Color-coded table roles** on floor plan and detail cards
- **Seating preferences system**: define "seat together" or "keep apart" constraints between any two guests
- Priority levels (1-10) and notes field for each preference
- **Constraint violation detection** displayed on seating chart page
- **Auto-assign algorithm** using Union-Find (disjoint sets):
  - Groups guests by household
  - Automatically groups plus-ones with their hosts
  - Merges groups from "together" preferences
  - Honors "apart" constraints by preventing co-assignment
  - Assigns kids to kids tables, family to VIP tables
  - Two strategies: "Balanced" (fill evenly) and "Grouped" (keep sides together)
  - Reports unplaceable guests when capacity is insufficient
- **Bulk assign** with guest selection checkboxes and table dropdown
- **Per-guest assignment dropdown** in unassigned guest list
- **Clear all assignments** button with confirmation
- **Unassign individual guests** from table detail cards
- **Stats dashboard**: tables, total seats, attending, assigned, unassigned, spare seats
- **Print seating chart** view for day-of reference
- **SeatingPreference model** (guest_id, other_guest_id, preference_type, priority, notes)
- **TABLE_SIZE_REFERENCE** and **TABLE_ROLES** reference data

### Changed
- SeatingTable model now includes `table_size` and `table_role` fields
- Seating chart template completely rewritten from scratch

---

## [2.2.0] - 2026-03-04 — 100 Wedding Planner Improvements

### Added — New Modules & Features
- **Online RSVP Portal** with public token-based access (no login required for guests)
- **Shareable read-only wedding dashboard** via unique token link
- **Vendor communication log** with date, type, and notes tracking
- **Vendor quote comparison** page for comparing quotes side-by-side
- **Speeches & toasts management** with speaker, type, duration, and order
- **Wedding favors tracking** with per-item cost, quantity, assembly status
- **Vow writing workspace** with drafts and version tracking
- **Ceremony script builder** for officiants/self-written ceremonies
- **Budget templates** (small $10k / medium $25k / large $50k wedding presets)
- **Payment schedule** with due dates, amounts, and overdue tracking
- **Processional order visualization** for ceremony lineup
- **Reception calculators**: bar estimator, dance floor size, postage cost
- **Invitation wording templates** with traditional and modern options
- **Stationery checklist** for invitation suite tracking
- **Guest meal summary** report for caterers
- **Music playlist stats**: total duration, genre breakdown, Spotify URL support
- **Calendar view** aggregating all wedding dates and deadlines
- **Activity log** tracking all changes across modules
- **Global search** across guests, vendors, tasks, expenses
- **CSV export** for guests, expenses, and vendors
- **iCal export** for tasks and deadlines
- **Print-ready pages**: timeline, vendor contacts, emergency contacts, photography shot list
- **Hotel welcome bags** tracking for out-of-town guests
- **Emergency contacts** page for day-of coordination

### Added — Template & UI Enhancements
- Enhanced task form with priority levels and category selection
- Task filtering by status, priority, and category
- Vendor notes page for per-vendor documentation
- Budget view shows category breakdowns with visual bars
- Guest list shows dietary restrictions and meal choices inline
- Music list includes genre, artist, and request source fields
- Reception edit form includes floor plan and layout options

### Changed
- All templates updated for consistent navigation and styling
- Dashboard shows richer statistics across all modules
- More Modules page reorganized with all new module links
- Base template includes activity logging hooks

---

## [2.1.0] - 2026-03-03 — Planning Milestones & Financial Tracking

### Added
- Planning milestones with target dates and completion tracking
- Contingency plans for weather, vendor no-shows, and emergencies
- Tipping tracker with suggested amounts and actual tips paid
- Gift tracking with thank-you note status
- Vendor contract detail fields (contract date, signed status, terms)
- Category budget limits with over-budget warnings
- Hotel welcome bags module for guest hospitality

---

## [2.0.0] - 2026-03-03 — Covered-By Field & Budget Aggregation

### Added
- "Covered by" field on expenses for tracking items paid by parents, sponsors, etc.
- Cross-module cost aggregation: vendor deposits, attire costs, and gifts roll into budget totals

### Fixed
- Budget tracking now correctly sums costs across all modules, not just direct expenses

---

## [1.9.0] - 2026-03-03 — Individual Timelines

### Added
- Per-participant timeline/itinerary views showing each person's schedule for the day
- Automatic timeline generation based on ceremony and reception events

---

## [1.8.0] - 2026-03-02 — Comprehensive Module CRUD

### Added
- Complete CRUD operations for all 13 modules
- Ceremony timeline builder with second-level precision
- Reception timeline with music and activity scheduling

---

## [1.7.0] - 2026-03-02 — User Accounts & Roles

### Added
- User account system with three role types: professional planner, friend helper, self-planner
- Role-based access and UI customization
- Production-ready Docker configuration with built-in SQLite

### Fixed
- Missing routes and dead code cleanup
- Security issues in form handling

---

## [1.0.0] - Initial Release

### Added
- 13 core wedding planning modules
- Traditional elements library (15+ ceremonies and customs)
- Email reminder system for task deadlines
- Docker-based deployment
- Multi-wedding support
