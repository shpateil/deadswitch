import json
import os
import secrets
import time
from functools import wraps
from pathlib import Path

from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for

from .db import Database, log_event, row_to_dict
from .engine import Scheduler, enqueue_notification, step_engine
from .notify import send_channel

MIN_INTERVAL = 10
MAX_INTERVAL = 365 * 24 * 3600


def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("DS_SECRET_KEY"),
        ADMIN_PASSWORD=os.environ.get("DS_PASSWORD"),
        DB_PATH=os.environ.get("DS_DB_PATH", str(Path(app.instance_path) / "deadswitch.db")),
        BASE_URL=os.environ.get("DS_BASE_URL", ""),
        HTTP_TIMEOUT=int(os.environ.get("DS_HTTP_TIMEOUT", "10")),
        SCHEDULER=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if config:
        app.config.update(config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    # persistent secret key across restarts
    secret_file = Path(app.instance_path) / ".secret_key"
    if not app.config["SECRET_KEY"]:
        if secret_file.exists():
            app.config["SECRET_KEY"] = secret_file.read_text().strip()
        else:
            app.config["SECRET_KEY"] = secrets.token_hex(32)
            secret_file.write_text(app.config["SECRET_KEY"])
            secret_file.chmod(0o600)

    # admin password: env DS_PASSWORD on first init, otherwise random written to instance/initial_password.txt
    generated_pw_file = Path(app.instance_path) / "initial_password.txt"
    initial_pw = app.config["ADMIN_PASSWORD"]
    if not initial_pw:
        if generated_pw_file.exists():
            initial_pw = generated_pw_file.read_text().strip()
        else:
            initial_pw = secrets.token_urlsafe(12)
            generated_pw_file.write_text(initial_pw + "\n")
            generated_pw_file.chmod(0o600)
    app.config["ADMIN_PASSWORD"] = initial_pw

    db = Database(app.config["DB_PATH"])
    app.extensions["deadswitch_db"] = db

    # store admin password digest in meta so env override is not required on each boot
    with db.lock() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'admin_password'").fetchone()
        if row is None:
            import hashlib
            digest = hashlib.sha256(app.config["ADMIN_PASSWORD"].encode()).hexdigest()
            conn.execute("INSERT INTO meta (key, value) VALUES ('admin_password', ?)", (digest,))
        elif os.environ.get("DS_PASSWORD"):
            import hashlib
            env_digest = hashlib.sha256(os.environ["DS_PASSWORD"].encode()).hexdigest()
            if env_digest != row["value"]:
                conn.execute("UPDATE meta SET value = ? WHERE key = 'admin_password'", (env_digest,))

    def check_password(pw):
        import hashlib
        digest = hashlib.sha256(pw.encode()).hexdigest()
        with db.lock() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'admin_password'").fetchone()
        return bool(row) and secrets.compare_digest(digest, row["value"])

    app.extensions["check_password"] = check_password

    if app.config["SCHEDULER"]:
        sched = Scheduler(db, app.config, tick_seconds=app.config.get("TICK_SECONDS", 1.0))
        sched.start()
        app.extensions["scheduler"] = sched

    def current_user_ok():
        if session.get("auth"):
            return True
        header = request.headers.get("Authorization", "")
        if header.startswith("Bearer "):
            token = header[7:].strip()
            # master bearer token = admin password
            if token and check_password(token):
                return True
        return False

    @app.before_request
    def guard():
        g.db = db
        open_exact = {"login", "login_post", "public_switch", "public_checkin", "public_status_api", "static", "healthz"}
        if request.endpoint in open_exact:
            return None
        if request.endpoint and request.endpoint.startswith("public_api_"):
            return None
        if current_user_ok():
            return None
        if request.path.startswith("/api/") or request.path.startswith("/internal/"):
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        return redirect(url_for("login", next=request.path))

    def _serialize_switch(conn, sw):
        channels = [r["channel_id"] for r in conn.execute(
            "SELECT channel_id FROM switch_channels WHERE switch_id = ?", (sw["id"],)
        ).fetchall()]
        d = row_to_dict(sw)
        d["channel_ids"] = channels
        d["checkin_url"] = url_for("public_checkin", token=sw["checkin_token"], _external=True)
        d["checkin_api_url"] = url_for("public_api_checkin", token=sw["checkin_token"], _external=True)
        d["status_url"] = url_for("public_switch", token=sw["public_token"], _external=True)
        return d

    def _parse_interval(data, key, default=None):
        val = data.get(key, default)
        if val is None:
            raise ValueError(f"{key} is required")
        val = int(val)
        return val

    def _validate_switch_payload(data, partial=False):
        out = {}
        if not partial or "name" in data:
            name = str(data.get("name", "")).strip()
            if not name or len(name) > 80:
                raise ValueError("name must be 1..80 chars")
            out["name"] = name
        for k in ("note", "message"):
            if not partial or k in data:
                out[k] = str(data.get(k, "")).strip()[:2000]
        if not partial or "interval_seconds" in data:
            interval = _parse_interval(data, "interval_seconds", MIN_INTERVAL)
            if not (MIN_INTERVAL <= interval <= MAX_INTERVAL):
                raise ValueError(f"interval_seconds must be {MIN_INTERVAL}..{MAX_INTERVAL}")
            out["interval_seconds"] = interval
        if not partial or "grace_seconds" in data:
            grace = _parse_interval(data, "grace_seconds", 0)
            if not (0 <= grace <= MAX_INTERVAL):
                raise ValueError("grace_seconds out of range")
            out["grace_seconds"] = grace
        if not partial or "remind_seconds" in data:
            remind = _parse_interval(data, "remind_seconds", 3600)
            if not (0 <= remind <= MAX_INTERVAL):
                raise ValueError("remind_seconds out of range")
            out["remind_seconds"] = remind
        if "channel_ids" in data:
            ids = data["channel_ids"] or []
            if not isinstance(ids, list):
                raise ValueError("channel_ids must be a list")
            out["channel_ids"] = [int(x) for x in ids]
        return out

    @app.get("/login")
    def login():
        if session.get("auth"):
            return redirect(url_for("index"))
        return render_template("login.html", error=request.args.get("error") == "1")

    @app.post("/login")
    def login_post():
        if check_password(request.form.get("password", "")):
            session["auth"] = True
            nxt = request.args.get("next") or request.form.get("next") or "/"
            if not str(nxt).startswith("/") or str(nxt).startswith("//"):
                nxt = "/"
            return redirect(nxt)
        return redirect(url_for("login", error=1))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    def index():
        return render_template("index.html")

    # ---------------- switches api ----------------

    @app.get("/api/switches")
    def api_list_switches():
        with db.lock() as conn:
            rows = conn.execute("SELECT * FROM switches ORDER BY id DESC").fetchall()
            return jsonify([_serialize_switch(conn, r) for r in rows])

    @app.post("/api/switches")
    def api_create_switch():
        data = request.get_json(silent=True) or {}
        try:
            clean = _validate_switch_payload(data)
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        now = time.time()
        grace = clean.get("grace_seconds", 0)
        with db.lock() as conn:
            # verify channel ids exist
            for cid in clean.get("channel_ids", []):
                if not conn.execute("SELECT 1 FROM channels WHERE id = ?", (cid,)).fetchone():
                    return jsonify({"ok": False, "error": f"channel {cid} not found"}), 400
            cur = conn.execute(
                """INSERT INTO switches
                   (name, note, message, interval_seconds, grace_seconds, remind_seconds,
                    state, last_checkin_at, next_due_at, grace_ends_at,
                    checkin_token, public_token, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'armed', ?, ?, ?, ?, ?, ?)""",
                (
                    clean["name"], clean.get("note", ""), clean.get("message", ""),
                    clean["interval_seconds"], grace, clean.get("remind_seconds", 3600),
                    now, now + clean["interval_seconds"], now + clean["interval_seconds"] + grace,
                    secrets.token_urlsafe(18), secrets.token_urlsafe(18), now,
                ),
            )
            sid = cur.lastrowid
            for cid in clean.get("channel_ids", []):
                conn.execute("INSERT INTO switch_channels (switch_id, channel_id) VALUES (?, ?)", (sid, cid))
            log_event(conn, sid, "created", f"switch '{clean['name']}' created", now)
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            return jsonify({"ok": True, "switch": _serialize_switch(conn, sw)}), 201

    @app.get("/api/switches/<int:sid>")
    def api_get_switch(sid):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            out = _serialize_switch(conn, sw)
            out["events"] = [row_to_dict(r) for r in conn.execute(
                "SELECT * FROM events WHERE switch_id = ? ORDER BY id DESC LIMIT 50", (sid,)
            ).fetchall()]
            out["deliveries"] = [row_to_dict(r) for r in conn.execute(
                "SELECT id, channel_id, channel_name, kind, event_type, status, attempts, max_attempts, http_status, response, created_at, updated_at FROM deliveries WHERE switch_id = ? ORDER BY id DESC LIMIT 30",
                (sid,),
            ).fetchall()]
            return jsonify(out)

    @app.patch("/api/switches/<int:sid>")
    def api_update_switch(sid):
        data = request.get_json(silent=True) or {}
        try:
            clean = _validate_switch_payload(data, partial=True)
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        now = time.time()
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            fields, params = [], []
            for k in ("name", "note", "message", "interval_seconds", "grace_seconds", "remind_seconds"):
                if k in clean:
                    fields.append(f"{k} = ?")
                    params.append(clean[k])
            if "channel_ids" in clean:
                for cid in clean["channel_ids"]:
                    if not conn.execute("SELECT 1 FROM channels WHERE id = ?", (cid,)).fetchone():
                        return jsonify({"ok": False, "error": f"channel {cid} not found"}), 400
                conn.execute("DELETE FROM switch_channels WHERE switch_id = ?", (sid,))
                for cid in clean["channel_ids"]:
                    conn.execute("INSERT INTO switch_channels (switch_id, channel_id) VALUES (?, ?)", (sid, cid))
            if "interval_seconds" in clean and sw["state"] == "armed":
                fields.extend(["next_due_at = ?", "grace_ends_at = ?"])
                params.extend([sw["last_checkin_at"] + clean["interval_seconds"], sw["last_checkin_at"] + clean["interval_seconds"] + clean.get("grace_seconds", sw["grace_seconds"])])
            if fields:
                params.append(sid)
                conn.execute(f"UPDATE switches SET {', '.join(fields)} WHERE id = ?", params)
            log_event(conn, sid, "updated", "configuration changed", now)
            fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            return jsonify({"ok": True, "switch": _serialize_switch(conn, fresh)})

    @app.delete("/api/switches/<int:sid>")
    def api_delete_switch(sid):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            conn.execute("DELETE FROM switches WHERE id = ?", (sid,))
            return jsonify({"ok": True})

    def _apply_checkin(conn, sw, source):
        now = time.time()
        conn.execute(
            """UPDATE switches SET state = 'armed', last_checkin_at = ?, next_due_at = ?,
               grace_ends_at = ?, paused_remaining = NULL, triggered_at = NULL, acked_at = NULL,
               last_remind_at = NULL, grace_notified = 0 WHERE id = ?""",
            (now, now + sw["interval_seconds"], now + sw["interval_seconds"] + sw["grace_seconds"], sw["id"]),
        )
        log_event(conn, sw["id"], "checkin", f"checked in via {source}", now)
        return conn.execute("SELECT * FROM switches WHERE id = ?", (sw["id"],)).fetchone()

    @app.post("/api/switches/<int:sid>/checkin")
    def api_checkin(sid):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            fresh = _apply_checkin(conn, sw, "dashboard")
            return jsonify({"ok": True, "switch": _serialize_switch(conn, fresh)})

    @app.post("/api/switches/<int:sid>/pause")
    def api_pause(sid):
        now = time.time()
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            if sw["state"] == "paused":
                rem = sw["paused_remaining"] if sw["paused_remaining"] is not None else sw["interval_seconds"]
                conn.execute(
                    "UPDATE switches SET state = 'armed', next_due_at = ?, grace_ends_at = ?, paused_remaining = NULL WHERE id = ?",
                    (now + rem, now + rem + sw["grace_seconds"], sid),
                )
                log_event(conn, sid, "resumed", "switch resumed from pause", now)
            else:
                rem = max(0.0, sw["next_due_at"] - now) if sw["state"] == "armed" else 0.0
                conn.execute(
                    "UPDATE switches SET state = 'paused', paused_remaining = ? WHERE id = ?",
                    (rem, sid),
                )
                log_event(conn, sid, "paused", "switch paused (will not fire while paused)", now)
            fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            return jsonify({"ok": True, "switch": _serialize_switch(conn, fresh)})

    @app.post("/api/switches/<int:sid>/ack")
    def api_ack(sid):
        now = time.time()
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            # ack silences reminders without resetting timer; checkin re-arms
            if sw["state"] == "triggered":
                conn.execute("UPDATE switches SET acked_at = ? WHERE id = ?", (now, sid))
                log_event(conn, sid, "acked", "alert acknowledged, reminders silenced until next check-in", now)
            fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            return jsonify({"ok": True, "switch": _serialize_switch(conn, fresh)})

    @app.post("/api/switches/<int:sid>/rotate")
    def api_rotate(sid):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            conn.execute(
                "UPDATE switches SET checkin_token = ?, public_token = ? WHERE id = ?",
                (secrets.token_urlsafe(18), secrets.token_urlsafe(18), sid),
            )
            log_event(conn, sid, "rotated", "check-in and public links regenerated", time.time())
            fresh = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            return jsonify({"ok": True, "switch": _serialize_switch(conn, fresh)})

    @app.post("/api/switches/<int:sid>/test")
    def api_test_delivery(sid):
        data = request.get_json(silent=True) or {}
        now = time.time()
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE id = ?", (sid,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            cids = data.get("channel_ids")
            items = enqueue_notification(conn, sw, "test", app.config, now, channel_ids=cids)
        # run just these deliveries right now via step_engine
        step_engine(db, app.config, now=now)
        with db.lock() as conn:
            out = []
            for it in items:
                d = conn.execute("SELECT status, attempts, http_status, response FROM deliveries WHERE id = ?", (it["id"],)).fetchone()
                out.append(row_to_dict(d))
            log_event(conn, sid, "test_sent", f"test delivery to {len(items)} channel(s)", now)
        return jsonify({"ok": all(r["status"] == "success" for r in out) if out else False, "results": out})

    # ---------------- channels api ----------------

    @app.get("/api/channels")
    def api_channels():
        with db.lock() as conn:
            rows = conn.execute("SELECT * FROM channels ORDER BY id DESC").fetchall()
            out = []
            for r in rows:
                d = row_to_dict(r)
                cfg = json.loads(d.pop("config_json") or "{}")
                if cfg.get("bot_token"):
                    tok = cfg["bot_token"]
                    cfg["bot_token_masked"] = tok[:4] + "..." + tok[-4:] if len(tok) > 8 else "***"
                    cfg["has_bot_token"] = True
                    del cfg["bot_token"]
                if cfg.get("token"):
                    cfg["has_token"] = True
                    del cfg["token"]
                d["config"] = cfg
                out.append(d)
            return jsonify(out)

    def _validate_channel_payload(data, partial=False):
        out = {}
        if not partial or "name" in data:
            name = str(data.get("name", "")).strip()
            if not name or len(name) > 80:
                raise ValueError("channel name must be 1..80 chars")
            out["name"] = name
        if not partial or "kind" in data:
            kind = data.get("kind")
            if kind not in ("webhook", "telegram", "ntfy"):
                raise ValueError("kind must be webhook, telegram or ntfy")
            out["kind"] = kind
        if "config" in data:
            cfg = data["config"]
            if not isinstance(cfg, dict):
                raise ValueError("config must be an object")
            out["config"] = cfg
        return out

    @app.post("/api/channels")
    def api_create_channel():
        data = request.get_json(silent=True) or {}
        try:
            clean = _validate_channel_payload(data)
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        cfg = clean.get("config", {})
        if clean["kind"] == "webhook" and not str(cfg.get("url", "")).startswith(("http://", "https://")):
            return jsonify({"ok": False, "error": "webhook config.url required"}), 400
        if clean["kind"] == "telegram" and (not cfg.get("bot_token") or not cfg.get("chat_id")):
            return jsonify({"ok": False, "error": "telegram config.bot_token and chat_id required"}), 400
        if clean["kind"] == "ntfy" and not cfg.get("topic"):
            return jsonify({"ok": False, "error": "ntfy config.topic required"}), 400
        with db.lock() as conn:
            cur = conn.execute(
                "INSERT INTO channels (name, kind, config_json, created_at) VALUES (?, ?, ?, ?)",
                (clean["name"], clean["kind"], json.dumps(cfg), time.time()),
            )
            return jsonify({"ok": True, "id": cur.lastrowid}), 201

    @app.patch("/api/channels/<int:cid>")
    def api_update_channel(cid):
        data = request.get_json(silent=True) or {}
        try:
            clean = _validate_channel_payload(data, partial=True)
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        with db.lock() as conn:
            ch = conn.execute("SELECT * FROM channels WHERE id = ?", (cid,)).fetchone()
            if not ch:
                return jsonify({"ok": False, "error": "not found"}), 404
            cfg = json.loads(ch["config_json"] or "{}")
            if "config" in clean:
                new_cfg = clean["config"]
                if "bot_token" not in new_cfg and cfg.get("bot_token"):
                    new_cfg["bot_token"] = cfg["bot_token"]
                if "token" not in new_cfg and cfg.get("token"):
                    new_cfg["token"] = cfg["token"]
                cfg = new_cfg
            kind = clean.get("kind", ch["kind"])
            name = clean.get("name", ch["name"])
            conn.execute(
                "UPDATE channels SET name = ?, kind = ?, config_json = ? WHERE id = ?",
                (name, kind, json.dumps(cfg), cid),
            )
            return jsonify({"ok": True})

    @app.delete("/api/channels/<int:cid>")
    def api_delete_channel(cid):
        with db.lock() as conn:
            conn.execute("DELETE FROM channels WHERE id = ?", (cid,))
            return jsonify({"ok": True})

    @app.post("/api/channels/<int:cid>/test")
    def api_test_channel(cid):
        with db.lock() as conn:
            ch = conn.execute("SELECT * FROM channels WHERE id = ?", (cid,)).fetchone()
            if not ch:
                return jsonify({"ok": False, "error": "not found"}), 404
            text = f"TEST: deadswitch channel '{ch['name']}'\nIf you see this, delivery works."
        ok, code, body = send_channel(ch["kind"], json.loads(ch["config_json"] or "{}"), text, timeout=app.config["HTTP_TIMEOUT"])
        return jsonify({"ok": ok, "http_status": code, "response": body[:300]})

    # ---------------- misc / settings / events ----------------

    @app.get("/api/events")
    def api_events():
        limit = min(int(request.args.get("limit", 50)), 200)
        with db.lock() as conn:
            rows = conn.execute(
                """SELECT e.*, s.name AS switch_name FROM events e
                   LEFT JOIN switches s ON s.id = e.switch_id
                   ORDER BY e.id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
            return jsonify([row_to_dict(r) for r in rows])

    @app.get("/api/overview")
    def api_overview():
        with db.lock() as conn:
            switches = [_serialize_switch(conn, r) for r in conn.execute("SELECT * FROM switches ORDER BY id DESC").fetchall()]
            counts = {"armed": 0, "grace": 0, "triggered": 0, "paused": 0}
            for s in switches:
                counts[s["state"]] = counts.get(s["state"], 0) + 1
            channels = conn.execute("SELECT COUNT(*) AS c FROM channels").fetchone()["c"]
            pending_deliveries = conn.execute("SELECT COUNT(*) AS c FROM deliveries WHERE status = 'pending'").fetchone()["c"]
            recent_events = [row_to_dict(r) for r in conn.execute(
                """SELECT e.*, s.name AS switch_name FROM events e
                   LEFT JOIN switches s ON s.id = e.switch_id ORDER BY e.id DESC LIMIT 25"""
            ).fetchall()]
            return jsonify({
                "now": time.time(),
                "switches": switches,
                "counts": counts,
                "channel_count": channels,
                "pending_deliveries": pending_deliveries,
                "events": recent_events,
            })

    @app.post("/api/password")
    def api_change_password():
        data = request.get_json(silent=True) or {}
        cur_pw = str(data.get("current", ""))
        new_pw = str(data.get("password", ""))
        if not check_password(cur_pw):
            return jsonify({"ok": False, "error": "wrong current password"}), 403
        if len(new_pw) < 4:
            return jsonify({"ok": False, "error": "password too short (min 4)"}), 400
        import hashlib
        with db.lock() as conn:
            conn.execute("UPDATE meta SET value = ? WHERE key = 'admin_password'", (hashlib.sha256(new_pw.encode()).hexdigest(),))
        return jsonify({"ok": True})

    # ---------------- public endpoints ----------------

    @app.get("/s/<token>")
    def public_switch(token):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE public_token = ?", (token,)).fetchone()
            if not sw:
                abort(404)
            return render_template("public_status.html", sw=_public_view(sw))

    @app.get("/s/<token>.json")
    def public_status_api(token):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE public_token = ?", (token,)).fetchone()
            if not sw:
                abort(404)
            return jsonify(_public_view(sw))

    @app.get("/checkin/<token>")
    def public_checkin(token):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE checkin_token = ?", (token,)).fetchone()
            if not sw:
                abort(404)
            fresh = _apply_checkin(conn, sw, "link")
            status_url = url_for("public_switch", token=fresh["public_token"])
            next_due = fresh["next_due_at"]
        return render_template("checkin_result.html", name=sw["name"], status_url=status_url, next_due=next_due)

    @app.post("/api/public/<token>/checkin")
    def public_api_checkin(token):
        with db.lock() as conn:
            sw = conn.execute("SELECT * FROM switches WHERE checkin_token = ?", (token,)).fetchone()
            if not sw:
                return jsonify({"ok": False, "error": "not found"}), 404
            fresh = _apply_checkin(conn, sw, "public link")
            return jsonify({"ok": True, "state": fresh["state"], "next_due_at": fresh["next_due_at"]})

    def _public_view(sw):
        return {
            "name": sw["name"],
            "state": sw["state"],
            "last_checkin_at": sw["last_checkin_at"],
            "next_due_at": sw["next_due_at"],
            "grace_ends_at": sw["next_due_at"] + sw["grace_seconds"],
            "grace_seconds": sw["grace_seconds"],
            "interval_seconds": sw["interval_seconds"],
        }

    @app.get("/favicon.ico")
    def favicon():
        return redirect("/static/favicon.png")

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    return app


def make_prod_app():
    return create_app({"SCHEDULER": os.environ.get("DS_NO_SCHEDULER") != "1"})
