"""Forgot your password: emailed code, limits, and no hints about which
accounts exist."""
import re

import pytest

import app as app_module
import chatbot
import database as db
import mailer
import password_reset as pr
import users

START, CODE, NEW = "/it/forgot-password", "/it/forgot-password/code", "/it/forgot-password/new"
PW = {"new_password": "brand-new-pass", "confirm": "brand-new-pass"}


@pytest.fixture(autouse=True)
def outbox(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body: sent.append({"to": to, "subject": subject, "body": body}))
    monkeypatch.setattr(pr, "_run_in_background", lambda func, *args: func(*args))
    monkeypatch.setattr(chatbot, "RATE_DB", str(tmp_path / "rate.db"))
    pr._execute("DELETE FROM it_users")
    pr._execute("DELETE FROM it_password_resets")
    return sent


@pytest.fixture
def ann():
    return users.create_user("ann", "Ann", "old-password-1", "tests", must_change=False, email="Ann@example.com")


def _client():
    return app_module.app.test_client()


def _code(outbox):
    return re.search(r"^    (\d{6})$", outbox[-1]["body"], re.M).group(1)


def _wrong(code):
    return f"{(int(code) + 1) % 10 ** 6:06d}"


def _login(c, password):
    return c.post("/admin/login", data={"username": "ann", "password": password})


@pytest.mark.parametrize("typed", ["ann", " ANN ", "ann@EXAMPLE.com"])
def test_full_reset(ann, outbox, typed):
    other = _client()
    _login(other, "old-password-1")
    users._update(ann, locked_until="2999-01-01")
    c = _client()
    assert START in c.get("/admin/login").data.decode()
    assert c.post(START, data={"account": typed}).headers["Location"].endswith(CODE)
    assert outbox[-1]["to"] == "Ann@example.com"
    code = _code(outbox)
    assert c.get(NEW).status_code == 302  # not before the code
    c.post(START, data={"account": typed})
    code = _code(outbox)
    assert c.post(CODE, data={"code": f"{code[:3]} {code[3:]}"}).headers["Location"].endswith(NEW)
    assert "ann" in c.get(NEW).data.decode()
    r = c.post(NEW, data={"new_password": "short", "confirm": "short"})
    assert r.status_code == 400 and "at least 10" in r.data.decode()
    assert "match" in c.post(NEW, data={**PW, "confirm": "other-password"}).data.decode()
    assert c.post(NEW, data=PW).headers["Location"].endswith("/it")
    assert c.get("/it").status_code == 200
    assert "password was changed" in outbox[-1]["subject"]
    assert other.get("/it").status_code == 302  # old sessions end
    assert _login(_client(), "old-password-1").status_code == 401
    assert _login(_client(), "brand-new-pass").headers["Location"].endswith("/it")  # and the lock is gone
    assert c.post(NEW, data=PW).headers["Location"].endswith(START)  # used up
    log = " ".join(r["message"] for r in users.recent_log())
    assert "Reset own password" in log and code not in log


def test_same_answers_for_unknown_disabled_and_no_email(ann, outbox):
    users.create_user("nomail", "No Mail", "old-password-1", "tests")
    users._update(users.create_user("off", "Off", "old-password-1", "tests", email="off@example.com"), active=0)
    for name in ("twin1", "twin2"):
        users.create_user(name, "Twin", "old-password-1", "tests", email="twin@example.com")
    pages = []
    for typed in ("ann", "nobody", "nomail", "off", "twin@example.com"):
        c = _client()
        seen = [c.post(START, data={"account": typed}).headers["Location"], c.get(CODE).data]
        guess = _wrong(_code(outbox))
        for _ in range(pr.MAX_TRIES + 1):
            r = c.post(CODE, data={"code": guess})
            seen.append((r.status_code, r.data))
        pages.append([re.sub(rb'(csrf_token" value|csrf-token" content)="[^"]+"', b"", s) if isinstance(s, bytes)
                      else (s if isinstance(s, str) else (s[0], re.sub(rb'(csrf_token" value|csrf-token" content)="[^"]+"', b"", s[1])))
                      for s in seen])
    assert all(p == pages[0] for p in pages)
    assert len(outbox) == 1


