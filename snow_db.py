"""
snow_db.py
IT Workspace > IT Assistant > SNOW DB: the tickets of the retired ticketing
system, to look up by advisor's name, CIM number or issue.

  /it/snow-db                    search, upload, list of uploads
  /it/snow-db/ticket/<id>        one ticket with every column of the CSV
  /it/snow-db/upload/<token>     choose which column is which, then import
  /it/snow-db/upload/<token>/progress   the import running, then its result

The import runs in a background thread because a whole database can take
longer than the tunnel lets a request last. One import at a time, held by a
file lock: a "running" import whose lock is free was cut off by a restart
(nothing was saved, see snow_store.import_files).

Uploaded files wait in data/snow_uploads/<token>/ (SNOW_UPLOADS_DIR) and are
deleted once imported, or after a day.
"""
import fcntl
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from itertools import islice

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

import snow_store as store
from auth import admin_required

UPLOADS_DIR = os.environ.get("SNOW_UPLOADS_DIR") or os.path.join(store.BASE_DIR, "data", "snow_uploads")
PER_PAGE = 50
KEEP_SECONDS = 24 * 3600
TOKEN_RE = re.compile(r"[0-9a-f]{32}")
TOO_LARGE = ("That upload is over the 100 MB limit. Compress the CSV into a .zip (usually about ten times smaller), "
             "or upload it in parts.")

log = logging.getLogger(__name__)
bp = Blueprint("snow_db", __name__, url_prefix="/it/snow-db")


# ------------------------------------------------------- search and view


def _criteria():
    return {k: request.args.get(k, "").strip()[:200] for k in store.SEARCHABLE}


