import json
import threading
import time

from .db import log_event
from .notify import build_message, format_template, send_channel

RETRY_DELAYS = [30, 120, 600]


def compute_urls(app_config, switch):
    base = app_config.get("BASE_URL", "").rstrip("/")
    if not base:
        return f"/checkin/{switch['checkin_token']}", f"/s/{switch['public_token']}"
    return f"{base}/checkin/{switch['checkin_token']}", f"{base}/s/{switch['public_token']}"


def compose_text(cfg, switch, event_type, checkin_url, status_url):
    if cfg.get("template"):
        return format_template(cfg["template"], {
            "name": switch["name"],
            "note": switch["note"],
            "message": switch["message"],
            "event": event_type,
            "checkin_url": checkin_url,
            "status_url": status_url,
        })
    return build_message(switch, event_type, checkin_url=checkin_url, status_url=status_url)


def enqueue_notification(conn, switch, event_type, app_config, now=None, channel_ids=None):
    now = time.time() if now is None else now
    checkin_url, status_url = compute_urls(app_config, switch)
    rows = conn.execute(
        """SELECT c.* FROM channels c
           JOIN switch_channels sc ON sc.channel_id = c.id
           WHERE sc.switch_id = ?""",
        (switch["id"],),
    ).fetchall()
    if channel_ids is not None:
        wanted = set(channel_ids)
        rows = [r for r in rows if r["id"] in wanted]
    out = []
    for ch in rows:
        cfg = json.loads(ch["config_json"] or "{}")
        text = compose_text(cfg, switch, event_type, checkin_url, status_url)
        cur = conn.execute(
            """INSERT INTO deliveries
               (switch_id, channel_id, channel_name, kind, event_type, status, attempts, max_attempts,
                next_attempt_at, response, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 'pending', 0, 4, ?, '', ?, ?)""",
            (switch["id"], ch["id"], ch["name"], ch["kind"], event_type, now, now, now),
        )
        out.append({
            "id": cur.lastrowid,
            "channel_id": ch["id"],
            "kind": ch["kind"],
            "config": cfg,
            "text": text,
            "event_type": event_type,
        })
    return out


def _mark_triggered_and_queue(conn, switch_id, now, app_config, to_send):
    conn.execute(
        """UPDATE switches SET state = 'triggered', triggered_at = COALESCE(triggered_at, ?),
           last_remind_at = ?, acked_at = NULL WHERE id = ?""",
        (now, now, switch_id),
    )
    log_event(conn, switch_id, "triggered", "deadline and grace expired, switch triggered", now)
    fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (switch_id,)).fetchone()
    to_send.extend(enqueue_notification(conn, fresh, "triggered", app_config, now))


def step_engine(db, app_config, now=None):
    now = time.time() if now is None else now
    to_send = []
    with db.lock() as conn:
        rows = conn.execute("SELECT * FROM switches WHERE state != 'paused'").fetchall()
        for sw in rows:
            if sw["state"] == "armed" and now >= sw["next_due_at"]:
                if sw["grace_seconds"] > 0 and now < sw["next_due_at"] + sw["grace_seconds"]:
                    grace_ends = sw["next_due_at"] + sw["grace_seconds"]
                    conn.execute(
                        "UPDATE switches SET state = 'grace', grace_ends_at = ?, grace_notified = 1 WHERE id = ?",
                        (grace_ends, sw["id"]),
                    )
                    log_event(conn, sw["id"], "grace_started", f"deadline missed, grace until {int(grace_ends)}", now)
                    fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (sw["id"],)).fetchone()
                    to_send.extend(enqueue_notification(conn, fresh, "grace_started", app_config, now))
                else:
                    _mark_triggered_and_queue(conn, sw["id"], now, app_config, to_send)
            elif sw["state"] == "grace":
                grace_ends = sw["next_due_at"] + sw["grace_seconds"]
                if now >= grace_ends:
                    _mark_triggered_and_queue(conn, sw["id"], now, app_config, to_send)
            elif sw["state"] == "triggered":
                remind = sw["remind_seconds"]
                last_ref = sw["last_remind_at"] or sw["triggered_at"] or now
                if not sw["acked_at"] and remind > 0 and now - last_ref >= remind:
                    conn.execute("UPDATE switches SET last_remind_at = ? WHERE id = ?", (now, sw["id"]))
                    log_event(conn, sw["id"], "reminder", "periodic reminder while triggered", now)
                    fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (sw["id"],)).fetchone()
                    to_send.extend(enqueue_notification(conn, fresh, "reminder", app_config, now))

        pending = conn.execute(
            "SELECT * FROM deliveries WHERE status = 'pending' AND next_attempt_at <= ? ORDER BY id LIMIT 50",
            (now,),
        ).fetchall()
        seen = {x["id"] for x in to_send}
        for d in pending:
            if d["id"] in seen:
                continue
            ch = conn.execute("SELECT * FROM channels WHERE id = ?", (d["channel_id"],)).fetchone()
            if ch is None:
                conn.execute(
                    "UPDATE deliveries SET status = 'failed', response = 'channel deleted', updated_at = ? WHERE id = ?",
                    (now, d["id"]),
                )
                continue
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (d["switch_id"],)).fetchone()
            if sw is None:
                continue
            cfg = json.loads(ch["config_json"] or "{}")
            checkin_url, status_url = compute_urls(app_config, sw)
            text = compose_text(cfg, sw, d["event_type"], checkin_url, status_url)
            to_send.append({
                "id": d["id"], "channel_id": ch["id"], "kind": ch["kind"],
                "config": cfg, "text": text, "event_type": d["event_type"],
            })

    for item in to_send:
        ok, code, snippet = send_channel(item["kind"], item["config"], item["text"], timeout=app_config.get("HTTP_TIMEOUT", 10))
        with db.lock() as conn:
            d = conn.execute("SELECT * FROM deliveries WHERE id = ?", (item["id"],)).fetchone()
            if d is None:
                continue
            attempts = d["attempts"] + 1
            if ok:
                conn.execute(
                    "UPDATE deliveries SET status = 'success', attempts = ?, http_status = ?, response = ?, updated_at = ? WHERE id = ?",
                    (attempts, code, snippet, now, d["id"]),
                )
            else:
                status = "failed" if attempts >= d["max_attempts"] else "pending"
                delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
                next_at = now if status == "failed" else now + delay
                conn.execute(
                    """UPDATE deliveries SET status = ?, attempts = ?, http_status = ?, response = ?,
                       next_attempt_at = ?, updated_at = ? WHERE id = ?""",
                    (status, attempts, code, snippet, next_at, now, d["id"]),
                )
    return len(to_send)


class Scheduler:
    def __init__(self, db, app_config, tick_seconds=1.0):
        self.db = db
        self.app_config = app_config
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="deadswitch-scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self):
        while not self._stop.is_set():
            try:
                step_engine(self.db, self.app_config)
            except Exception:
                pass
            self._stop.wait(self.tick_seconds)
