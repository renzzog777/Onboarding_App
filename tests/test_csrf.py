"""CSRF protection (csrf.py): forms and fetch() POSTs need the session token."""
import glob
import os
import re

import pytest

import app as app_module
import it_login
import users

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setitem(app_module.app.config, "CSRF_DISABLED", False)
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def it(client):
    with client.session_transaction() as s:
        it_login.login_it(s)
    return client


def _token(page):
    return re.search(r'<meta name="csrf-token" content="([^"]+)"', page).group(1)


def test_form_post_needs_the_token(it):
    page = it.get("/it/users").get_data(as_text=True)
    token = _token(page)
    assert f'name="csrf_token" value="{token}"' in page  # every form carries it
    data = {"username": "csrf.user", "full_name": "Csrf User", "email": "c@example.com",
            "password": "a-long-password", "confirm": "a-long-password"}
    r = it.post("/it/users", data=data)
    assert r.status_code == 400 and "reload the page" in r.get_data(as_text=True)
    assert users.find_user("csrf.user") is None
    r = it.post("/it/users", data={**data, "csrf_token": "wrong"})
    assert r.status_code == 400 and users.find_user("csrf.user") is None
    r = it.post("/it/users", data={**data, "csrf_token": token})
    assert r.status_code == 302 and users.find_user("csrf.user") is not None
    users.delete_user(users.find_user("csrf.user")["id"])


def test_fetch_post_uses_the_header(client):
    client.get("/tutorials")
    with client.session_transaction() as s:
        token = s["_csrf"]
    r = client.post("/tutorials/assistant", json={"question": "hi", "history": []})
    assert r.status_code == 400 and "reload the page" in r.get_json()["error"]
    r = client.post("/tutorials/assistant", json={"question": "hi", "history": []}, headers={"X-CSRF-Token": token})
    assert r.status_code != 400 or "reload the page" not in (r.get_json() or {}).get("error", "")


def test_login_form_needs_the_token(client):
    r = client.post("/admin/login", data={"username": "x", "password": "y"})
    assert r.status_code == 400
    token = _token(client.get("/admin/login").get_data(as_text=True))
    r = client.post("/admin/login", data={"username": "x", "password": "y", "csrf_token": token})
    assert r.status_code == 401  # reached the login check itself


def test_gets_are_never_blocked(client):
    assert client.get("/").status_code == 200
    assert client.get("/tutorials").status_code == 200


def test_session_cookie_flags(client):
    r = client.get("/tutorials")
    cookie = r.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" in cookie


def test_every_post_form_has_the_token_field():
    missing = []
    for path in glob.glob(os.path.join(ROOT, "templates", "**", "*.html"), recursive=True):
        text = open(path, encoding="utf-8").read()
        for m in re.finditer(r"<form\b[^>]*>", text, flags=re.I):
            if re.search(r'method="post"', m.group(0), re.I) and not text[m.end():].startswith("{{ csrf_field() }}"):
                missing.append(os.path.relpath(path, ROOT))
    assert missing == []


def test_common_js_adds_the_header_to_same_site_posts():
    js = open(os.path.join(ROOT, "static", "js", "common.js"), encoding="utf-8").read()
    assert 'headers.set("X-CSRF-Token", meta.content)' in js and "url.origin === window.location.origin" in js