@bp.route("")
@admin_required
def index(error=None, status=200):
    criteria = _criteria()
    page = min(max(request.args.get("page", 1, type=int), 1), 1_000_000)
    found, tickets = store.search(**criteria, page=page, per_page=PER_PAGE)
    return render_template(
        "snow_db/index.html",
        criteria=criteria,
        searching=any(criteria.values()),
        total=store.ticket_count(),
        found=found,
        tickets=tickets,
        page=page,
        pages=max(1, -(-found // PER_PAGE)),
        imports=store.list_imports(),
        error=error,
        too_large=TOO_LARGE,
    ), status


@bp.route("/ticket/<int:ticket_id>")
@admin_required
def ticket(ticket_id):
    row = store.get_ticket(ticket_id)
    if not row:
        abort(404, description="Ticket not found.")
    return render_template("snow_db/ticket.html", t=row, fields=json.loads(row["data"]), criteria=_criteria(),
                           page=request.args.get("page", 1, type=int))


# ---------------------------------------------------------------- upload


def _folder(token):
    folder = os.path.join(UPLOADS_DIR, token)
    if not TOKEN_RE.fullmatch(token) or not os.path.isdir(folder):
        abort(404, description="That upload is no longer here. Upload the file again.")
    return folder


def _read_json(folder, name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _write_json(folder, name, value):
    path = os.path.join(folder, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(value, f)
    os.replace(path + ".tmp", path)  # readers never see half a file


def _take_lock():
    """The import lock, or None while another import has it."""
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    f = open(os.path.join(UPLOADS_DIR, "import.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()
        return None


def _remove_old_uploads():
    lock = _take_lock()
    if not lock:
        return  # an import is reading its files
    with lock:
        for name in os.listdir(UPLOADS_DIR):
            path = os.path.join(UPLOADS_DIR, name)
            if TOKEN_RE.fullmatch(name) and time.time() - os.path.getmtime(path) > KEEP_SECONDS:
                shutil.rmtree(path, ignore_errors=True)


def _sources(folder):
    files = _read_json(folder, "files.json") or []
    return store.open_sources([(os.path.join(folder, stored), name) for stored, name in files])


@bp.post("/upload")
@admin_required
def upload():
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not files:
        return index(error="Choose at least one .csv file.", status=400)
    wrong = [f.filename for f in files if not f.filename.lower().endswith((".csv", ".zip"))]
    if wrong:
        return index(error="Only .csv files, or a .zip with .csv files inside: " + ", ".join(wrong), status=400)

    _remove_old_uploads()
    token = secrets.token_hex(16)
    folder = os.path.join(UPLOADS_DIR, token)
    os.makedirs(folder)
    names = []
    try:
        for i, f in enumerate(files):
            stored = f"{i}.upload"  # never the browser's file name
            f.save(os.path.join(folder, stored))
            names.append((stored, f.filename.replace("\\", "/").rsplit("/", 1)[-1]))
        _write_json(folder, "files.json", names)
        _sources(folder)
    except store.CsvProblem as e:
        shutil.rmtree(folder, ignore_errors=True)
        return index(error=f"Nothing was uploaded. {e}", status=400)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return redirect(url_for(".columns", token=token))


@bp.route("/upload/<token>")
@admin_required
def columns(token, error=None, chosen=None, status=200):
    folder = _folder(token)
    if _read_json(folder, "status.json"):
        return redirect(url_for(".progress", token=token))
    sources = _sources(folder)
    headers = store.all_headers(sources)
    return render_template(
        "snow_db/columns.html",
        token=token,
        sources=sources,
        headers=headers,
        roles=store.ROLES,
        chosen=chosen or store.guess_columns(headers),
        sample=[record for record, _ in islice(sources[0].rows(), 5)],
        total=store.ticket_count(),
        error=error,
    ), status


@bp.post("/upload/<token>/import")
@admin_required
def start_import(token):
    folder = _folder(token)
    if _read_json(folder, "status.json"):
        return redirect(url_for(".progress", token=token))  # pressed twice
    sources = _sources(folder)
    headers = store.all_headers(sources)
    chosen = {role: request.form.get(role, "") for role in store.ROLES}
    chosen = {role: h if h in headers else "" for role, h in chosen.items()}
    picked = [h for h in chosen.values() if h]
    error = None
    if not any(chosen[r] for r in store.SEARCHABLE):
        error = "Choose the column for at least one of: advisor's name, CIM number, issue."
    elif len(picked) != len(set(picked)):
        error = "The same column is chosen twice."
    if error:
        return columns(token, error=error, chosen=chosen, status=400)
    lock = _take_lock()
    if not lock:
        return columns(token, error="Another import is running. Try again when it finishes.", chosen=chosen, status=409)
    _write_json(folder, "status.json", {"state": "running", "done": 0, "total": 0})
    who = session.get("user_full_name") or session.get("username") or ""
    _run_in_background(_import, folder, lock, sources, chosen, who, request.form.get("replace") == "1")
    return redirect(url_for(".progress", token=token))


def _run_in_background(work, *args):
    threading.Thread(target=work, args=args, daemon=True).start()


def _import(folder, lock, sources, chosen, who, replace):
    def progress(done, total):
        _write_json(folder, "status.json", {"state": "running", "done": done, "total": total})

    with lock:
        try:
            result = {"state": "done", **store.import_files(sources, chosen, who, replace, progress)}
        except store.CsvProblem as e:
            result = {"state": "failed", "error": str(e)}
        except Exception:
            log.exception("SNOW DB import failed")
            result = {"state": "failed", "error": "Something went wrong on the server while importing."}
        _write_json(folder, "status.json", result)
        for stored, _ in _read_json(folder, "files.json") or []:
            os.remove(os.path.join(folder, stored))


def _status(folder):
    status = _read_json(folder, "status.json")
    if status and status["state"] == "running":
        lock = _take_lock()
        if lock:
            lock.close()
            status = _read_json(folder, "status.json")  # it may have finished just now
            if status["state"] == "running":
                status = {"state": "failed", "error": "The server restarted during the import."}
    return status


@bp.route("/upload/<token>/progress")
@admin_required
def progress(token):
    status = _status(_folder(token))
    if not status:
        return redirect(url_for(".columns", token=token))
    if request.args.get("json"):
        return jsonify(status)
    return render_template("snow_db/progress.html", token=token, status=status)


@bp.post("/upload/<token>/cancel")
@admin_required
def cancel(token):
    folder = _folder(token)
    if not _read_json(folder, "status.json"):
        shutil.rmtree(folder, ignore_errors=True)
        flash("Upload cancelled. Nothing was imported.")
    return redirect(url_for(".index"))


@bp.post("/imports/<int:import_id>/delete")
@admin_required
def delete_import(import_id):
    lock = _take_lock()
    if not lock:
        return index(error="An import is running. Try again when it finishes.", status=409)
    with lock:
        n = store.delete_import(import_id)
    if n is not None:
        flash(f"Deleted the upload and its {n:,} ticket{'' if n == 1 else 's'}.")
    return redirect(url_for(".index"))
