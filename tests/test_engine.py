import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from deadswitch.db import Database, log_event
from deadswitch.engine import step_engine


class WebhookSink:
    def __init__(self, fail_times=0, status=200):
        self.received = []
        self.fail_remaining = fail_times
        self.status = status
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                sink.received.append((self.path, dict(self.headers), raw))
                code = 500 if sink.fail_remaining > 0 else sink.status
                if sink.fail_remaining > 0:
                    sink.fail_remaining -= 1
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/hook"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def sink():
    s = WebhookSink()
    yield s
    s.stop()


@pytest.fixture
def setup_sw(tmp_path):
    db = Database(str(tmp_path / "engine.db"))
    cfg = {"BASE_URL": "http://localhost:8150", "HTTP_TIMEOUT": 2}
    return db, cfg


def insert_channel(db, kind="webhook", config=None):
    import json as j
    with db.lock() as c:
        cur = c.execute(
            "INSERT INTO channels (name, kind, config_json, created_at) VALUES (?, ?, ?, ?)",
            ("ch", kind, j.dumps(config or {}), time.time()),
        )
        return cur.lastrowid


def insert_switch(db, channel_ids, interval=10, grace=20, remind=100):
    now = time.time()
    with db.lock() as c:
        cur = c.execute(
            """INSERT INTO switches
               (name, note, message, interval_seconds, grace_seconds, remind_seconds,
                state, last_checkin_at, next_due_at, grace_ends_at, checkin_token, public_token, created_at)
               VALUES (?, '', 'call my family', ?, ?, ?, 'armed', ?, ?, ?, 'ctok', 'ptok', ?)""",
            ("proof of life", interval, grace, remind, now, now + interval, now + interval + grace, now),
        )
        sid = cur.lastrowid
        for cid in channel_ids:
            c.execute("INSERT INTO switch_channels (switch_id, channel_id) VALUES (?, ?)", (sid, cid))
        return sid, now


def get_state(db, sid):
    with db.lock() as c:
        return c.execute("SELECT state FROM switches WHERE id = ?", (sid,)).fetchone()["state"]


def test_armed_to_grace_to_triggered(setup_sw, sink):
    db, cfg = setup_sw
    cid = insert_channel(db, config={"url": sink.url})
    sid, t0 = insert_switch(db, [cid], interval=10, grace=20)

    step_engine(db, cfg, now=t0 + 9)
    assert get_state(db, sid) == "armed"
    assert len(sink.received) == 0

    step_engine(db, cfg, now=t0 + 11)
    assert get_state(db, sid) == "grace"
    assert len(sink.received) == 1
    assert b"GRACE PERIOD" in sink.received[0][2]

    step_engine(db, cfg, now=t0 + 15)
    assert len(sink.received) == 1

    step_engine(db, cfg, now=t0 + 35)
    assert get_state(db, sid) == "triggered"
    assert len(sink.received) == 2
    assert b"SWITCH TRIGGERED" in sink.received[-1][2]
    assert b"call my family" in sink.received[-1][2]


def test_no_grace_fires_immediately(setup_sw, sink):
    db, cfg = setup_sw
    cid = insert_channel(db, config={"url": sink.url})
    sid, t0 = insert_switch(db, [cid], interval=10, grace=0)
    step_engine(db, cfg, now=t0 + 10.5)
    assert get_state(db, sid) == "triggered"
    assert len(sink.received) == 1


def test_paused_never_fires(setup_sw, sink):
    db, cfg = setup_sw
    cid = insert_channel(db, config={"url": sink.url})
    sid, t0 = insert_switch(db, [cid], interval=10, grace=0)
    with db.lock() as c:
        c.execute("UPDATE switches SET state = 'paused' WHERE id = ?", (sid,))
    step_engine(db, cfg, now=t0 + 999999)
    assert get_state(db, sid) == "paused"
    assert len(sink.received) == 0


def test_reminders_and_ack(setup_sw, sink):
    db, cfg = setup_sw
    cid = insert_channel(db, config={"url": sink.url})
    sid, t0 = insert_switch(db, [cid], interval=10, grace=0, remind=100)
    step_engine(db, cfg, now=t0 + 10)
    step_engine(db, cfg, now=t0 + 50)
    assert len(sink.received) == 1
    step_engine(db, cfg, now=t0 + 111)
    assert len(sink.received) == 2
    with db.lock() as c:
        c.execute("UPDATE switches SET acked_at = ? WHERE id = ?", (t0 + 112, sid))
    step_engine(db, cfg, now=t0 + 9999)
    assert len(sink.received) == 2


def test_failed_delivery_retries_and_recovers(setup_sw):
    db, cfg = setup_sw
    flaky = WebhookSink(fail_times=2)
    try:
        cid = insert_channel(db, config={"url": flaky.url})
        sid, t0 = insert_switch(db, [cid], interval=10, grace=0, remind=100000)
        step_engine(db, cfg, now=t0 + 10)
        with db.lock() as c:
            d = c.execute("SELECT * FROM deliveries WHERE switch_id = ?", (sid,)).fetchone()
            assert d["status"] == "pending" and d["attempts"] == 1

        step_engine(db, cfg, now=t0 + 20)
        assert len(flaky.received) == 1

        step_engine(db, cfg, now=t0 + 41)
        assert len(flaky.received) == 2
        step_engine(db, cfg, now=t0 + 200)
        assert len(flaky.received) == 3
        with db.lock() as c:
            d = c.execute("SELECT * FROM deliveries WHERE switch_id = ?", (sid,)).fetchone()
            assert d["status"] == "success" and d["attempts"] == 3
    finally:
        flaky.stop()


def test_webhook_and_ntfy_and_telegram_payloads(monkeypatch):
    import deadswitch.notify as n
    calls = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def getcode(self): return 200
        def read(self, n=1024): return b'{"ok":true}'

    def fake_urlopen(req, timeout=10):
        calls.append((req.full_url, dict(req.header_items()), req.data))
        return Resp()

    monkeypatch.setattr(n.urllib.request, "urlopen", fake_urlopen)
    ok, code, _ = n.send_channel("webhook", {"url": "https://discord.com/api/webhooks/1/abc"}, "hello")
    assert ok and json.loads(calls[-1][2]) == {"content": "hello"}

    ok, _, _ = n.send_channel("webhook", {"url": "https://example.com/hook"}, "hello")
    assert ok and json.loads(calls[-1][2])["text"] == "hello"

    ok, _, _ = n.send_channel("telegram", {"bot_token": "1:abc", "chat_id": "42"}, "ping")
    assert ok and "bot1:abc/sendMessage" in calls[-1][0] and b"ping" in calls[-1][2]

    ok, _, _ = n.send_channel("ntfy", {"server": "https://ntfy.sh", "topic": "mytopic"}, "ping")
    assert ok and calls[-1][0] == "https://ntfy.sh/mytopic"
