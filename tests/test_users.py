"""IT Workspace user accounts: login, create/edit/remove, password reset,
lock-out protection. The advisors' pages never need a login."""
import re

import pytest

import app as app_module
import database as db
import it_login
import mailer
import users

REAL_SEND = mailer.send


@pytest.fixture(autouse=True)
def outbox(monkeypatch):
    """Emails the app sends, instead of really sending them."""
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body: sent.append({"to": to, "subject": subject, "body": body}))
    return sent


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def fresh():
    """Start every test with no accounts."""
    conn = db.get_conn()
    conn.execute("DELETE FROM it_users")
    conn.commit()
    conn.close()


@pytest.fixture
def it(client, fresh):
    with client.session_transaction() as s:
        it_login.login_it(s)
    return client


def _login(c, username, password, **extra):
    return c.post("/admin/login", data={"username": username, "password": password, **extra})


def _temp(page):
    return re.search(r'class="temp-password-value">([^<]+)<', page).group(1)


def _mailed(outbox):
    return re.search(r"Temporary password: (\S+)", outbox[-1]["body"]).group(1)


@pytest.mark.parametrize("url", ["/", "/tests", "/tutorials"])
def test_advisor_pages_stay_open(client, fresh, url):
    users.create_user("someone", "Some One", "some-password-1", "tests", must_change=False)
    assert client.get(url).status_code == 200


def test_it_users_page_needs_login(client, fresh):
    r = client.get("/it/users")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_setup_password_only_until_first_account(client, fresh, monkeypatch):
    monkeypatch.setattr(app_module, "ADMIN_PASSWORD", "setup-pw")
    page = client.get("/admin/login").data.decode()
    assert "First-time setup" in page and 'name="username"' not in page
    assert "Incorrect password" in client.post("/admin/login", data={"password": "x"}).data.decode()
    r = client.post("/admin/login", data={"password": "setup-pw"})
    assert r.headers["Location"].endswith("/it/users")
    assert "Create your own account first" in client.get("/it/users").data.decode()
    r = client.post("/it/users", data={"username": "Admin.One", "full_name": "Admin One", "email": "admin.one@example.com",
                                       "password": "a-long-password", "confirm": "a-long-password"})
    assert r.status_code == 302
    assert users.find_user("admin.one")["must_change_password"] == 0  # checkbox left unticked
    # The setup login ends as soon as an account exists, and the password no longer works.
    assert client.get("/it").status_code == 302
    page = client.get("/admin/login").data.decode()
    assert 'name="username"' in page
    assert _login(client, "", "setup-pw").status_code == 401
    assert _login(client, "admin.one", "a-long-password").headers["Location"].endswith("/it")


def test_create_with_generated_password_forces_change(it, client, outbox):
    r = it.post("/it/users", data={"username": "newbie", "full_name": "New  Person", "email": " new.person@example.com "})
    assert r.status_code == 302
    page = it.get("/it/users").data.decode()
    assert "emailed to new.person@example.com" in page and "temp-password-value" not in page
    assert outbox[-1]["to"] == "new.person@example.com" and "account was created" in outbox[-1]["body"]
    assert "Username: newbie" in outbox[-1]["body"] and "/admin/login" in outbox[-1]["body"]
    temp = _mailed(outbox)
    assert len(temp) == 12 and temp not in page
    assert users.find_user("newbie")["full_name"] == "New Person"
    assert users.find_user("newbie")["email"] == "new.person@example.com"
    other = app_module.app.test_client()
    r = _login(other, "newbie", temp)
    assert r.headers["Location"].endswith("/it/account/password")
    assert other.get("/it").status_code == 302  # no IT Workspace until a password is chosen
    page = other.get("/it/account/password").data.decode()
    assert "Choose your password" in page and "current_password" not in page
    r = other.post("/it/account/password", data={"new_password": "short", "confirm": "short"})
    assert r.status_code == 400 and "at least 10" in r.data.decode()
    r = other.post("/it/account/password", data={"new_password": temp, "confirm": temp})
    assert "different from the current" in r.data.decode()
    r = other.post("/it/account/password", data={"new_password": "my-own-password", "confirm": "my-own-password"})
    assert r.headers["Location"].endswith("/it")
    assert other.get("/it").status_code == 200
    assert _login(app_module.app.test_client(), "newbie", "my-own-password").headers["Location"].endswith("/it")


