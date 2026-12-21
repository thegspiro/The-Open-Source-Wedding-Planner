# Installation Guide

This guide covers every way to install and run Wedding Organizer.

## Table of Contents

- [Quick Start (Docker)](#quick-start-docker)
- [Environment Configuration](#environment-configuration)
- [Local Development (Without Docker)](#local-development-without-docker)
- [Production Deployment](#production-deployment)
- [Database Backups](#database-backups)
- [Updating](#updating)
- [Platform-Specific Guides](#platform-specific-guides)

---

## Quick Start (Docker)

The fastest way to get running. Requires [Docker](https://docs.docker.com/get-docker/) and Docker Compose v2.17+ (included with Docker Desktop, or install the [Compose plugin](https://docs.docker.com/compose/install/linux/)).

> **Check your version:** `docker compose version` - you need v2.17.0 or later for the optional `.env` file support. If you're on an older version, see [Older Docker Compose versions](#older-docker-compose-versions) below.

```bash
# Clone the repository
git clone https://github.com/thegspiro/the-open-source-wedding-planner.git
cd the-open-source-wedding-planner

# Copy and configure environment
cp .env.example .env
# Edit .env and set a secure SECRET_KEY (see below)

# Start the application
docker-compose up -d
```

Access at: **http://localhost:4345**

### Generate a Secret Key

You must set `SECRET_KEY` in `.env` before running the container. If it is unset, or still one of the example values from this repository, the container refuses to start and logs `Refusing to start`. Running `python app.py` for development only logs a warning.

```bash
# Option 1: Python
python3 -c "import secrets; print(secrets.token_hex(32))"

# Option 2: OpenSSL
openssl rand -hex 32
```

Copy the output into your `.env` file as `SECRET_KEY=<generated-value>`.

---

## Environment Configuration

All configuration is done via environment variables. Copy `.env.example` to `.env` and edit:

```bash
cp .env.example .env
```

### Required Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `SECRET_KEY` | Flask session signing key. Required: the container will not start with an example value | none |
| `SECRET_KEY_FILE` | Path to a file holding the key, for Docker secrets (for example `/run/secrets/secret_key`). Used when `SECRET_KEY` is unset, empty or an example value (such as `docker-compose.yml`'s fallback); surrounding whitespace is stripped, and an unreadable file stops the app | none |

### Optional: Email (SMTP)

Enable automated task reminders and guest emails:

| Variable | Description | Example |
|----------|-------------|---------|
| `SMTP_HOST` | SMTP server hostname | `smtp.gmail.com` |
| `SMTP_PORT` | SMTP server port | `587` |
| `SMTP_USER` | SMTP username/email | `you@gmail.com` |
| `SMTP_PASSWORD` | SMTP password or app password | `abcd-efgh-ijkl-mnop` |
| `FROM_EMAIL` | Sender email address | `you@gmail.com` |

**Gmail setup:**
1. Enable 2FA at https://myaccount.google.com/security
2. Generate an app password at https://myaccount.google.com/apppasswords
3. Use the 16-character app password as `SMTP_PASSWORD`

**Other providers:** See `.env.example` for Outlook, Amazon SES, and SendGrid examples.

---

## Local Development (Without Docker)

### Prerequisites

- Python 3.10 or later
- pip

### Setup

```bash
# Clone the repository
git clone https://github.com/thegspiro/the-open-source-wedding-planner.git
cd the-open-source-wedding-planner

# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # Linux/macOS
# venv\Scripts\activate   # Windows

# Install dependencies
pip install -r requirements.txt

# Copy environment config
cp .env.example .env
# Edit .env with your SECRET_KEY

# Run the application
python app.py
```

Access at: **http://localhost:4345**

The SQLite database is automatically created at `instance/wedding_organizer.db`.

### Running with Gunicorn (Production-like)

```bash
gunicorn --bind 0.0.0.0:4345 --workers 2 --threads 2 app:app
```

---

## Production Deployment

### Security Checklist

Before exposing to the internet:

- [ ] Generate and set a strong `SECRET_KEY`
- [ ] Set up a reverse proxy with SSL/TLS (see [docs/REVERSE-PROXY.md](docs/REVERSE-PROXY.md))
- [ ] Configure automated backups (see [Database Backups](#database-backups))
- [ ] Restrict port 4345 to the reverse proxy only (don't expose directly)
- [ ] Review firewall rules

### Reverse Proxy / SSL

For HTTPS and custom domains, put a reverse proxy in front of the application. We provide ready-to-use configurations for:

- **Nginx** + Let's Encrypt
- **Traefik** (automatic SSL)
- **Caddy** (simplest SSL)
- **Cloudflare Tunnel** (no port forwarding needed)

See **[docs/REVERSE-PROXY.md](docs/REVERSE-PROXY.md)** for full configurations.

### Health Check

The application exposes a `/health` endpoint that returns:
- `200 OK` with `{"status": "healthy", "database": "connected"}` when running normally
- `503 Service Unavailable` when the database is unreachable

The Docker image includes a built-in `HEALTHCHECK` that polls this endpoint every 30 seconds.

---

## Database Backups

### Manual Backup

```bash
# Copy the database file
cp instance/wedding_organizer.db backups/wedding_organizer_$(date +%Y%m%d).db
```

### Automated Backup Script

A backup script is included at `scripts/backup.sh`:

```bash
# Make it executable
chmod +x scripts/backup.sh

# Create a backup
./scripts/backup.sh

# Backup to a custom directory
./scripts/backup.sh /mnt/backups

# Restore from the latest backup
./scripts/backup.sh --restore latest

# Restore from a specific backup
./scripts/backup.sh --restore backups/wedding_organizer_20260101_020000.db
```

### Automated Daily Backups (cron)

```bash
# Edit crontab
crontab -e

# Add this line for daily backups at 2 AM
0 2 * * * /path/to/the-open-source-wedding-planner/scripts/backup.sh /path/to/backups
```

### Docker Volume Backup

```bash
# Backup the Docker volume directly
docker cp wedding-organizer:/app/instance/wedding_organizer.db ./backup.db

# Or tar the entire instance directory
tar czf wedding-backup-$(date +%Y%m%d).tar.gz instance/
```

---

## Updating

### Docker

```bash
# Pull the latest changes and build the new image (the app keeps running)
git pull
docker-compose build

# Stop the app and back up the database
docker-compose stop
./scripts/backup.sh

# Record migration history if the database has none (does nothing otherwise)
docker-compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer python scripts/baseline_migrations.py

# Apply schema changes, then start the new version
docker-compose run --rm -T -e SKIP_DB_CREATE_ALL=1 -e SKIP_REMINDER_THREAD=1 wedding-organizer flask db upgrade
docker-compose up -d
```

### Local

```bash
git pull
pip install -r requirements.txt

# Stop the application, then back up the database
./scripts/backup.sh

# Record migration history if the database has none, then apply schema changes
SKIP_DB_CREATE_ALL=1 SKIP_REMINDER_THREAD=1 python scripts/baseline_migrations.py
SKIP_DB_CREATE_ALL=1 SKIP_REMINDER_THREAD=1 flask db upgrade

# Start the application
```

**Why this order:** the app runs `db.create_all()` every time it starts. That creates new tables but never adds columns to existing ones, and it records nothing about migrations. Migrations therefore run before the new version starts, with `SKIP_DB_CREATE_ALL=1` so that importing the app doesn't create the very tables a migration is about to create. `SKIP_REMINDER_THREAD=1` stops these one-off commands from starting the background reminder sender, which otherwise processes due reminders as soon as the app is imported.

**Why the baseline step:** a database that has only ever been set up by the app's startup has no migration history, so `flask db upgrade` would start again from the first migration and fail with `table ... already exists`. `scripts/baseline_migrations.py` tests each migration revision on a copy of the database. It records the oldest one from which `flask db upgrade` succeeds, produces the current schema and keeps every row. Apart from that one record, it never writes to the database. If the database already has migration history it does nothing.

If it reports **"No revision could be proven safe"**, it has changed nothing. Don't run `flask db upgrade`. Go back to the version you were running (`git checkout ORIG_HEAD`, then `docker-compose up -d --build`) and open an issue with its output. This happens with databases first created before August 2026 and updated since.

### Automatic Nightly Updates (Docker Compose)

For a Docker Compose deployment from a git clone, `scripts/auto-update.sh` can do the update above for you on a schedule. Each run:

1. Checks GitHub for new commits on `main`, and exits if there are none.
2. Pulls the new code and builds the new image while the current version keeps running.
3. Stops the app, has SQLite roll back anything a crash left unfinished (a hot `-journal`), and copies the database to `backups/wedding_organizer_pre_update_<timestamp>.db` (readable only by the user running the script).
4. Runs `scripts/baseline_migrations.py`, then `flask db upgrade`, before the new version starts.
5. Starts the new version and waits for its health check to pass.

The script finds the database the same way the app does: it reads `DATABASE_URL` from the running container (default `sqlite:///wedding_organizer.db`, in `/app/instance`) and maps that path to the host through the container's volume mounts. It refuses to update if the database is not SQLite, is not on a mounted volume, or cannot be found.

If any step fails, or the new version does not become healthy, the script puts back the previous code and the backed-up database and restarts the previous version. The database as it was after the failed attempt is kept as `backups/wedding_organizer_failed_update_<timestamp>.db`. The database is only restored once the app is confirmed stopped; if it cannot be stopped, nothing is restored and the run exits with status `2`.

To run it every night at 3 am with cron:

```bash
chmod +x scripts/auto-update.sh
crontab -e
# add:
0 3 * * * /path/to/wedding-organizer/scripts/auto-update.sh
```

On Unraid, use the User Scripts plugin instead (see [Unraid](docs/DEPLOYMENT-GUIDES.md#automatic-nightly-updates-on-unraid)). Cron uses the server's time zone.

Every run is logged to `logs/auto-update.log`. The script **skips** the update and logs why if:

- tracked files in the clone have local changes (so they are not overwritten),
- the clone is not on `main`, or has commits that are not on GitHub's `main`,
- the app is not running, or its database cannot be located as described above,
- the user running the script cannot write the database file or its folder, so a rollback could not restore it (the container runs as root, so these may belong to root; run the script as root or as their owner),
- the new version would open a different database than the running app (for example `DATABASE_URL` in `.env` was changed but the app not yet restarted; restart it first),
- a previous run is still in progress,
- or updating to the same commit already failed once (see below).

Exit status `0` means up to date, updated, or skipped because the app was stopped. `1` means the update was refused or rolled back, and the previous version is running. `2` means the rollback itself failed, or the script found something it could not safely resolve, and the app needs attention.

**Failed updates are not retried.** After a rollback the script writes the failed commit to `.auto-update.failed` in the clone, and later runs skip that commit until newer commits arrive on `main`. To retry the same commit sooner, delete `.auto-update.failed`.

**Interrupted runs are recovered.** While an update is in progress the script records the previous commit and the backup in `.auto-update.state`. If the run is stopped (for example the server reboots), the next run finds that file and rolls back to the previous version and backup before doing anything else. If the file is damaged, or the checkout has changed since (another branch, local edits or another commit), the script stops with status `2` and leaves everything as it is; check the app and database by hand, then delete the file. A rollback restores the database only once, so if a run has to retry restarting the previous version, changes saved in between are kept. Before restoring, a rollback also removes any migration container that a killed run left running (`docker compose stop` does not stop these one-off containers; the script labels them `org.wedding-organizer.auto-update`). If an update fails or is interrupted before the app was stopped, the old version keeps serving, and recovery only puts the previous code and image back around it, without stopping it; if that fails (for example the disk is full), the script exits `2` and keeps `.auto-update.state` for the next run. Before restoring the backup over a failed update's database, the script must keep a verified copy of that database (`wedding_organizer_failed_update_<timestamp>.db`); if it cannot, it exits `2` and leaves the database as it is.

If the log says no running container was found while the app is running, it was started under a different Compose project name than the clone's directory name. Set `COMPOSE_PROJECT_NAME` to that name for the script (run `docker ps --format '{{.Label "com.docker.compose.project"}}' --filter name=wedding-organizer` to see it).

Optional settings, as environment variables: `AUTO_UPDATE_BACKUP_DIR`, `AUTO_UPDATE_LOG`, `AUTO_UPDATE_HEALTH_TIMEOUT` (seconds, default `180`), `AUTO_UPDATE_HEALTH_INTERVAL` (seconds, default `5`) and `AUTO_UPDATE_LOCK`. The script prevents overlapping runs with `flock` where it is installed, and otherwise with a lock directory, `.auto-update.lock.d`. Set `AUTO_UPDATE_LOCK=mkdir` to always use the lock directory.

> **Note:** Tracking `main` means every merged change is deployed by the next morning. Changes made through the app in the minute or two around 3 am may be lost if an update is rolled back. They remain in the `failed_update` copy.

The script runs code from the clone as the user that schedules it (often `root`), so the clone should be owned by that user and not writable by anyone else. If the log reports `dubious ownership`, git has found that the clone belongs to a different user. Fix the ownership rather than telling git to trust the directory, for example as root:

```bash
chown -R root:root /path/to/wedding-organizer
chmod -R go-w /path/to/wedding-organizer
```

---

## Platform-Specific Guides

Detailed guides for running on specific platforms:

| Platform | Guide |
|----------|-------|
| **Docker** (standalone) | This file (above) |
| **Unraid** | [docs/DEPLOYMENT-GUIDES.md - Unraid](docs/DEPLOYMENT-GUIDES.md#unraid) |
| **Proxmox** | [docs/DEPLOYMENT-GUIDES.md - Proxmox](docs/DEPLOYMENT-GUIDES.md#proxmox) |
| **Synology NAS** | [docs/DEPLOYMENT-GUIDES.md - Synology](docs/DEPLOYMENT-GUIDES.md#synology-nas) |
| **Kubernetes** | [docs/DEPLOYMENT-GUIDES.md - Kubernetes](docs/DEPLOYMENT-GUIDES.md#kubernetes) |
| **Raspberry Pi** | [docs/DEPLOYMENT-GUIDES.md - Raspberry Pi](docs/DEPLOYMENT-GUIDES.md#raspberry-pi) |
| **VPS (DigitalOcean, Linode, etc.)** | [docs/DEPLOYMENT-GUIDES.md - VPS](docs/DEPLOYMENT-GUIDES.md#vps-digitalocean-linode-hetzner) |

---

## Docker Commands Reference

```bash
# Start
docker-compose up -d

# Stop
docker-compose down

# View logs
docker-compose logs -f

# View logs (last 100 lines)
docker-compose logs --tail=100

# Restart
docker-compose restart

# Rebuild after code changes
docker-compose up -d --build

# Check health status
docker inspect --format='{{.State.Health.Status}}' wedding-organizer

# Shell into container
docker exec -it wedding-organizer /bin/bash
```

---

## Troubleshooting

See **[TROUBLESHOOTING.md](TROUBLESHOOTING.md)** for common issues and fixes.

### Common Issues

**Port 4345 already in use:**
```bash
# Change the port mapping in docker-compose.yml
ports:
  - "8080:4345"  # Access at http://localhost:8080
```

**Permission denied on instance/ directory:**
```bash
# Fix ownership
sudo chown -R 1000:1000 instance/
```

**Container won't start:**
```bash
# Check logs for errors
docker-compose logs wedding-organizer

# Verify .env file exists and is valid
cat .env
```

**Older Docker Compose versions:**

If you're on Docker Compose < v2.17, the `required: false` syntax in `docker-compose.yml` won't work. Either:
- Upgrade Docker Compose: `sudo apt install docker-compose-plugin` (Linux) or update Docker Desktop
- Or create an empty `.env` file: `touch .env`
- Or remove the `env_file` block from `docker-compose.yml` and set variables directly in the `environment` section

---

## Building Multi-Architecture Images

The default `docker-compose up --build` builds for your current platform. To build images that run on multiple architectures (e.g., ARM for Raspberry Pi, AMD64 for PCs):

### Using Docker Buildx

```bash
# Create a buildx builder (first time only)
docker buildx create --name multiarch --use

# Build and push a multi-arch image
docker buildx build \
  --platform linux/amd64,linux/arm64,linux/arm/v7 \
  -t yourdockerhubuser/wedding-organizer:latest \
  --push .
```

### Supported Architectures

| Architecture | Platforms |
|-------------|-----------|
| `linux/amd64` | Standard PCs, most VPS, Intel/AMD servers |
| `linux/arm64` | Raspberry Pi 4/5 (64-bit OS), Apple Silicon, ARM servers |
| `linux/arm/v7` | Raspberry Pi 3, older ARM boards (32-bit) |

The `python:3.11-slim` base image supports all three architectures natively.

### Using a Pre-Built Image

A `linux/amd64` image is published to GitHub Container Registry each time a change to `main` passes CI:

- `ghcr.io/thegspiro/the-open-source-wedding-planner:latest`: the newest build
- `ghcr.io/thegspiro/the-open-source-wedding-planner:sha-<commit>`: a specific commit

To use it instead of building from source:

```yaml
# In docker-compose.yml, replace "build: ." with:
services:
  wedding-organizer:
    image: ghcr.io/thegspiro/the-open-source-wedding-planner:latest
    # ... rest of config
```

To update, run `docker-compose pull` in place of `docker-compose build`, then follow the rest of [Updating](#updating). Pulling a new image does not migrate the database by itself. For other architectures, or an image of your own, build and push with Buildx as shown above.
