"""SDS IT Tools: open workspace for everyone, IT Workspace behind the IT password."""
import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_open_workspace_home(client):
    page = client.get("/").data.decode()
    assert "<title>Home - SDS IT Tools</title>" in page and ">SDS IT Tools</a>" in page
    body = page.split("</header>")[1]
    assert 'class="home-tile" href="/tests"' in body and 'class="home-tile" href="/tutorials"' in body
    for hidden in ("/history", "/admin/resources", "/automations/"):
        assert f'class="home-tile" href="{hidden}"' not in body
    assert "IT Onboarding" not in page and ">Admin<" not in page


@pytest.mark.parametrize("url", ["/it", "/history", "/admin/resources", "/automations/"])
def test_it_pages_need_the_it_password(client, url):
    r = client.get(url)
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_login_opens_it_workspace(client, monkeypatch):
    monkeypatch.setattr(app_module, "ADMIN_PASSWORD", "pw")
    assert "Incorrect password" in client.post("/admin/login", data={"password": "x"}).data.decode()
    r = client.post("/admin/login", data={"password": "pw"})
    assert r.headers["Location"].endswith("/it")
    page = client.get("/it").data.decode()
    for tile in ("/history", "/admin/resources", "/automations/"):
        assert f'class="home-tile" href="{tile}"' in page
    assert "IT Workspace home" in page and "Log Out" in page


@pytest.mark.parametrize("nxt, expected", [
    ("/automations/maestro", "/automations/maestro"),
    ("https://evil.example.com/", "/it"),
    ("//evil.example.com", "/it"),
])
def test_login_next_stays_on_site(client, monkeypatch, nxt, expected):
    monkeypatch.setattr(app_module, "ADMIN_PASSWORD", "pw")
    r = client.post("/admin/login", data={"password": "pw", "next": nxt})
    assert r.headers["Location"].endswith(expected) and "evil" not in r.headers["Location"]


def test_top_menus_are_two_dropdowns():
    import re
    import app as app_module
    c = app_module.app.test_client()
    page = c.get("/").data.decode()
    home = re.search(r'<summary class="active">Home</summary>.*?</div>', page, re.S).group(0)
    assert all(x in home for x in ('href="/"', 'href="/tests"', 'href="/tutorials"'))
    assert '<a href="/it" class="">IT Workspace</a>' in page  # logged out: a plain link
    with c.session_transaction() as s:
        s["is_admin"] = True
    page = c.get("/it").data.decode()
    assert '<summary class="">Home</summary>' in page and '<summary class="active">IT Workspace</summary>' in page
    assert page.count('class="nav-menu"') == 2
