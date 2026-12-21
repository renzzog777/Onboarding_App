"""Security fixes of 2026-12-21: advisor sessions addressed by a random
token and locked once finished, safe login redirects, capped and checked
uploads, a limit on new sessions, and browser security headers."""
import base64
import os
import uuid

import pytest

import app as app_module
import chatbot
import database as db
import network_lookup
import users

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\0" * 64).decode()
WEBM = "data:audio/webm;base64," + base64.b64encode(b"\x1a\x45\xdf\xa3" + b"\0" * 64).decode()
NET = {"test_skipped_reason": "blocked", "connection_path": "direct"}


@pytest.fixture
def client(monkeypatch):
    app_module.app.config["TESTING"] = True
    monkeypatch.setattr(network_lookup, "lookup", lambda ip: {"status": "skipped"})
    return app_module.app.test_client()


def _session():
    row = db.get_session(db.create_session("Sec Test", "777", "Wi-Fi", "1.2.3.4"))
    return row["id"], row["token"]


def _finish(c, token):
    c.post(f"/api/save-test/mouse/{token}", json={"buttons": {}})
    c.post(f"/api/save-test/keyboard/{token}", json={"percent_tested": 100})
    c.post(f"/api/save-test/headset/{token}", json={"recording": WEBM})
    c.post(f"/api/save-test/webcam/{token}", json={"capture_skipped_reason": "x"})
    r = c.post(f"/api/save-test/network/{token}", json=NET)
    assert r.get_json()["finalized"] is True


def test_token_is_random_and_numbers_dont_work(client):
    sid, token = _session()
    assert len(token) >= 24 and token != str(sid)
    assert client.get(f"/test/mouse/{token}").status_code == 200
    for url in (f"/test/mouse/{sid}", f"/result/{sid}", "/test/mouse/" + "A" * 24):
        assert client.get(url).status_code == 404
    assert client.post(f"/api/save-test/mouse/{sid}", json={}).status_code == 404


def test_start_redirects_by_token(client):
    r = client.post("/start", data={"full_name": "A B", "cim_number": "1", "network_type": "Wi-Fi"},
                    environ_base={"REMOTE_ADDR": "198.51.100.1"})
    token = r.headers["Location"].rsplit("/", 1)[1]
    assert db.get_session_by_token(token)["full_name"] == "A B"


def test_finished_session_is_locked(client):
    sid, token = _session()
    _finish(client, token)
    before = db.get_session(sid)
    assert client.get(f"/result/{token}").status_code == 200
    for kind, body in (("keyboard", {"percent_tested": 100}), ("network", NET)):
        r = client.post(f"/api/save-test/{kind}/{token}", json=body)
        assert r.status_code == 409
    after = db.get_session(sid)
    assert after["keyboard_result"] == before["keyboard_result"]
    assert after["pdf_path"] == before["pdf_path"]


def test_old_sessions_get_tokens_on_startup():
    conn = db.get_conn()
    cur = conn.execute("INSERT INTO sessions (full_name, cim_number, created_at, status) "
                       "VALUES ('Old', '1', '2026-01-01', 'completed')")
    conn.execute("UPDATE sessions SET token = NULL WHERE id = ?", (cur.lastrowid,))
    conn.commit()
    conn.close()
    db.init_db()
    assert len(db.get_session(cur.lastrowid)["token"]) >= 24


@pytest.mark.parametrize("nxt", [
    "/\t/evil.example", "/\n/evil.example", "/\r\n/x", "// evil.example", "//evil.example",
    "/\\evil.example", "https://evil.example", "javascript:alert(1)", "",
])
def test_login_never_redirects_off_site(nxt):
    assert app_module.safe_next(nxt, "/it") == "/it"


def test_login_keeps_same_site_next(client):
    assert app_module.safe_next("/it/apps?x=1", "/it") == "/it/apps?x=1"
    name = "sec" + uuid.uuid4().hex[:6]
    users.create_user(name, "Sec", "pw-Long-123456", "test", must_change=False)
    r = client.post("/admin/login", data={"username": name, "password": "pw-Long-123456",
                                          "next": "/\t/evil.example"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/it")


def test_snapshot_and_recording_are_checked(client):
    _, token = _session()
    url = f"/api/save-test/webcam/{token}"
    assert client.post(url, json={"snapshot": "data:image/jpeg;base64," + base64.b64encode(b"<html>").decode()}).status_code == 400
    assert client.post(url, json={"snapshot": "data:text/html;base64,AAAA"}).status_code == 400
    big = "data:image/jpeg;base64," + "A" * (app_module.SNAPSHOT_MAX_BYTES * 4 // 3 + 8)
    assert client.post(url, json={"snapshot": big}).status_code == 413
    url = f"/api/save-test/headset/{token}"
    bad = "data:audio/webm;base64," + base64.b64encode(b"MZ\x90\0" + b"\0" * 16).decode()
    assert client.post(url, json={"recording": bad}).status_code == 400
    assert client.post(url, json={"recording": WEBM}).status_code == 200


def test_request_body_is_capped(client, monkeypatch):
    _, token = _session()
    monkeypatch.setattr(app_module, "SAVE_TEST_MAX_BYTES", 1000)
    r = client.post(f"/api/save-test/mouse/{token}", json={"pad": "x" * 2000})
    assert r.status_code == 413


def test_redoing_webcam_replaces_the_old_snapshot(client):
    sid, token = _session()
    url = f"/api/save-test/webcam/{token}"
    assert client.post(url, json={"snapshot": JPEG}).status_code == 200
    first = __import__("json").loads(db.get_session(sid)["webcam_result"])["snapshot_path"]
    assert os.path.exists(first)
    assert client.post(url, json={"snapshot": JPEG}).status_code == 200
    second = __import__("json").loads(db.get_session(sid)["webcam_result"])["snapshot_path"]
    assert os.path.exists(second) and not os.path.exists(first)


def test_media_refused_when_disk_is_low(client, monkeypatch):
    _, token = _session()
    monkeypatch.setattr(app_module, "MIN_FREE_DISK_BYTES", 10 ** 18)
    r = client.post(f"/api/save-test/webcam/{token}", json={"snapshot": JPEG})
    assert r.status_code == 503


def test_start_is_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(app_module, "START_LIMIT", (2, 3600))
    form = {"full_name": "R L", "cim_number": "9", "network_type": "Wi-Fi"}
    ip = {"REMOTE_ADDR": "203.0.113.%d" % (uuid.uuid4().int % 250)}
    codes = [client.post("/start", data=form, environ_base=ip).status_code for _ in range(3)]
    assert codes == [302, 302, 429]
    other = {"REMOTE_ADDR": "192.0.2.77"}
    assert client.post("/start", data=form, environ_base=other).status_code == 302


def test_rate_limit_keys_dont_clear_each_other():
    key = "start:test-" + uuid.uuid4().hex
    assert not chatbot.rate_limited(key, 1, 3600)
    chatbot.rate_limited("ask:other", 10, 60)  # another key's short window
    assert chatbot.rate_limited(key, 1, 3600)


def test_security_headers(client):
    r = client.get("/")
    assert r.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "same-origin"
