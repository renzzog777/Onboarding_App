"""
automations/
Admin-only Automations module. Each automation is a section of the
/automations hub; the first one is Maestro.

Maestro: takes the Training Roster and the Credentials Roster (Excel or CSV)
and builds the Onboarding file (automations/maestro.py holds the rules).
Every run is kept in its own folder under data/automations/maestro/<run id>/
with the two inputs and, once generated, the output. The rosters hold
personal data, so the pages are admin-only and each run can be deleted.
"""
import json
import os
import re
import secrets
import shutil
from datetime import datetime
from functools import wraps

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from . import maestro
from .workbook import ALLOWED_EXTENSIONS, WorkbookError, summarize

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS_DIR = os.environ.get(
    "MAESTRO_RUNS_DIR", os.path.join(BASE_DIR, "data", "automations", "maestro")
)
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
# One example of a finished Onboarding file, uploaded once so the rules can
# be checked against it. Replacing it overwrites the previous one.
REFERENCE_DIR = os.path.join(RUNS_DIR, "reference")
INPUTS = (
    ("training", "Training Roster"),
    ("credentials", "Credentials Roster"),
)

bp = Blueprint("automations", __name__, url_prefix="/automations")


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def _ext(filename):
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _run_dir(run_id):
    if not RUN_ID_RE.match(run_id):
        abort(404)
    path = os.path.join(RUNS_DIR, run_id)
    if not os.path.isdir(path):
        abort(404, description="Run not found.")
    return path


def _load_run(run_id):
    with open(os.path.join(_run_dir(run_id), "run.json")) as f:
        return json.load(f)


def _save_run(run):
    with open(os.path.join(RUNS_DIR, run["id"], "run.json"), "w") as f:
        json.dump(run, f, indent=2)


def _list_runs(limit=20):
    if not os.path.isdir(RUNS_DIR):
        return []
    runs = []
    for name in sorted(os.listdir(RUNS_DIR), reverse=True):
        if RUN_ID_RE.match(name) and os.path.exists(os.path.join(RUNS_DIR, name, "run.json")):
            runs.append(_load_run(name))
        if len(runs) >= limit:
            break
    return runs


def _load_reference():
    path = os.path.join(REFERENCE_DIR, "reference.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


@bp.route("/")
@admin_required
def index():
    return render_template("automations/index.html")


@bp.route("/maestro")
@admin_required
def maestro_page():
    run_id = request.args.get("run")
    run = _load_run(run_id) if run_id else None
    return render_template(
        "automations/maestro.html",
        inputs=INPUTS,
        accept=",".join("." + e for e in sorted(ALLOWED_EXTENSIONS)),
        run=run,
        runs=_list_runs(),
        rules_ready=maestro.RULES_READY,
        reference=_load_reference(),
    )


def _save_reference(f):
    if os.path.isdir(REFERENCE_DIR):
        shutil.rmtree(REFERENCE_DIR)
    os.makedirs(REFERENCE_DIR)
    stored = f"onboarding.{_ext(f.filename)}"
    path = os.path.join(REFERENCE_DIR, stored)
    f.save(path)
    ref = {"filename": f.filename, "stored": stored,
           "uploaded_at": datetime.now().isoformat(timespec="seconds")}
    try:
        ref["sheets"] = summarize(path)
    except WorkbookError as e:
        ref["error"] = str(e)
    with open(os.path.join(REFERENCE_DIR, "reference.json"), "w") as out:
        json.dump(ref, out, indent=2)


@bp.route("/maestro/reference/download")
@admin_required
def maestro_reference_download():
    ref = _load_reference()
    if not ref:
        abort(404)
    return send_file(os.path.join(REFERENCE_DIR, ref["stored"]), as_attachment=True,
                     download_name=ref["filename"])


@bp.route("/maestro/run", methods=["POST"])
@admin_required
def maestro_run():
    """One form for everything: the two rosters (both or neither) and, when
    chosen, the reference Onboarding file. Every chosen file is saved."""
    picked = lambda key: request.files.get(key) if request.files.get(key) and request.files[key].filename else None
    reference = picked("reference")
    files = {key: picked(key) for key, _ in INPUTS}
    chosen = [key for key, f in files.items() if f]

    if not reference and not chosen:
        flash("Choose the Training Roster and the Credentials Roster.")
        return redirect(url_for(".maestro_page"))
    for key, label in INPUTS + (("reference", "Onboarding file"),):
        f = reference if key == "reference" else files[key]
        if f and _ext(f.filename) not in ALLOWED_EXTENSIONS:
            flash(f"{label}: use an Excel (.xlsx, .xlsm, .xls) or .csv file. Nothing was uploaded.")
            return redirect(url_for(".maestro_page"))
    if chosen and len(chosen) < len(INPUTS):
        missing = next(label for key, label in INPUTS if not files[key])
        flash(f"Choose the {missing} file too. Nothing was uploaded.")
        return redirect(url_for(".maestro_page"))

    if reference:
        _save_reference(reference)
        if not chosen:
            flash("Reference Onboarding file uploaded.")
            return redirect(url_for(".maestro_page") + "#reference")
        flash("Reference Onboarding file uploaded.")

    run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    run_path = os.path.join(RUNS_DIR, run_id)
    os.makedirs(run_path)
    run = {"id": run_id, "created_at": datetime.now().isoformat(timespec="seconds"),
           "inputs": {}, "output": None, "status": "read", "message": ""}

    paths = {}
    for key, label in INPUTS:
        f = files[key]
        stored = f"{key}.{_ext(f.filename)}"
        path = os.path.join(run_path, stored)
        f.save(path)
        paths[key] = path
        entry = {"label": label, "filename": f.filename, "stored": stored}
        try:
            entry["sheets"] = summarize(path)
        except WorkbookError as e:
            entry["error"] = str(e)
            run["status"] = "failed"
            run["message"] = f"{label}: {e}"
        run["inputs"][key] = entry

    if run["status"] != "failed":
        out_name = maestro.output_filename()
        try:
            stats = maestro.build_onboarding(
                paths["training"], paths["credentials"], os.path.join(run_path, out_name)
            )
            run["status"] = "generated"
            run["output"] = out_name
            run["message"] = stats or ""
        except NotImplementedError:
            run["status"] = "read"
            run["message"] = ("Both files were read. The Onboarding file rules are not "
                              "set up yet, so no output was generated.")
        except maestro.MaestroError as e:
            run["status"] = "failed"
            run["message"] = str(e)

    _save_run(run)
    return redirect(url_for(".maestro_page", run=run_id))


@bp.route("/maestro/<run_id>/<kind>")
@admin_required
def maestro_download(run_id, kind):
    run = _load_run(run_id)
    if kind == "output":
        name = run.get("output")
        download_name = name
    elif kind in run["inputs"]:
        name = run["inputs"][kind]["stored"]
        download_name = run["inputs"][kind]["filename"]
    else:
        abort(404)
    if not name:
        abort(404)
    return send_file(os.path.join(_run_dir(run_id), name), as_attachment=True,
                     download_name=download_name)


@bp.route("/maestro/<run_id>/delete", methods=["POST"])
@admin_required
def maestro_delete(run_id):
    shutil.rmtree(_run_dir(run_id))
    flash("Run deleted.")
    return redirect(url_for(".maestro_page"))
