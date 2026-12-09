"""IT Assistant + Manage IT Knowledge: PDF/MD uploads, PDF -> Markdown,
a knowledge base fully separate from the advisors' Tutorials assistant,
and everything behind the IT Workspace login. Embeddings are the
bag-of-words fake and the chat model is faked: no Ollama needed."""
import it_login  # noqa: E402
import io
import json
import os

import pymupdf
import pytest

import app as app_module
import chatbot
import database as db
from ai import llm
from kb import config, store, worker
from kb_fakes import fake_embed

VPN_MD = """# VPN error 809

## Cause
The firewall blocks the L2TP ports on the home router.

## Solution
Open UDP ports 500 and 4500 on the router, then reconnect the VPN client.
"""


def make_pdf(sections, title="Doc"):
    doc = pymupdf.open()
    html = f"<h1>{title}</h1>" + "".join(f"<h2>{h}</h2><p>{p}</p>" for h, p in sections)
    page = doc.new_page()
    page.insert_htmlbox(page.rect + (40, 40, -40, -40), html)
    return doc.tobytes()


PRINTER_PDF = make_pdf([
    ("Spooler stuck", "Restart the print spooler service and clear the stuck print queue."),
    ("Driver", "Reinstall the printer driver from the vendor portal."),
], title="Printer issues")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for k in ("GEMINI_API_KEY", "LLM_PROVIDER", "EMBED_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(llm, "embed", fake_embed)
    if os.path.exists(chatbot.RATE_DB):
        os.remove(chatbot.RATE_DB)
    for d in db.list_it_docs():
        db.delete_it_doc(d["id"])
    for r in db.list_resources():
        db.delete_resource(r["id"])
    for col in config.COLLECTIONS:
        if os.path.exists(config.db_path(col)):
            store.reset_index(col=col)
            with store.connect(col) as c:
                c.execute("DELETE FROM kb_documents")
    yield


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def it(client):
    with client.session_transaction() as s:
        it_login.login_it(s)
    return client


def upload(client, *files, title=""):
    return client.post(
        "/it/knowledge/upload",
        data={"title": title, "file": [(io.BytesIO(data), name) for name, data in files]},
        content_type="multipart/form-data",
    )


def doc_id(title):
    return next(d["id"] for d in db.list_it_docs() if d["title"] == title)


class FakeChat:
    def __init__(self):
        self.calls = []

    def __call__(self, messages, stream=True, **kw):
        self.calls.append(messages)
        return iter(["Open ", "UDP 500 and 4500."])


def ask(client, url, question):
    res = client.post(url, json={"question": question, "history": []})
    events = ([json.loads(x) for x in res.get_data(as_text=True).splitlines() if x.strip()]
              if res.mimetype == "application/x-ndjson" else None)
    return res, events


# ------------------------------------------------------------------ access


@pytest.mark.parametrize("url", ["/it/chat", "/it/knowledge", "/it/knowledge/1/download",
                                 "/it/knowledge/1/markdown", "/it/knowledge/status"])
def test_pages_need_the_it_login(client, url):
    r = client.get(url)
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_chat_endpoint_needs_the_it_login(client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    r = client.post("/it/chat/ask", json={"question": "vpn"})
    assert r.status_code == 401 and "Log in" in r.get_json()["error"]


def test_it_workspace_has_the_new_tiles(it):
    page = it.get("/it").data.decode()
    assert 'class="home-tile" href="/it/chat"' in page
    assert 'class="home-tile" href="/it/knowledge"' in page


# ----------------------------------------------------------------- uploads


def test_pdf_is_converted_and_md_is_used_as_is(it):
    r = upload(it, ("Printer_Issues.pdf", PRINTER_PDF), ("VPN_Error_809.md", VPN_MD.encode()))
    assert r.status_code == 302 and "uploaded=2" in r.headers["Location"]
    pdf_id, md_id = doc_id("Printer Issues"), doc_id("VPN Error 809")
    assert worker.run_pending(log=lambda m: None) == {("it", pdf_id): "indexed", ("it", md_id): "indexed"}

    pdf_md = store.read_markdown(pdf_id, col=config.IT)
    assert "# **Printer issues**" in pdf_md and "## **Spooler stuck**" in pdf_md and "print spooler" in pdf_md
    assert store.read_markdown(md_id, col=config.IT) == VPN_MD
    assert any("UDP ports 500" in c["text"] for c in store.chunks_for(md_id, col=config.IT))

    page = it.get("/it/knowledge").data.decode()
    assert page.count("Indexed</span>") == 2 and "Markdown</span>" in page and "PDF</span>" in page


def test_bad_files_reject_the_whole_batch(it):
    r = upload(it, ("ok.md", VPN_MD.encode()), ("notes.docx", b"PK..."), ("bin.md", b"\xff\xfe\x00bad"))
    page = r.data.decode()
    assert r.status_code == 400 and "Nothing was uploaded" in page
    assert "notes.docx (only PDF or .md files)" in page and "bin.md (is not" in page
    assert db.list_it_docs() == []


def test_empty_md_and_duplicates(it):
    assert "is empty" in upload(it, ("blank.md", b"  \n")).data.decode()
    upload(it, ("VPN.md", VPN_MD.encode()))
    upload(it, ("Copy of VPN.md", VPN_MD.encode()))
    assert [d["title"] for d in db.list_it_docs()] == ["VPN"]
    assert "already uploaded as “VPN”" in it.get("/it/knowledge").data.decode()


def test_download_markdown_edit_revert_and_delete(it):
    upload(it, ("VPN.md", VPN_MD.encode()))
    i = doc_id("VPN")
    worker.run_pending(log=lambda m: None)
    d = it.get(f"/it/knowledge/{i}/download")
    assert d.status_code == 200 and d.data == VPN_MD.encode()

    it.post(f"/it/knowledge/{i}/markdown", data={"markdown": "# VPN\n\nUse the backup gateway vpn2.\n"})
    worker.run_pending(log=lambda m: None)
    assert store.get(i, col=config.IT)["md_edited"] == 1
    assert "backup gateway" in store.chunks_for(i, col=config.IT)[0]["text"]
    assert "Revert to the uploaded file" in it.get(f"/it/knowledge/{i}/markdown").data.decode()

    it.post(f"/it/knowledge/{i}/reindex", data={"from_source": "1"})
    worker.run_pending(log=lambda m: None)
    assert store.read_markdown(i, col=config.IT) == VPN_MD

    path = os.path.join(config.IT_DOCS_DIR, db.get_it_doc(i)["filename"])
    it.post(f"/it/knowledge/{i}/delete")
    assert db.get_it_doc(i) is None and not os.path.exists(path)
    assert store.get(i, col=config.IT) is None and store.read_markdown(i, col=config.IT) is None


# -------------------------------------------------------- the two chat bots


def seed_both():
    """An advisor guide and an IT document about different things."""
    rid = db.add_resource("Safe Mode", "pdf", "x.pdf", "Safe Mode.pdf")
    chunks = [{"ord": 0, "section": "Hold Shift",
               "text": "Hold the Shift key and click Continue in Safe Mode.", "words": 10}]
    store.enqueue(rid)
    store.replace_chunks(rid, "Safe Mode", chunks, fake_embed(["Safe Mode › Hold Shift\n\n" + chunks[0]["text"]]),
                         model="m")
    return rid


def test_it_bot_answers_from_it_documents_only(it, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    fake = FakeChat()
    monkeypatch.setattr(llm, "chat", fake)
    seed_both()
    upload(it, ("VPN_Error_809.md", VPN_MD.encode()))
    worker.run_pending(log=lambda m: None)
    i = doc_id("VPN Error 809")

    res, events = ask(it, "/it/chat/ask", "How do I fix VPN error 809 L2TP ports?")
    assert res.status_code == 200
    sources = events[0]["sources"]
    assert sources and all(s["url"] is None for s in sources)  # a Markdown source is cited, never offered for download
    prompt = fake.calls[0]
    assert "support assistant for the IT department" in prompt[0]["content"]
    assert "Never suggest a wipe before the checks in TRIAGE-001" in prompt[0]["content"]
    assert "Quote the article ID" in prompt[0]["content"]
    assert prompt[-1]["content"].endswith(chatbot.IT.reminder) and "VPN-001" in chatbot.IT.reminder
    assert chatbot.ADVISOR.reminder == ""
    assert "UDP ports 500" in prompt[-1]["content"] and "Shift key" not in prompt[-1]["content"]

    # the IT bot never answers from advisor guides
    res, events = ask(it, "/it/chat/ask", "Hold the Shift key and click Continue in Safe Mode")
    text = "".join(e.get("text", "") for e in events)
    assert len(fake.calls) == 1 and text.startswith(chatbot.IT_REFUSAL)


def test_advisor_bot_never_sees_it_documents(it, client, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    fake = FakeChat()
    monkeypatch.setattr(llm, "chat", fake)
    seed_both()
    upload(it, ("VPN_Error_809.md", VPN_MD.encode()))
    worker.run_pending(log=lambda m: None)

    res, events = ask(client, "/tutorials/assistant", "How do I fix VPN error 809 L2TP ports?")
    text = "".join(e.get("text", "") for e in events)
    assert fake.calls == [] and text.startswith(chatbot.REFUSAL)
    assert "TRIAGE-001" not in chatbot.SYSTEM_PROMPT  # T3 rules are for the IT bot only
    assert "VPN" not in client.get("/tutorials").data.decode()
    # and the stores are separate files
    assert config.db_path(config.IT) != config.db_path(config.TUTORIALS)
    assert all(h["title"] != "VPN Error 809" for h in store.search(fake_embed(["vpn 809"])[0], k=10))


def test_chat_page_states(it, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    assert "No documents yet" in it.get("/it/chat").data.decode()
    upload(it, ("VPN.md", VPN_MD.encode()))
    page = it.get("/it/chat").data.decode()
    assert "0 of 1 ready" in page and "updates by itself" in page and 'data-status="/it/knowledge/status"' in page
    worker.run_pending(log=lambda m: None)
    page = it.get("/it/chat").data.decode()
    assert 'data-endpoint="/it/chat/ask"' in page and "not indexed yet" not in page


def test_markdown_files_are_never_offered_in_the_chats(it, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setattr(llm, "chat", FakeChat())
    upload(it, ("Printer_Issues.pdf", PRINTER_PDF), ("VPN_Error_809.md", VPN_MD.encode()))
    worker.run_pending(log=lambda m: None)
    pdf_id, md_id = doc_id("Printer Issues"), doc_id("VPN Error 809")
    page = it.get("/it/chat").data.decode()
    assert f"/it/knowledge/{pdf_id}/download" in page and "Printer Issues" in page
    assert f"/it/knowledge/{md_id}/download" not in page and "VPN Error 809" not in page
    assert "Markdown" not in page.split("Documents in the knowledge base")[1]
    # Sources: the PDF links to its file, the Markdown file is named without a link.
    with app_module.app.test_request_context():
        out = chatbot.sources_for([{"resource_id": pdf_id, "title": "Printer Issues", "section": "x"},
                                   {"resource_id": md_id, "title": "VPN Error 809", "section": "y"}], chatbot.IT)
    assert out[0]["url"] == f"/it/knowledge/{pdf_id}/download" and out[1]["url"] is None
    # IT staff can still download it from Manage IT Knowledge.
    assert f"/it/knowledge/{md_id}/download" in it.get("/it/knowledge").data.decode()
    assert it.get(f"/it/knowledge/{md_id}/download").status_code == 200


def test_advisor_chat_never_offers_markdown(client):
    pdf = db.add_resource("Safe Mode", "pdf", "x.pdf", "Safe Mode.pdf")
    md = db.add_resource("Notes", "pdf", "notes.md", "notes.md")
    page = client.get("/tutorials").data.decode()
    assert f"/tutorials/{pdf}/download" in page and f"/tutorials/{md}/download" not in page
    assert client.get(f"/tutorials/{md}/download").status_code == 404
    with app_module.app.test_request_context():
        out = chatbot.sources_for([{"resource_id": md, "title": "Notes", "section": ""}])
    assert out[0]["url"] is None
