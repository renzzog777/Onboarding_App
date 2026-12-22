"""Ready-made answers of the Advisor Assistant (ready_answers.py)."""
import json

import pytest

import app as app_module
import chatbot
import database as db
import ready_answers as ra
from ai import llm
from it_login import login_it
from test_assistant import FakeChat, clean_state, seed  # noqa: F401 (clean_state is an autouse fixture)


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    for r in db.list_ready_answers():
        db.delete_ready_answer(r["id"])
    return app_module.app.test_client()


@pytest.fixture
def it(client):
    with client.session_transaction() as s:
        login_it(s)
    return client


@pytest.fixture
def no_model(monkeypatch):
    """Any use of the model or the embeddings fails the test."""
    def used(*a, **kw):
        raise AssertionError("the model was used")
    monkeypatch.setattr(llm, "embed", used)
    monkeypatch.setattr(llm, "chat", used)


def add(question="How do I connect to the VPN?", answer="Click **Connect**.", aliases="", resource_id=None, enabled=1):
    ra._save(dict(question=question, answer=answer, aliases=aliases, resource_id=resource_id, enabled=enabled))
    return db.list_ready_answers()[-1]["id"]


def ask(client, question, url="/tutorials/assistant"):
    res = client.post(url, json={"question": question})
    return res.status_code, [json.loads(line) for line in res.get_data(as_text=True).splitlines()]


def test_answers_at_once_with_a_link_to_the_guide(client, no_model):
    safe, _ = seed()
    add(resource_id=safe)
    code, events = ask(client, "how do i connect to the vpn")
    assert code == 200 and events[0]["ready_made"] is True
    assert events[0]["sources"] == [{"title": "Safe Mode", "section": "", "url": f"/tutorials/{safe}/download"}]
    assert events[1]["text"] == "Click **Connect**." and events[-1]["type"] == "done"


def test_works_while_the_line_is_busy_and_has_no_question_limit(client, no_model):
    seed()
    add()
    held = [chatbot.answer_slot() for _ in range(chatbot.MAX_CONCURRENT_ANSWERS)]
    try:
        for _ in range(chatbot.RATE_LIMIT + 5):
            assert ask(client, "How do I connect to the VPN?")[0] == 200
    finally:
        for f in held:
            f.close()


@pytest.mark.parametrize("typed,same", [
    ("Connect to VPN", True), ("VPN connect please", True), ("log in to the vpn", True),
    ("How do I disconnect from the VPN?", False), ("vpn", False), ("Can I connect to the VPN?", False),
    ("How do I not connect to the VPN?", False), ("connect to the vpn error", False), ("how do I", False), ("", False)])
def test_only_the_same_question_matches(client, typed, same):
    add(aliases="log in to the VPN")
    assert bool(ra.find(typed)) is same


def test_other_questions_still_go_to_the_model(client, monkeypatch):
    seed()
    add()
    fake = FakeChat()
    monkeypatch.setattr(llm, "chat", fake)
    _, events = ask(client, "How do I hold Shift in Safe Mode?")
    assert fake.calls and "ready_made" not in events[0]


def test_page_shows_only_visible_questions(client):
    safe, _ = seed()
    add("Visible question?", resource_id=safe)
    add("Hidden question?", enabled=0)
    html = client.get("/tutorials").get_data(as_text=True)
    assert "Visible question?" in html and "Hidden question?" not in html
    assert ra.find("Hidden question?") is None
    assert html.index('id="assistantForm"') < html.index('id="assistantCommon"') < html.index("<h2>PDF guides</h2>")


def test_hidden_until_reviewed_when_its_guide_changes(it):
    safe, _ = seed()
    db.set_resource_sha256(safe, "old")
    aid = add(resource_id=safe)
    db.set_resource_sha256(safe, "new")
    assert ra.find("connect vpn") is None
    assert b"Guide changed: review" in it.get("/admin/ready-answers").data
    form = dict(question="How do I connect to the VPN?", answer="New steps", resource_id=str(safe), enabled="1")
    assert b"was replaced after" in it.get(f"/admin/ready-answers/{aid}").data
    assert it.post(f"/admin/ready-answers/{aid}", data=form).status_code == 302
    assert ra.find("connect vpn")["answer"] == "New steps"
    db.delete_resource(safe)
    assert ra.find("connect vpn") is None
    assert b"Guide deleted: review" in it.get("/admin/ready-answers").data


def test_add_edit_delete_and_validation(it):
    url = "/admin/ready-answers"
    good = dict(question="How do I reset <b>it</b>?", answer="Like this", aliases="reset thing", enabled="1")
    assert it.post(url, data=good).status_code == 302
    page = it.get(url).get_data(as_text=True)
    assert "&lt;b&gt;" in page and "<b>it</b>" not in page
    row = db.list_ready_answers()[0]
    assert row["updated_by"]
    clash = it.post(url, data=dict(question="Reset thing", answer="x", enabled="1"))
    assert clash.status_code == 400 and b"already answers" in clash.data and len(db.list_ready_answers()) == 1
    for bad in (dict(question="", answer="x"), dict(question="Real", answer=""), dict(question="how do I", answer="x"),
                dict(question="Real", answer="x" * (ra.MAX_ANSWER + 1)), dict(question="Real", answer="x", resource_id="99999")):
        assert it.post(url, data=bad).status_code == 400
    assert it.post(f"{url}/{row['id']}", data=dict(good, enabled="")).status_code == 302
    assert db.list_ready_answers()[0]["enabled"] == 0
    assert it.get(f"{url}/99999").status_code == 404
    it.post(f"{url}/{row['id']}/delete")
    assert not db.list_ready_answers()


def test_it_pages_need_the_login(client):
    aid = add()
    for method, url in (("get", "/admin/ready-answers"), ("post", "/admin/ready-answers"),
                        ("get", f"/admin/ready-answers/{aid}"), ("post", f"/admin/ready-answers/{aid}/delete")):
        assert getattr(client, method)(url).status_code == 302
    assert len(db.list_ready_answers()) == 1


def test_import_is_all_or_nothing(client, tmp_path):
    seed()
    f = tmp_path / "a.json"
    f.write_text(json.dumps([dict(question="One?", answer="1", guide="Safe Mode"), dict(question="Two?", answer="2", guide="Nope")]))
    with pytest.raises(SystemExit):
        ra.import_file(str(f))
    assert not db.list_ready_answers()
    f.write_text(json.dumps([dict(question="One?", answer="1", guide="Safe Mode"), dict(question="Two?", answer="2", aliases=["second"])]))
    ra.import_file(str(f))
    assert [r["question"] for r in ra.shown()] == ["One?", "Two?"]
    with pytest.raises(SystemExit):
        ra.import_file(str(f))
    assert len(db.list_ready_answers()) == 2
