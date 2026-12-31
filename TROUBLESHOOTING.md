# Troubleshooting Guide

Common issues, edge cases, and their solutions.

---

## Startup Issues

### Container exits with "Refusing to start" (SECRET_KEY)

**Symptom:** The container stops right after starting, and its log contains `SECRET_KEY is unset or a published default ... Refusing to start`.

**Cause:** `SECRET_KEY` is unset, or is one of the example values published in this repository (`.env.example`, the fallback in `docker-compose.yml`, or the Unraid template's former `change-me-to-a-random-string`). Anyone can read those, so login sessions signed with them could be forged.

**Fix:** Generate a key with `openssl rand -hex 32` (or `python3 -c "import secrets; print(secrets.token_hex(32))"`), set it as `SECRET_KEY` (in `.env` for Docker Compose, or in the container's settings on Unraid), and start the container again. Everyone is signed out once. Keep the same key from then on.

With Docker secrets (`SECRET_KEY_FILE`), check that the secret holds a real key. If the log says `SECRET_KEY_FILE is set to ... could not be read`, the file isn't mounted at that path, or the container can't read it.

---

## Database & Migration Issues

### New columns not appearing after code update

**Symptom:** `OperationalError: no such column` errors after updating to a new version.

**Cause:** SQLAlchemy's `db.create_all()` creates new tables but does **not** add columns to existing tables. If a model gains a new field (e.g., `social_groups` on Guest, `table_role` on SeatingTable), existing databases won't have the column.

**Fix (recommended):** Apply the pending migrations with the app stopped, as described in [INSTALL.md → Updating](INSTALL.md#updating):

```bash
# Option A: Apply migrations (preserves all data)
docker-compose stop
./scripts/backup.sh
docker-compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer python scripts/baseline_migrations.py
docker-compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer flask db upgrade
docker-compose up -d
```

Without Docker, run the same two commands directly: `SKIP_DB_CREATE_ALL=1 SKIP_REMINDER_THREAD=1 python scripts/baseline_migrations.py`, then `SKIP_DB_CREATE_ALL=1 SKIP_REMINDER_THREAD=1 flask db upgrade`.

```bash
# Option B: Delete and recreate (loses all data)
rm instance/wedding_organizer.db
docker-compose restart
```

> **Legacy note:** Before Flask-Migrate was available, missing columns had to be added with manual `ALTER TABLE` statements. This is no longer necessary -- `flask db upgrade` handles schema changes automatically.

### `table ... already exists` when running `flask db upgrade`

**Symptom:** `flask db upgrade` fails on the first migration with `OperationalError: table traditional_element already exists` (or another table name).

**Cause:** The database was set up by the app's startup (`db.create_all()`), which creates tables but records no migration history. Alembic therefore thinks no migration has run and tries to create everything again.

**Fix:** Stop the app, back up the database, and record the matching revision with the baseline tool, then upgrade:

```bash
docker-compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer python scripts/baseline_migrations.py
docker-compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer flask db upgrade
```

Add `--dry-run` to the first command to see what it would record without recording it. If it reports "No revision could be proven safe", it changed nothing; see [INSTALL.md → Updating](INSTALL.md#updating).

Do not run `flask db stamp head` by hand. If the database is missing columns that later migrations add, stamping it as fully migrated hides them for good, and the app fails later with `no such column`.

### Database locked errors

**Symptom:** `OperationalError: database is locked`

**Cause:** SQLite allows only one writer at a time. Concurrent requests during heavy use can cause locking.

**Fix:** This is rare in single-user scenarios. If it persists, restart the container:
```bash
docker-compose restart
```

---

## Seating Chart Issues

### Auto-assign places no guests

**Symptom:** Running auto-assign completes but no guests are assigned.

**Possible causes:**
1. **No attending guests**: Only guests with `rsvp_status = 'accepted'` AND `attending_reception = True` are considered. Check guest RSVP statuses.
2. **"Only unassigned" checked**: If all attending guests are already assigned, nothing happens. Uncheck the option or clear assignments first.
3. **No tables exist**: Tables must be created before auto-assign can work.

### Auto-assign reports "could not be placed"

**Symptom:** Flash message says certain guests could not be placed.

**Cause:** Total table capacity is less than the number of attending guests, or "keep apart" constraints make placement impossible.

**Fix:** Add more tables or increase table capacities. Review "keep apart" preferences for conflicts.

### Floor plan positions not saving

**Symptom:** Dragging tables on the floor plan resets on page reload.

**Cause:** The drag-and-drop uses an AJAX POST to save positions. If the request fails silently (network issue, CSRF, etc.), positions won't persist.

**Fix:** Check browser console for errors. Ensure JavaScript is enabled. Try refreshing and dragging again.

### Constraint violations showing incorrectly

**Symptom:** "Seat Together" violations appear for guests who ARE at the same table.

**Cause:** The violation check compares `assigned_table_id` values. If guests were recently moved, the page may need a refresh.

**Fix:** Refresh the seating chart page.

---

## Reception Calculators

### Calculator shows wrong estimates or errors

**Symptom:** Bar calculator or other reception calculators show 0 or error.

**Cause:** The `expected_guest_count` field on the reception may be `None` (not set). The code defaults to 100 guests as a fallback, but if reception itself doesn't exist, calculators won't load.

**Fix:** Set the expected guest count on the Reception edit page. If the reception module hasn't been created, visit the Reception page first.

**Technical detail:** The fallback chain is:
```python
guest_count = (wedding.reception.expected_guest_count
               if wedding.reception and wedding.reception.expected_guest_count
               else None) or 100
```

---

## Guest Management

### Social group tags not matching group definitions

**Symptom:** The "Tags Without Group Definitions" section shows tags that look the same as defined groups.

**Cause:** Tag matching is exact and case-sensitive. "Church group" and "Church Group" are treated as different tags. Leading/trailing spaces in comma-separated lists also cause mismatches.

**Fix:** Edit the guest's social groups field to ensure exact spelling matches the group name. The system strips whitespace around commas, but the group name itself must match exactly.

### Bulk CSV import missing fields

**Symptom:** Imported guests are missing social_groups, household_group, or other newer fields.

**Cause:** The CSV import expects specific column headers. Newer fields may not be included in older CSV templates.

**Fix:** Ensure CSV headers include: `social_groups`, `household_group`, `meal_choice`, `dietary_restrictions`.

---

## RSVP Portal

### RSVP link not working

**Symptom:** Public RSVP link returns 404 or shows "RSVP Disabled."

**Cause:**
1. RSVP must be enabled on the wedding settings.
2. The token in the URL must match the wedding's `public_token`.

**Fix:** Check that the wedding has a valid `public_token` and that RSVP is enabled.

### Guest not found on RSVP portal

**Symptom:** Guest enters their name but the portal says "not found."

**Cause:** Name matching is case-insensitive but must be an exact match. Nicknames, middle names, or spelling variations won't match.

**Fix:** Advise guests to enter their name exactly as it appears on the invitation. The planner can also pre-populate email addresses for lookup.

---

## Email Reminders

### Reminders not sending

**Symptom:** Task reminders aren't being received.

**Cause:** Email SMTP settings may not be configured, or the background reminder thread failed to start.

**Fix:**
1. Verify SMTP settings in `docker-compose.yml` (see QUICKSTART.md)
2. Check container logs: `docker-compose logs -f`
3. Ensure tasks have due dates set (reminders fire 3 days before)

---

## Print / Export

### Print pages look wrong

**Symptom:** Print-ready pages (timeline, seating, contacts) have broken formatting when printed.

**Fix:** Use the browser's print function (Ctrl+P / Cmd+P). The CSS includes `@media print` styles. For best results:
- Use Chrome or Firefox
- Set margins to "Minimum" or "None"
- Enable "Background graphics" for colored elements

### CSV export has encoding issues

**Symptom:** Names with accents or special characters appear garbled in Excel.

**Fix:** The CSV is exported as UTF-8. When opening in Excel:
1. Use "Import from Text/CSV" (not double-click)
2. Select "UTF-8" encoding
3. Choose comma delimiter

---

## General Issues

### I forgot my password

If email and `APP_URL` are set up (see INSTALL.md), use **Forgot your password?** on the log in page. Otherwise, or if the email doesn't arrive, create a reset link on the server. Reset emails are only sent through a mail server with a trusted certificate, so with a self-signed one the log shows `CERTIFICATE_VERIFY_FAILED` and you need this command:

```bash
docker exec -e SKIP_REMINDER_THREAD=1 wedding-organizer flask reset-password you@example.com
```

Replace `wedding-organizer` with your container's name if it differs. On Unraid you can open the container's console and run the part from `flask` on, with `SKIP_REMINDER_THREAD=1` in front. The command prints a link that works once, within an hour. If it prints only a path, open that path on the address you normally use. Anyone with the link can set the password, so don't share it more widely than you need to.

Changing a password signs that account out on every other device.

### Date/time fields cause errors

**Symptom:** Submitting a form with date or time fields causes a 500 error.

**Cause:** Date fields expect `YYYY-MM-DD` format and time fields expect `HH:MM`. Non-standard formats or empty strings where dates are required will cause `strptime` parsing failures.

**Fix:** Use the browser's native date/time pickers. If entering manually, use the exact format: `2026-06-15` for dates, `14:30` for times.

### Numbers showing as None in templates

**Symptom:** Budget totals, counts, or calculations display "None" instead of 0.

**Cause:** Numeric database fields default to `NULL` when not set. Templates that display these directly without a fallback will show "None".

**Fix:** This has been addressed in most places with `or 0` fallbacks. If you encounter a new instance, the template fix is:
```jinja2
{{ value or 0 }}
```

### Application won't start in Docker

**Symptom:** Container exits immediately or shows import errors.

**Fix:**
```bash
# Rebuild the container
docker-compose up -d --build

# Check logs for specific error
docker-compose logs -f
```

### Checking application health

The application exposes a `/health` endpoint for monitoring:

```bash
# Check health from the host
curl http://localhost:4345/health

# Check Docker's built-in health status
docker inspect --format='{{.State.Health.Status}}' wedding-organizer
```

**Healthy response:** `{"status": "healthy", "database": "connected"}`
**Unhealthy response:** `{"status": "unhealthy", "database": "...error..."}` (HTTP 503)

### SECRET_KEY warning in logs

**Symptom:** Logs show `WARNING: Using default SECRET_KEY. This is insecure for production!`

**Cause:** You're running with the default secret key, which is insecure.

**Fix:**
```bash
# Generate a secure key
python3 -c "import secrets; print(secrets.token_hex(32))"

# Copy .env.example and set the key
cp .env.example .env
# Edit .env and paste your generated key as SECRET_KEY=...

# Restart
docker-compose restart
```

---

## Backups & Data Recovery

### Creating and restoring backups

A backup script is included at `scripts/backup.sh`:

```bash
# Make executable (first time only)
chmod +x scripts/backup.sh

# Create a backup
./scripts/backup.sh

# Restore from the latest backup
./scripts/backup.sh --restore latest

# Restore from a specific file
./scripts/backup.sh --restore backups/wedding_organizer_20260101_020000.db
```

### Automating daily backups

```bash
# Add to crontab for daily backups at 2 AM
crontab -e
0 2 * * * /path/to/the-open-source-wedding-planner/scripts/backup.sh
```

The script keeps the last 30 backups and automatically cleans up older ones.

---

## Performance Notes

- **SQLite limitations**: SQLite is single-writer. For weddings with 500+ guests, operations may feel slow during concurrent edits. This is expected for the target use case (1-2 concurrent planners).
- **Floor plan with many tables**: Dragging becomes less responsive with 30+ tables. The floor plan area has a fixed size; consider using the table detail cards for large events.
- **Auto-assign algorithm**: The Union-Find + affinity scoring algorithm runs in roughly O(n * t) time where n = number of guest groups and t = number of tables. For typical weddings (200 guests, 20 tables), this completes instantly.
