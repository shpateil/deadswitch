# deadswitch

a dead man's switch service: if you stop checking in, it fires.

you arm a timer, set an interval and an optional grace period, attach delivery
channels (webhook, telegram bot, ntfy) and write the message that gets sent when
you go silent. keep checking in via the dashboard, a secret link, a phone
shortcut or cron. miss the deadline and grace window, and the alerts go out.

![dashboard](docs/dashboard.png)

## features

- **armed -> grace -> triggered -> paused** state machine persisted in sqlite
- **grace period** warns before the full alert fires
- **reminders** keep pinging while triggered until you check in or acknowledge
- **delivery channels**: generic webhook (discord webhooks auto-mapped to `content`), telegram bot messages, ntfy push topics
- **retries with backoff**: failed deliveries retry at 30s, 2m, 10m (4 attempts total)
- **custom message templates** per channel (`{name}`, `{event}`, `{message}`, `{checkin_url}`, `{status_url}`)
- **secret links**:
  - `/checkin/<token>` (GET page or POST `/api/public/<token>/checkin`) resets the timer with zero auth, so cron jobs, phone shortcuts and friends can confirm you are alive
  - `/s/<token>` read-only public status page (never shows private notes or your pre-written alert message) plus `/s/<token>.json`
  - rotate both links in one click if leaked
- **bearer auth** for automation: `Authorization: Bearer <admin password>`
- **dark minimal ui**, live second-by-second timers, filters, activity feed, local fonts, no external cdn calls

## quick start

```bash
python -m venv venv
./venv/bin/pip install -r requirements.txt
DS_PASSWORD='your-strong-password' DS_BASE_URL='http://localhost:8150' ./venv/bin/python run.py
```

open `http://127.0.0.1:8150`.

- port: `PORT` (default `8150`), bind address: `HOST` (default `127.0.0.1`)
- database: `DS_DB_PATH` (default `./instance/deadswitch.db`)
- password: set `DS_PASSWORD` in env, or let the app generate one and read it from `instance/initial_password.txt` on first start. change it anytime in settings.

## docker

```bash
# edit DS_PASSWORD in docker-compose.yml first
docker compose up -d --build
```

## production (gunicorn + systemd)

**run with a single worker** (or `python run.py` / single process) so only one
scheduler thread drives timers. concurrency inside a worker is handled by threads.

```bash
./venv/bin/gunicorn -b 127.0.0.1:8150 -w 1 --threads 8 deadswitch.wsgi:app
```

systemd unit example:

```ini
[Unit]
Description=deadswitch
After=network.target

[Service]
WorkingDirectory=/opt/deadswitch
Environment=DS_DB_PATH=/var/lib/deadswitch/deadswitch.db
Environment=DS_BASE_URL=https://switch.example.com
Environment=DS_PASSWORD=change-me
ExecStart=/opt/deadswitch/venv/bin/gunicorn -b 127.0.0.1:8150 -w 1 --threads 8 deadswitch.wsgi:app
Restart=always

[Install]
WantedBy=multi-user.target
```

## api

all `/api/...` endpoints require either the session cookie or `Authorization: Bearer <password>` except the public ones listed below.

| method | path | description |
|---|---|---|
| GET | `/api/switches` | list switches |
| POST | `/api/switches` | create switch (`name`, `interval_seconds`, `grace_seconds`, `remind_seconds`, `message`, `note`, `channel_ids`) |
| GET | `/api/switches/<id>` | switch details + last 50 events + last 30 deliveries |
| PATCH | `/api/switches/<id>` | partial update |
| DELETE | `/api/switches/<id>` | delete switch |
| POST | `/api/switches/<id>/checkin` | check in and reset timer |
| POST | `/api/switches/<id>/pause` | toggle pause / resume |
| POST | `/api/switches/<id>/ack` | silence reminders without resetting timer |
| POST | `/api/switches/<id>/rotate` | regenerate check-in and public tokens |
| POST | `/api/switches/<id>/test` | send immediate test alert to attached channels |
| GET / POST | `/api/channels` | list / create channels |
| PATCH / DELETE | `/api/channels/<id>` | update / delete channel |
| POST | `/api/channels/<id>/test` | test a single channel right now |
| GET | `/api/overview` | aggregate counts, switches, recent events |
| GET | `/api/events` | global activity log |

public (no auth):

- `GET /s/<public_token>` and `GET /s/<public_token>.json` — read-only status
- `GET /checkin/<checkin_token>` — resets timer and shows confirmation page
- `POST /api/public/<checkin_token>/checkin` — resets timer, returns JSON

## notes on public status

public status pages expose only: name, state, timestamps, interval and grace.
they never expose your `note`, your pre-written `message`, your channel configs
or your check-in token. if a public link leaks, rotate it in switch details.

## tests

```bash
pip install -r requirements-dev.txt pytest
python -m pytest -v
```

## license

MIT