def test_too_many_wrong_codes(ann, outbox):
    c = _client()
    c.post(START, data={"account": "ann"})
    code = _code(outbox)
    for _ in range(pr.MAX_TRIES):
        assert "not correct" in c.post(CODE, data={"code": _wrong(code)}).data.decode()
    r = c.post(CODE, data={"code": code})
    assert r.status_code == 400 and "tried too many times" in r.data.decode()
    assert c.get(NEW).status_code == 302


def test_expired_code(ann, outbox):
    c = _client()
    c.post(START, data={"account": "ann"})
    pr._execute("UPDATE it_password_resets SET expires_at = '2000-01-01'")
    assert "expired" in c.post(CODE, data={"code": _code(outbox)}).data.decode()


def test_code_only_works_in_the_browser_that_asked(ann, outbox):
    c, attacker = _client(), _client()
    c.post(START, data={"account": "ann"})
    code = _code(outbox)
    assert attacker.post(CODE, data={"code": code}).headers["Location"].endswith(START)
    attacker.post(START, data={"account": "nobody"})
    assert attacker.post(CODE, data={"code": code}).status_code == 400
    assert c.post(CODE, data={"code": code}).status_code == 302


@pytest.mark.parametrize("change", ["disable", "it_reset", "email"])
def test_account_changes_cancel_the_reset(ann, outbox, change):
    c = _client()
    c.post(START, data={"account": "ann"})
    c.post(CODE, data={"code": _code(outbox)})
    assert c.get(NEW).status_code == 200
    if change == "disable":
        users._update(ann, active=0)
    elif change == "it_reset":
        users.set_password(users.get_user(ann), "it-chosen-pass", must_change=True)
    else:
        boss = _client()
        users.create_user("boss", "Boss", "boss-password-1", "tests", must_change=False, email="boss@example.com")
        boss.post("/admin/login", data={"username": "boss", "password": "boss-password-1"})
        boss.post(f"/it/users/{ann}/edit", data={"username": "ann", "full_name": "Ann", "active": "1",
                                                 "email": "new@example.com"})
        assert users.get_user(ann)["email"] == "new@example.com"
    assert c.post(NEW, data=PW).headers["Location"].endswith(START)
    assert _login(_client(), "brand-new-pass").status_code == 401


def test_limits(ann, outbox):
    for _ in range(pr.ACCOUNT_LIMITS[0][0] + 2):
        assert _client().post(START, data={"account": "ann"}).status_code == 302
    assert len(outbox) == pr.ACCOUNT_LIMITS[0][0]
    for _ in range(pr.IP_LIMIT[0]):
        r = _client().post(START, data={"account": "someone"})
    assert r.status_code == 429


def test_mail_failure_is_logged_not_shown(ann, monkeypatch):
    def broken(*a):
        raise mailer.MailError("the mail server refused")
    monkeypatch.setattr(mailer, "send", broken)
    assert _client().post(START, data={"account": "ann"}).headers["Location"].endswith(CODE)
    assert "the mail server refused" in users.recent_log()[0]["message"]


def test_code_is_not_stored(ann, outbox):
    _client().post(START, data={"account": "ann"})
    conn = db.get_conn()
    row = tuple(conn.execute("SELECT * FROM it_password_resets").fetchone())
    conn.close()
    assert _code(outbox) not in map(str, row)


def test_setup_mode_has_no_reset():
    assert _client().get(START).headers["Location"].endswith("/admin/login")
    assert START not in _client().get("/admin/login").data.decode()


def test_forms_carry_the_csrf_token(ann, outbox):
    app_module.app.config["CSRF_DISABLED"] = False
    try:
        c = _client()
        assert c.post(START, data={"account": "ann"}).status_code == 400
        def send(url, **data):
            tok = re.search(r'name="csrf_token" value="([^"]+)"', c.get(url).data.decode()).group(1)
            return c.post(url, base_url="https://localhost", data={**data, "csrf_token": tok})
        app_module.app.config["SESSION_COOKIE_SECURE"] = False
        assert send(START, account="ann").status_code == 302
        assert send(CODE, code=_code(outbox)).status_code == 302
        assert send(NEW, **PW).headers["Location"].endswith("/it")
    finally:
        app_module.app.config["CSRF_DISABLED"] = True
        app_module.app.config["SESSION_COOKIE_SECURE"] = True
