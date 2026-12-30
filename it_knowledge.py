"""
it_knowledge.py
IT Workspace: the IT Assistant (the IT department's assistant) and its own knowledge base.

  /it/assistant              menu: Chat and SNOW DB (snow_db.py)
  /it/chat                   ask questions (answers only from IT documents)
  /it/knowledge              upload PDF or Markdown files, status, delete
  /it/knowledge/<id>/markdown  view / correct the Markdown the bot reads

Completely separate from the advisors' Tutorials assistant: IT documents
live in the it_docs table, uploads/it_docs/ and data/kb_it.db, and the IT
chat bot only searches kb_it.db (chatbot.IT profile). Everything here needs
the IT Workspace login, including downloads and the chat endpoint.

PDFs are converted to Markdown in the background (same converter as the
tutorials); Markdown uploads are used as they are. Either way the admin can
open the Markdown, fix it and save: the document is re-indexed with it.
"""
import hashlib
import os
import uuid

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from werkzeug.utils import secure_filename

import chatbot
import database as db
from auth import admin_required
from kb import config as kb_config
from kb import store as kb_store
from kb import worker as kb_worker

COL = kb_config.IT
FILE_TYPES = {"pdf": "pdf", "md": "md", "markdown": "md"}
MAX_MD_UPLOAD_BYTES = kb_config.MAX_MARKDOWN_BYTES

bp = Blueprint("it_knowledge", __name__, url_prefix="/it")


