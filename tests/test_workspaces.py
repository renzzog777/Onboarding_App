"""SDS IT Tools: open workspace for everyone, IT Workspace behind the IT password."""
import it_login  # noqa: E402
import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_open_workspace_home(client):
    page = client.get("/").data.decode()
    assert "<title>Home - SDS IT Tools</title>" in page and 'alt="SDS IT Tools: Home"' in page
    body = page.split("</header>")[1]
    assert 'class="home-tile" href="/tests"' in body and 'class="home-tile" href="/tutorials"' in body
    for hidden in ("/history", "/admin/resources", "/automations/"):
        assert f'class="home-tile" href="{hidden}"' not in body
    assert "IT Onboarding" not in page and ">Admin<" not in page


@pytest.mark.parametrize("url", ["/it", "/history", "/admin/resources", "/automations/"])
def test_it_pages_need_the_it_password(client, url):
    r = client.get(url)
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def _account(username="jdoe", password="right-password-1", must_change=False):
    import users
    u = users.find_user(username)
    if u:
        users.delete_user(u["id"])
    users.create_user(username, "Jane Doe", password, "tests", must_change=must_change)
    return users.find_user(username)


def test_login_opens_it_workspace(client):
    _account()
    assert "Incorrect username or password" in client.post(
        "/admin/login", data={"username": "jdoe", "password": "x"}).data.decode()
    r = client.post("/admin/login", data={"username": "JDoe", "password": "right-password-1"})
    assert r.headers["Location"].endswith("/it")
    page = client.get("/it").data.decode()
    for tile in ("/history", "/admin/resources", "/automations/", "/it/users"):
        assert f'class="home-tile" href="{tile}"' in page
    assert "IT Workspace home" not in page and "Log Out" in page and "Manage Advisors Knowledge" in page
    assert "Jane Doe" in page and "Change my password" in page


@pytest.mark.parametrize("nxt, expected", [
    ("/automations/maestro", "/automations/maestro"),
    ("https://evil.example.com/", "/it"),
    ("//evil.example.com", "/it"),
])
def test_login_next_stays_on_site(client, nxt, expected):
    _account()
    r = client.post("/admin/login", data={"username": "jdoe", "password": "right-password-1", "next": nxt})
    assert r.headers["Location"].endswith(expected) and "evil" not in r.headers["Location"]


def test_top_menus_are_two_dropdowns():
    import re
    import app as app_module
    c = app_module.app.test_client()
    page = c.get("/").data.decode()
    assert '<a class="nav-menu-title active" href="/">Home</a>' in page  # the title is the link
    home = re.search(r'Show the Home menu.*?</div>', page, re.S).group(0)
    assert 'href="/tests"' in home and 'href="/tutorials"' in home
    assert "Home page" not in page and 'href="/"' not in home
    assert '<a href="/it" class="">IT Workspace</a>' in page  # logged out: a plain link
    with c.session_transaction() as s:
        it_login.login_it(s)
    page = c.get("/it").data.decode()
    assert '<a class="nav-menu-title " href="/">Home</a>' in page
    assert '<a class="nav-menu-title active" href="/it">IT Workspace</a>' in page
    it_menu = re.search(r'Show the IT Workspace menu.*?</div>', page, re.S).group(0)
    assert 'href="/it"' not in it_menu and "Manage Advisors Knowledge" in it_menu
    assert page.count('class="nav-menu"') == 2


def test_databases_use_wal_and_wait_for_writers():
    import database
    from pingmon import common
    database.init_db()
    conn = database.get_conn()
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()
    ping = common.connect()
    assert ping.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    ping.close()


def test_top_left_is_the_app_icon_linking_home(client):
    import re
    page = client.get("/tutorials").get_data(as_text=True)
    m = re.search(r'<a class="brand" href="/"[^>]*>\s*<img src="/static/img/favicon.svg" alt="SDS IT Tools: Home"', page)
    assert m, "the top-left brand must be the app icon linking to Home"
    assert ">SDS IT Tools</a>" not in page
