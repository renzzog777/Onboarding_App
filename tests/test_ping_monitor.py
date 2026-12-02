"""Ping Monitor inside the IT Workspace: a pass-through to the separate
Ping Monitor app. A tiny fake Ping Monitor stands in for the real one."""
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app as app_module
import ping_monitor

PAGE = ('<html><link rel="icon" href="/favicon.ico"><img src="/static/img/logo.svg">'
        '<script>getJSON("api/status")</script></html>')


class FakePing(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakePing.seen.append(self.path)
        ok = self.headers.get("Authorization") == "Basic " + base64.b64encode(b"it:s3cret").decode()
        if not ok:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Ping Monitor"')
            self.end_headers()
            return
        if self.path == "/":
            body, ctype = PAGE.encode(), "text/html"
        elif self.path.startswith("/api/status"):
            body, ctype = b'{"targets": {}}', "application/json"
        elif self.path.startswith("/api/export"):
            body, ctype = b"time,ip\n1,2\n", "text/csv"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if ctype == "text/csv":
            self.send_header("Content-Disposition", 'attachment; filename="ping_checks.csv"')
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def fake_ping(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakePing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cfg = tmp_path / "config.json"

    def write(password="s3cret", port=server.server_port):
        cfg.write_text(json.dumps({"web_host": "0.0.0.0", "web_port": port,
                                   "web_username": "it", "web_password": password}))

    write()
    monkeypatch.setattr(ping_monitor, "CONFIG_FILE", str(cfg))
    FakePing.seen = []
    yield write
    server.shutdown()


@pytest.fixture
def it():
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        s["is_admin"] = True
    return c


@pytest.mark.parametrize("url", ["/it/ping", "/it/ping/view/", "/it/ping/view/api/status"])
def test_needs_the_it_login(url, fake_ping):
    r = app_module.app.test_client().get(url)
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    assert FakePing.seen == []


def test_page_tile_and_menu(it, fake_ping):
    page = it.get("/it/ping").data.decode()
    assert '<iframe class="ping-frame"' in page and 'src="/it/ping/view/"' in page
    assert 'class="container container-wide"' in page and "new win.ResizeObserver" in page and 'scrolling="no"' in page
    ws = it.get("/it").data.decode()
    assert 'class="home-menu workspace-grid"' in ws and ws.count('class="home-tile"') == 6
    assert 'class="home-tile" href="/it/ping"' in ws and '<a href="/it/ping">Ping Monitor</a>' in ws


def test_dashboard_is_passed_through_with_login(it, fake_ping):
    r = it.get("/it/ping/view/")
    html = r.data.decode()
    assert r.status_code == 200 and 'getJSON("api/status")' in html
    assert 'src="static/img/logo.svg"' in html and 'href="favicon.ico"' in html
    assert it.get("/it/ping/view/api/status").get_json() == {"targets": {}}

    r = it.get("/it/ping/view/api/export?type=checks&start=1&end=2")
    assert r.data == b"time,ip\n1,2\n" and "attachment" in r.headers["Content-Disposition"]
    assert "/api/export?type=checks&start=1&end=2" in FakePing.seen


def test_only_dashboard_paths_are_forwarded(it, fake_ping):
    for path in ("config.json", "api/../config.json", "static/../web.py", "admin", "api/statusx"):
        assert it.get("/it/ping/view/" + path).status_code == 404
    assert FakePing.seen == []


def test_wrong_password_or_ping_down(it, fake_ping):
    fake_ping(password="old")
    r = it.get("/it/ping/view/")
    assert r.status_code == 502 and "refused the login" in r.data.decode()
    assert "WWW-Authenticate" not in r.headers  # no browser password box
    assert it.get("/it/ping/view/api/status").status_code == 502

    fake_ping(port=1)  # nothing listens there
    r = it.get("/it/ping/view/")
    assert r.status_code == 502 and "not responding" in r.data.decode()


def test_missing_config(it, monkeypatch):
    monkeypatch.setattr(ping_monitor, "CONFIG_FILE", "/nonexistent/config.json")
    r = it.get("/it/ping/view/")
    assert r.status_code == 502 and "settings could not be read" in r.data.decode()
