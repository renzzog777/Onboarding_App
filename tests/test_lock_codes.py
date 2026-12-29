"""Mac Lock Code: weekly schedule, recipients, emails and retries."""
from datetime import datetime, timedelta, timezone

import pytest

import app as app_module
import database as db
import it_login
import mailer
import users
from automations import lock_codes as lc

UTC = timezone.utc
NY = "America/New_York"
WED = datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
MON = datetime(2027, 1, 4, 13, 0, tzinfo=UTC)  # 08:00 in New York


@pytest.fixture(autouse=True)
def outbox(monkeypatch):
    conn = db.get_conn()
    for t in ("lock_codes", "lock_code_emails", "lock_code_recipients", "lock_code_settings", "it_users"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    conn.close()
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def it(client):
    with client.session_transaction() as s:
        it_login.login_it(s)
    return client


def person(name, email=None):
    users.create_user(name, name.title(), "a-long-password", "tests", must_change=False,
                      email=f"{name}@example.com" if email is None else email)
    return users.find_user(name)["id"]


def turn_on(*ids, now=WED, at="08:00", tz=NY):
    lc.save_settings(ids, True, at, tz, "tests", now=now)


def test_pages_need_a_login(client):
    assert client.get("/automations/lock-code").status_code == 302
    for url in ("/automations/lock-code/new", "/automations/lock-code/settings"):
        assert client.post(url).status_code == 302
    assert lc.codes() == []


def test_monday_code_once_a_week_to_selected_people_only(outbox):
    ann, bob = person("ann"), person("bob")
    person("cat")
    turn_on(ann, bob)
    assert lc.run_due(WED) == "" and lc.run_due(MON - timedelta(minutes=1)) == ""
    line = lc.run_due(MON)
    (code,) = lc.codes()
    assert code["code"].isdigit() and len(code["code"]) == 6 and code["code"] not in line
    assert sorted(m[0] for m in outbox) == ["ann@example.com", "bob@example.com"]
    assert all(code["code"] in body and code["code"] not in subject for _, subject, body in outbox)
    assert lc.run_due(MON + timedelta(minutes=10)) == "" and lc.run_due(MON + timedelta(days=6)) == ""
    lc.run_due(MON + timedelta(days=7))
    assert len(lc.codes()) == 2 and len({c["code"] for c in lc.codes()}) == 2


def test_turning_on_mid_week_or_late_on_monday_waits_for_the_next_one(outbox):
    ann = person("ann")
    turn_on(ann, now=MON + timedelta(hours=1))
    assert lc.run_due(MON + timedelta(hours=2)) == "" and outbox == []
    assert lc.next_send(MON + timedelta(hours=2)).isoformat() == "2027-01-11T08:00:00-05:00"


def test_server_off_on_monday_catches_up(outbox):
    turn_on(person("ann"))
    lc.run_due(MON + timedelta(days=1))
    assert len(outbox) == 1 and lc.codes()[0]["week"] == "2027-01-04"


def test_time_zone_follows_daylight_saving():
    turn_on(person("ann"))
    summer = datetime(2027, 7, 5, 12, 0, tzinfo=UTC)  # 08:00 EDT
    assert lc.due_week(summer) == "2027-07-05" and lc.due_week(summer - timedelta(minutes=1)) is None


def test_failed_email_is_retried_without_repeating_the_others(outbox, monkeypatch):
    turn_on(person("ann"), person("bob"))
    good = mailer.send

    def flaky(to, subject, body):
        if to.startswith("bob"):
            raise mailer.MailError("the mail server refused")
        good(to, subject, body)

    monkeypatch.setattr(mailer, "send", flaky)
    lc.run_due(MON)
    assert {e["name"]: e["status"] for e in lc.codes()[0]["emails"]} == {"Ann": "sent", "Bob": "failed"}
    monkeypatch.setattr(mailer, "send", good)
    lc.run_due(MON + timedelta(minutes=10))
    assert [m[0] for m in outbox] == ["ann@example.com", "bob@example.com"] and len(lc.codes()) == 1


def test_retries_stop(monkeypatch):
    turn_on(person("ann"))
    calls = []

    def down(*a):
        calls.append(a)
        raise mailer.MailError("down")

    monkeypatch.setattr(mailer, "send", down)
    for i in range(10):
        lc.run_due(MON + timedelta(minutes=10 * i))
    assert len(calls) == lc.MAX_TRIES


def test_disabled_account_gets_nothing(outbox):
    ann, bob = person("ann"), person("bob")
    turn_on(ann, bob)
    users._update(bob, active=0)
    lc.run_due(MON)
    assert [m[0] for m in outbox] == ["ann@example.com"]
    users._update(ann, active=0)
    assert "NOT created" in lc.run_due(MON + timedelta(days=7)) and len(lc.codes()) == 1


def test_disabled_between_failure_and_retry_is_cancelled(outbox, monkeypatch):
    ann = person("ann")
    turn_on(ann)
    lc.new_code("tests")
    users._update(ann, active=0)
    lc.send_waiting()
    assert outbox == [] and lc.codes()[0]["emails"][0]["status"] == "cancelled"


def test_simple_codes_are_skipped(monkeypatch):
    turn_on(person("ann"))
    draws = iter([0, 123456, 987654, 42, 42, 7315])
    monkeypatch.setattr(lc.secrets, "randbelow", lambda n: next(draws))
    lc.new_code("tests")
    lc.new_code("tests")
    assert [c["code"] for c in lc.codes()] == ["007315", "000042"]


def test_page_select_save_and_send_now(it, outbox):
    ann, nomail = person("ann"), person("nomail", email="")
    page = it.get("/automations/lock-code")
    assert page.headers["Cache-Control"] == "no-store" and "ann@example.com" in page.text
    form = {"send_time": "09:30", "timezone": NY, "enabled": "1"}
    page = it.post("/automations/lock-code/settings", data={**form, "user": [nomail]}, follow_redirects=True)
    assert "Select at least one person" in page.text and not lc.settings()["enabled"]
    page = it.post("/automations/lock-code/settings", data={**form, "user": [ann, nomail]}, follow_redirects=True)
    assert "Saved." in page.text and [p["id"] for p in lc.recipients()] == [ann]
    page = it.post("/automations/lock-code/new", follow_redirects=True)
    assert "emailed to 1 person" in page.text and lc.codes()[0]["code"] in page.text and len(outbox) == 1
    it.post("/automations/lock-code/new")
    assert "Earlier codes" in it.get("/automations/lock-code").text
    assert "/automations/lock-code" in it.get("/automations/").text


@pytest.mark.parametrize("bad", [{"send_time": "25:00"}, {"send_time": ""}, {"timezone": "Mars/Base"}])
def test_bad_settings_are_refused(it, bad):
    ann = person("ann")
    it.post("/automations/lock-code/settings",
            data={"send_time": "08:00", "timezone": NY, "enabled": "1", "user": [ann], **bad})
    assert not lc.settings()["enabled"] and lc.recipients() == []