def _file_type(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return FILE_TYPES.get(ext)


def _title_from_filename(filename):
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = os.path.splitext(name)[0].replace("_", " ")
    return " ".join(name.split()) or "Untitled document"


def _sha256(file):
    h = hashlib.sha256()
    for block in iter(lambda: file.stream.read(1 << 20), b""):
        h.update(block)
    file.stream.seek(0)
    return h.hexdigest()


def _markdown_problem(file):
    """Why a Markdown upload can't be used, or None."""
    data = file.stream.read(MAX_MD_UPLOAD_BYTES + 1)
    file.stream.seek(0)
    if len(data) > MAX_MD_UPLOAD_BYTES:
        return "is over 1 MB"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "is not a UTF-8 text file"
    if "\x00" in text:
        return "is not a text file"
    if not text.strip():
        return "is empty"
    return None


def _require_doc(doc_id):
    doc = db.get_it_doc(doc_id)
    if not doc:
        abort(404, description="Document not found.")
    return doc


def _kb_docs():
    try:
        return kb_store.all_documents(col=COL)
    except Exception:  # the page must still load if kb_it.db can't be opened
        return {}


# ------------------------------------------------------------------ chat


@bp.route("/assistant")
@admin_required
def assistant():
    return render_template("it_assistant.html")


@bp.route("/chat")
@admin_required
def chat():
    docs = db.list_it_docs()
    kb = _kb_docs()
    return render_template(
        "it_chat.html",
        docs=docs,
        downloads=[d for d in docs if not chatbot.is_markdown_file(d)],  # Markdown is never offered here
        indexed={i for i, d in kb.items() if d["status"] == kb_store.INDEXED},
        assistant_ready=chatbot.ready(COL),
    )


@bp.post("/chat/ask")
@admin_required
def ask():
    return chatbot.answer(chatbot.IT)


# ------------------------------------------------------------- documents


@bp.route("/knowledge")
@admin_required
def manage(error=None, status=200):
    return render_template(
        "it_knowledge.html",
        docs=db.list_it_docs(),
        kb_docs=_kb_docs(),
        error=error,
        uploaded=request.args.get("uploaded", type=int) if not error else None,
    ), status


@bp.post("/knowledge/upload")
@admin_required
def upload():
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not files:
        return manage(error="Choose at least one PDF or Markdown (.md) file.", status=400)
    # Check every file before saving any: no half-uploaded batches.
    problems = []
    for f in files:
        kind = _file_type(f.filename)
        if not kind:
            problems.append(f"{f.filename} (only PDF or .md files)")
        elif kind == "md":
            why = _markdown_problem(f)
            if why:
                problems.append(f"{f.filename} ({why})")
    if problems:
        return manage(error="Nothing was uploaded. Fix or remove: " + "; ".join(problems), status=400)

    typed_title = request.form.get("title", "").strip() if len(files) == 1 else ""
    os.makedirs(kb_config.source_dir(COL), exist_ok=True)
    saved, seen = 0, {}
    for f in files:
        sha = _sha256(f)
        existing = db.find_it_doc_by_sha256(sha)
        if existing or sha in seen:
            flash(f"Skipped {f.filename}: it is already uploaded as “{existing['title'] if existing else seen[sha]}”.")
            continue
        kind = _file_type(f.filename)
        title = typed_title or _title_from_filename(f.filename)
        seen[sha] = title
        safe = secure_filename(f.filename) or f"document.{kind}"
        stored = f"{uuid.uuid4().hex[:12]}_{safe}"
        f.save(os.path.join(kb_config.source_dir(COL), stored))
        doc_id = db.add_it_doc(title, kind, stored, f.filename, sha)
        kb_store.enqueue(doc_id, sha, col=COL)
        saved += 1
    if saved:
        kb_worker.spawn()
    return redirect(url_for(".manage", uploaded=saved))


@bp.route("/knowledge/<int:doc_id>/download")
@admin_required
def download(doc_id):
    doc = _require_doc(doc_id)
    path = os.path.join(kb_config.source_dir(COL), doc["filename"])
    if not os.path.exists(path):
        abort(404, description="File missing on disk.")
    return send_file(path, as_attachment=True, download_name=doc["original_filename"])


@bp.post("/knowledge/<int:doc_id>/delete")
@admin_required
def delete(doc_id):
    doc = db.get_it_doc(doc_id)
    if doc:
        path = os.path.join(kb_config.source_dir(COL), doc["filename"])
        if os.path.exists(path):
            os.remove(path)
        db.delete_it_doc(doc_id)
        kb_store.delete_document(doc_id, col=COL)  # Markdown, chunks, vectors
        flash(f"Deleted “{doc['title']}”.")
    return redirect(url_for(".manage"))


@bp.post("/knowledge/<int:doc_id>/reindex")
@admin_required
def reindex(doc_id):
    """Index / Retry, and "start over from the uploaded file" in the
    Markdown editor (from_source=1 discards edited Markdown)."""
    doc = _require_doc(doc_id)
    from_source = request.form.get("from_source") == "1"
    kb_worker.enqueue_and_spawn(doc_id, doc["sha256"], keep_edits=not from_source, col=COL)
    flash(f"“{doc['title']}” is queued for indexing.")
    if request.form.get("next") == "markdown":
        return redirect(url_for(".markdown", doc_id=doc_id))
    return redirect(url_for(".manage"))


@bp.route("/knowledge/<int:doc_id>/markdown", methods=["GET", "POST"])
@admin_required
def markdown(doc_id):
    doc = _require_doc(doc_id)
    error = None
    if request.method == "POST":
        text = request.form.get("markdown", "").replace("\r\n", "\n")
        if not text.strip():
            error = "The Markdown is empty. To start over, use the button below the editor."
        elif len(text.encode("utf-8")) > kb_config.MAX_MARKDOWN_BYTES:
            error = "The Markdown is over 1 MB."
        else:
            kb_store.save_edited_markdown(doc_id, text.rstrip() + "\n", doc["sha256"], col=COL)
            kb_worker.spawn()
            flash("Saved. The document is being re-indexed with your Markdown.")
            return redirect(url_for(".markdown", doc_id=doc_id))
    text = request.form.get("markdown") if error else kb_store.read_markdown(doc_id, col=COL)
    return render_template(
        "it_markdown.html",
        doc=doc,
        kb=kb_store.get(doc_id, col=COL),
        markdown=text,
        chunks=kb_store.chunks_for(doc_id, col=COL),
        error=error,
    )


@bp.route("/knowledge/status")
@admin_required
def status():
    """Polled by the Manage IT Knowledge page while documents are indexed."""
    return jsonify({
        str(i): {"status": d["status"], "chunks": d["chunks"], "error": d["error"]}
        for i, d in _kb_docs().items()
    })
