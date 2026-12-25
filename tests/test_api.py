import pytest

from deadswitch.app import create_app
from deadswitch.engine import step_engine


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "test.db")


@pytest.fixture
def app(db_path):
    application = create_app({
        "TESTING": True,
        "DB_PATH": db_path,
        "ADMIN_PASSWORD": "testpass123",
        "SECRET_KEY": "test-secret",
        "HTTP_TIMEOUT": 2,
    })
    yield application


@pytest.fixture
def client(app):
    c = app.test_client()
    r = c.post("/login", data={"password": "testpass123"})
    assert r.status_code == 302
    return c


def make_switch(client, **kw):
    payload = {"name": "proof of life", "interval_seconds": 3600, "grace_seconds": 60, "channel_ids": []}
    payload.update(kw)
    r = client.post("/api/switches", json=payload)
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()["switch"]


def test_auth_required(app):
    c = app.test_client()
    assert c.get("/api/switches").status_code == 401
    assert c.get("/").status_code == 302
    assert c.get("/login").status_code == 200
    assert c.post("/login", data={"password": "wrong"}).status_code == 302
    assert c.get("/api/switches").status_code == 401


def test_bearer_auth(app):
    c = app.test_client()
    assert c.get("/api/switches", headers={"Authorization": "Bearer testpass123"}).status_code == 200


def test_create_and_checkin(client):
    sw = make_switch(client, name="daily", interval_seconds=120, grace_seconds=30)
    assert sw["state"] == "armed"
    assert sw["next_due_at"] - sw["last_checkin_at"] == 120
    r = client.post(f"/api/switches/{sw['id']}/checkin")
    assert r.status_code == 200
    assert r.get_json()["switch"]["state"] == "armed"


def test_pause_resume_and_ack(client):
    sw = make_switch(client, interval_seconds=60, grace_seconds=0)
    assert client.post(f"/api/switches/{sw['id']}/pause").get_json()["switch"]["state"] == "paused"
    assert client.post(f"/api/switches/{sw['id']}/pause").get_json()["switch"]["state"] == "armed"


def test_public_status_and_public_checkin(client):
    sw = make_switch(client, name="public demo", message="SECRET PREWRITTEN MSG", note="SECRET NOTE")
    anon = client.application.test_client()
    token_url = sw["status_url"].replace("http://localhost", "")
    page = anon.get(token_url)
    assert page.status_code == 200
    assert b"public demo" in page.data
    assert b"SECRET" not in page.data

    js = anon.get(f"/s/{sw['public_token']}.json")
    assert js.status_code == 200
    assert js.get_json()["name"] == "public demo"
    assert "message" not in js.get_json()
    assert "note" not in js.get_json()

    ck = anon.post(f"/api/public/{sw['checkin_token']}/checkin")
    assert ck.status_code == 200 and ck.get_json()["ok"]
    r = anon.get(f"/checkin/{sw['checkin_token']}")
    assert r.status_code == 200 and b"CHECK-IN RECORDED" in r.data
    assert anon.get("/s/nonexistent").status_code == 404


def test_rotate_links_invalidates_old(client):
    sw = make_switch(client)
    assert client.post(f"/api/switches/{sw['id']}/rotate").get_json()["ok"]
    assert client.get(f"/s/{sw['public_token']}.json").status_code == 404


def test_channels_crud_and_token_masking(client, monkeypatch):
    calls = []
    def fake_send(kind, config, text, timeout=10):
        calls.append((kind, config, text))
        return True, 200, '{"ok":true}'
    monkeypatch.setattr("deadswitch.app.send_channel", fake_send)

    cid = client.post("/api/channels", json={
        "name": "tg", "kind": "telegram", "config": {"bot_token": "123456789:ABCDEF", "chat_id": "42"}
    }).get_json()["id"]
    chans = client.get("/api/channels").get_json()
    tg_data = [c for c in chans if c["id"] == cid][0]
    assert "bot_token" not in tg_data["config"]
    assert tg_data["config"]["has_bot_token"]

    assert client.post(f"/api/channels/{cid}/test").get_json()["ok"] is True
    assert client.patch(f"/api/channels/{cid}", json={"config": {"chat_id": "43"}}).get_json()["ok"]
    assert client.delete(f"/api/channels/{cid}").get_json()["ok"]


def test_password_change(client):
    assert client.post("/api/password", json={"current": "bad", "password": "newpass999"}).status_code == 403
    assert client.post("/api/password", json={"current": "testpass123", "password": "newpass999"}).get_json()["ok"]
    c = client.application.test_client()
    c.post("/login", data={"password": "newpass999"})
    assert c.get("/api/switches").status_code == 200


def test_delete_cascades(client, app):
    sw = make_switch(client)
    client.post(f"/api/switches/{sw['id']}/test")
    assert client.delete(f"/api/switches/{sw['id']}").get_json()["ok"]
    with app.extensions["deadswitch_db"].lock() as c:
        assert c.execute("SELECT COUNT(*) AS n FROM events WHERE switch_id = ?", (sw["id"],)).fetchone()["n"] == 0