@pytest.mark.parametrize("data, message", [
    ({"username": "x", "full_name": "A"}, "2 to 40 characters"),
    ({"username": "bad name", "full_name": "A"}, "2 to 40 characters"),
    ({"username": "it-tester", "full_name": "A"}, "already an account"),
    ({"username": "ok", "full_name": ""}, "full name"),
    ({"username": "ok", "full_name": "A", "email": ""}, "email address"),
    ({"username": "ok", "full_name": "A", "email": "not-an-email"}, "look like an email"),
    ({"username": "ok", "full_name": "A", "email": "a@b"}, "look like an email"),
    ({"username": "ok", "full_name": "A", "password": "a-long-password", "confirm": "other-password"}, "match"),
    ({"username": "ok", "full_name": "A", "password": "short", "confirm": "short"}, "at least 10"),
])
def test_create_validation(it, data, message):
    data = {"email": "ok@example.com", **data}
    r = it.post("/it/users", data=data)
    assert r.status_code == 400 and message in r.data.decode()


def test_edit_and_disable_logs_out(it):
    uid = users.create_user("bob", "Bob", "bob-password-1", "tests", must_change=False)
    bob = app_module.app.test_client()
    _login(bob, "bob", "bob-password-1")
    assert bob.get("/it").status_code == 200
    r = it.post(f"/it/users/{uid}/edit", data={"username": "robert", "full_name": "Robert B", "active": "",
                                               "email": "bad"})
    assert r.status_code == 400 and "look like an email" in r.data.decode()
    r = it.post(f"/it/users/{uid}/edit", data={"username": "robert", "full_name": "Robert B", "active": "",
                                               "email": "robert@example.com"})
    assert r.status_code == 302
    u = users.get_user(uid)
    assert u["username"] == "robert" and u["full_name"] == "Robert B" and not u["active"]
    assert u["email"] == "robert@example.com"
    assert bob.get("/it").status_code == 302  # logged out at once
    assert "disabled" in _login(bob, "robert", "bob-password-1").data.decode()
    it.post(f"/it/users/{uid}/edit", data={"username": "robert", "full_name": "Robert B", "active": "1",
                                           "email": "robert@example.com"})
    assert _login(bob, "robert", "bob-password-1").headers["Location"].endswith("/it")
    log = it.get("/it/users").data.decode()
    assert "username bob → robert" in log and "disabled" in log and "enabled" in log


def test_cannot_disable_or_remove_yourself(it):
    me = users.find_user(it_login.USERNAME)
    r = it.post(f"/it/users/{me['id']}/edit", data={"username": me["username"], "full_name": "x", "active": "",
                                                    "email": "me@example.com"})
    assert "your own account" in r.data.decode()
    it.post(f"/it/users/{me['id']}/delete")
    assert users.get_user(me["id"])
    assert "remove your own account" in it.get("/it/users").data.decode()
    assert users.count_active() == 1


def test_reset_password_emails_it_logs_out_and_forces_change(it, outbox):
    uid = users.create_user("carol", "Carol", "carol-password-1", "tests", must_change=False,
                            email="carol@example.com")
    carol = app_module.app.test_client()
    _login(carol, "carol", "carol-password-1")
    r = it.post(f"/it/users/{uid}/reset", data={})
    assert r.status_code == 302
    page = it.get("/it/users").data.decode()
    assert "emailed to carol@example.com" in page and "temp-password-value" not in page
    assert outbox[-1]["to"] == "carol@example.com" and "password was reset by IT Tester" in outbox[-1]["body"]
    temp = _mailed(outbox)
    assert temp not in page
    assert carol.get("/it").status_code == 302  # her open session ended
    assert _login(carol, "carol", "carol-password-1").status_code == 401
    assert _login(carol, "carol", temp).headers["Location"].endswith("/it/account/password")
    # A typed password is ignored: the reset always generates and emails one.
    it.post(f"/it/users/{uid}/reset", data={"password": "typed-temp-pass", "confirm": "typed-temp-pass"})
    assert _login(app_module.app.test_client(), "carol", "typed-temp-pass").status_code == 401
    # You can't reset yourself from the list: use Change my password.
    me = users.find_user(it_login.USERNAME)
    assert it.post(f"/it/users/{me['id']}/reset").headers["Location"].endswith("/it/account/password")


