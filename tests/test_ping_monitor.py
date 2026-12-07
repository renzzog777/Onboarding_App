"""Ping Monitor, merged into SDS IT Tools: the dashboard at /it/ping (IT
login), reading the history database and live status written by the
monitor service (pingmon.monitor), whose core logic is tested here with
fake pings."""
import it_login  # noqa: E402
import json
import os
import sqlite3
import time

import pytest

import app as app_module
from pingmon import common, monitor

TARGETS = {"10.0.0.1": "VPN LA3", "10.0.0.2": "VPN NY"}


@pytest.fixture(autouse=True)
def clean():
    os.makedirs(common.DATA_DIR, exist_ok=True)
    for f in (common.DB_FILE, common.STATUS_RAM_FILE, common.CONFIG_FILE):
        if os.path.exists(f):
            os.remove(f)
    with open(common.CONFIG_FILE, "w") as f:
        json.dump({"ips_to_monitor": TARGETS, "email_sender": "", "fail_threshold": 2,
                   "alert_after_seconds": 0, "reference_hosts": []}, f)
    yield


@pytest.fixture
def it():
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        it_login.login_it(s)
    return c


def seed(now):
    with sqlite3.connect(common.DB_FILE) as conn:
        conn.executescript(common.SCHEMA)
        conn.executemany("INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?)", [
            (now - 600, "10.0.0.1", 3, 3, 20.0, 1.0),
            (now - 300, "10.0.0.1", 3, 0, None, None),
            (now - 300, "10.0.0.2", 3, 3, 40.0, 2.0),
        ])
        conn.execute("INSERT INTO outages VALUES (?, ?, ?, ?, ?)", ("10.0.0.1", "VPN LA3", now - 400, now - 200, 1))


@pytest.mark.parametrize("url", ["/it/ping", "/it/ping/view/", "/it/ping/view/api/status",
                                 "/it/ping/view/api/export?type=checks&start=1&end=2"])
def test_needs_the_it_login(url):
    r = app_module.app.test_client().get(url)
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_page_tile_and_menu(it):
    page = it.get("/it/ping").data.decode()
    assert '<iframe class="ping-frame"' in page and 'src="/it/ping/view/"' in page and 'scrolling="no"' in page
    assert 'class="container container-wide"' in page and "new win.ResizeObserver" in page
    ws = it.get("/it").data.decode()
    assert 'class="home-menu workspace-grid"' in ws and ws.count('class="home-tile"') == 8
    assert 'class="home-tile" href="/it/ping"' in ws and '<a href="/it/ping">Ping Monitor</a>' in ws


def test_dashboard_and_icons(it):
    html = it.get("/it/ping/view/").data.decode()
    assert 'getJSON("api/status")' in html and 'src="/static/ping/logo.svg"' in html
    assert '"/static/img/' not in html and 'href="/favicon.ico"' not in html
    for f in ("logo.svg", "favicon.svg", "favicon.ico", "apple-touch-icon.png"):
        assert it.get(f"/static/ping/{f}").status_code == 200


def test_summary_history_and_export(it):
    now = time.time()
    seed(now)
    s = it.get("/it/ping/view/api/summary").get_json()
    assert s["targets"]["10.0.0.1"]["windows"]["24h"]["availability"] == 50.0
    assert s["outages"][0]["alias"] == "VPN LA3"
    h = it.get("/it/ping/view/api/history?ip=10.0.0.2&hours=1").get_json()
    assert [p["avg_ms"] for p in h["points"]] == [40.0]
    r = it.get(f"/it/ping/view/api/export?type=checks&sep=;&start={now - 3600}&end={now}")
    text = r.data.decode("utf-8-sig")
    assert "attachment" in r.headers["Content-Disposition"] and text.count("\n") == 4
    assert "VPN LA3;10.0.0.1;FAIL" in text and ";20;" in text
    assert it.get("/it/ping/view/api/export?type=bad&start=1&end=2").status_code == 400


def test_monitor_detects_outage_writes_status_and_history(monkeypatch):
    sent = []
    monkeypatch.setattr(monitor, "notifier", type("N", (), {"send": lambda self, s, b: sent.append(s)})())
    monitor.config = None
    monitor.config_mtime = None
    monitor.ip_states.clear()
    monitor.recent.clear()
    monitor.reload_config_if_changed()
    replies = {"10.0.0.1": 0, "10.0.0.2": 3}
    monkeypatch.setattr(monitor, "ping_address", lambda ip, count: (ip, 3, replies[ip], 5.0 if replies[ip] else None, 0.5))

    for _ in range(3):
        monitor.check_pool()
    status = json.load(open(common.STATUS_RAM_FILE))
    assert status["targets"]["10.0.0.1"]["status"] == "DOWN" and status["targets"]["10.0.0.2"]["status"] == "UP"
    assert sent == ["[NETWORK ALERT] VPN LA3 (10.0.0.1) is DOWN"]

    replies["10.0.0.1"] = 3
    monitor.check_pool()
    assert sent[-1] == "[NETWORK ALERT] VPN LA3 (10.0.0.1) has RECOVERED"
    monitor.flush_history()
    with sqlite3.connect(common.DB_FILE) as conn:
        assert conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0] == 8
        assert conn.execute("SELECT alias, alerted FROM outages").fetchall() == [("VPN LA3", 1)]


def test_importing_the_monitor_has_no_side_effects():
    assert monitor.notifier is None or not isinstance(monitor.notifier, monitor.Notifier)