def test_reset_needs_an_email_address(it, outbox):
    uid = users.create_user("noemail", "No Email", "noemail-password-1", "tests", must_change=False)
    page = it.get("/it/users").data.decode()
    assert "No email address yet for" in page and "noemail" in page
    r = it.post(f"/it/users/{uid}/reset")
    assert r.status_code == 400 and "has no email address yet" in r.data.decode()
    assert not outbox
    # The old password still works.
    assert _login(app_module.app.test_client(), "noemail", "noemail-password-1").headers["Location"].endswith("/it")


def test_reset_shows_password_when_email_fails(it, monkeypatch):
    def broken(to, subject, body):
        raise mailer.MailError("the mail server refused or could not be reached (SMTPAuthenticationError)")
    monkeypatch.setattr(mailer, "send", broken)
    uid = users.create_user("gina", "Gina", "gina-password-1", "tests", must_change=False, email="gina@example.com")
    page = it.post(f"/it/users/{uid}/reset").data.decode()
    assert "could not be emailed to gina@example.com" in page and "SMTPAuthenticationError" in page
    temp = _temp(page)
    assert _login(app_module.app.test_client(), "gina", temp).headers["Location"].endswith("/it/account/password")
    assert "Could not email the temporary password" in it.get("/it/users").data.decode()


def test_mailer_without_settings(monkeypatch):
    monkeypatch.setattr(mailer.common, "load_config", lambda: {"email_sender": "", "email_password": ""})
    with pytest.raises(mailer.MailError, match="no email account"):
        REAL_SEND("a@example.com", "s", "b")


def test_change_own_password_needs_current(it):
    r = it.post("/it/account/password", data={"current_password": "wrong",
                                              "new_password": "brand-new-pass", "confirm": "brand-new-pass"})
    assert "current password is not correct" in r.data.decode()
    r = it.post("/it/account/password", data={"current_password": "tester-password-1",
                                              "new_password": "brand-new-pass", "confirm": "brand-new-pass"})
    assert r.headers["Location"].endswith("/it")
    assert it.get("/it").status_code == 200  # this browser stays logged in
    assert _login(app_module.app.test_client(), it_login.USERNAME, "brand-new-pass").headers["Location"].endswith("/it")


def test_remove_account(it):
    uid = users.create_user("dave", "Dave", "dave-password-1", "tests", must_change=False)
    dave = app_module.app.test_client()
    _login(dave, "dave", "dave-password-1")
    assert it.post(f"/it/users/{uid}/delete").status_code == 302
    assert users.get_user(uid) is None
    assert dave.get("/it").status_code == 302
    assert "Account removed" in it.get("/it/users").data.decode()


def test_lock_after_too_many_failures(client, fresh):
    uid = users.create_user("eve", "Eve", "eve-password-1", "tests", must_change=False)
    for _ in range(users.MAX_FAILED):
        _login(client, "eve", "nope")
    r = _login(client, "eve", "eve-password-1")
    assert "Too many failed attempts" in r.data.decode()
    users.set_password(users.get_user(uid), "eve-password-2", must_change=False)  # an IT reset unlocks
    assert _login(client, "eve", "eve-password-2").headers["Location"].endswith("/it")


def test_server_commands(fresh):
    runner = app_module.app.test_cli_runner()
    assert runner.invoke(args=["users", "create", "Frank", "Frank  Smith"]).exit_code != 0  # email required
    out = runner.invoke(args=["users", "create", "Frank", "Frank  Smith", "--email", "frank@example.com"]).output
    temp = re.search(r"Temporary password for frank: (\S+)", out).group(1)
    assert users.find_user("frank")["full_name"] == "Frank Smith"
    assert users.find_user("frank")["email"] == "frank@example.com"
    users._update(users.find_user("frank")["id"], active=0)
    out = runner.invoke(args=["users", "reset-password", "frank"]).output
    temp2 = re.search(r"Temporary password for frank: (\S+)", out).group(1)
    assert temp2 != temp and users.find_user("frank")["active"] == 1
    assert "frank" in runner.invoke(args=["users", "list"]).output


def test_top_bar_shows_logged_in_user(client, fresh):
    users.create_user("jane.doe", "Jane Doe", "jane-password-1", "tests", must_change=False)
    assert 'class="nav-current-user"' not in client.get("/").get_data(as_text=True)
    _login(client, "jane.doe", "jane-password-1")
    for url in ("/it", "/"):  # on every page while logged in
        page = client.get(url).get_data(as_text=True)
        assert re.search(r'class="nav-current-user" title="Logged in as jane.doe">.*?Jane Doe', page, re.S)
    client.get("/admin/logout")
    assert 'class="nav-current-user"' not in client.get("/").get_data(as_text=True)
