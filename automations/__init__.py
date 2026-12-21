"""
automations/
Admin-only Automations module. Each automation is a section of the
/automations hub; the first one is Maestro.

Maestro: takes the Training Roster and the Credentials Roster (Excel or CSV)
and builds the Onboarding file (automations/maestro.py holds the rules).
Every run is kept in its own folder under data/automations/maestro/<run id>/
with the two inputs and the output. The rosters hold
personal data, so the pages are admin-only and each run can be deleted.
"""
import io
import json
import os
import re
import secrets
import shutil
from datetime import datetime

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

from auth import admin_required

from . import maestro, tracker
from .workbook import ALLOWED_EXTENSIONS

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS_DIR = os.environ.get(
    "MAESTRO_RUNS_DIR", os.path.join(BASE_DIR, "data", "automations", "maestro")
)
RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
INPUTS = (
    ("training", "Training Roster"),
    ("credentials", "Credentials Roster"),
)

bp = Blueprint("automations", __name__, url_prefix="/automations")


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
    )


@bp.route("/maestro/run", methods=["POST"])
@admin_required
def maestro_run():
    picked = lambda key: request.files.get(key) if request.files.get(key) and request.files[key].filename else None
    files = {key: picked(key) for key, _ in INPUTS}
    for key, label in INPUTS:
        if not files[key]:
            flash(f"Choose the {label} file too. Nothing was uploaded."
                  if any(files.values()) else "Choose the Training Roster and the Credentials Roster.")
            return redirect(url_for(".maestro_page"))
        if _ext(files[key].filename) not in ALLOWED_EXTENSIONS:
            flash(f"{label}: use an Excel (.xlsx, .xlsm, .xls) or .csv file. Nothing was uploaded.")
            return redirect(url_for(".maestro_page"))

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
        run["inputs"][key] = {"label": label, "filename": f.filename, "stored": stored}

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
    if kind == "classes":
        if not run.get("output"):
            abort(404)
        data = maestro.classes_zip(os.path.join(_run_dir(run_id), run["output"]))
        zip_name = os.path.splitext(run["output"])[0] + "_classes.zip"
        return send_file(io.BytesIO(data), mimetype="application/zip",
                         as_attachment=True, download_name=zip_name)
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


# ---------- Maestro > Alternative Tracker ----------

@bp.route("/maestro/tracker")
@admin_required
def tracker_page():
    run_id = request.args.get("run")
    run = tracker.load_run(run_id) if run_id else None
    if run_id and not run:
        abort(404)
    return render_template(
        "automations/tracker.html",
        run=run,
        runs=tracker.list_runs(),
        inputs=tracker.INPUTS,
        run_accept=",".join("." + e for e in sorted(ALLOWED_EXTENSIONS)),
        examples=tracker.list_examples(),
        accept=",".join("." + e for e in sorted(tracker.EXAMPLE_EXTENSIONS)),
        rules_ready=tracker.RULES_READY,
        roles=tracker.ROLES,
        role_labels=tracker.ROLE_LABELS,
        notes_max=tracker.NOTES_MAX,
    )


@bp.route("/maestro/tracker/examples", methods=["POST"])
@admin_required
def tracker_example_upload():
    try:
        example = tracker.save_example(
            {key: request.files.get(key) for key, _, _ in tracker.ROLES},
            request.form.get("notes", ""))
    except tracker.ExampleError as e:
        flash(str(e))
    else:
        names = ", ".join(tracker.ROLE_LABELS[k] for k in example["files"])
        flash(f"Sample uploaded: {names}.", "ok")
    return redirect(url_for(".tracker_page"))


@bp.route("/maestro/tracker/examples/<example_id>/<role>/download")
@admin_required
def tracker_example_download(example_id, role):
    example = tracker.load_example(example_id)
    if not example or role not in example["files"]:
        abort(404)
    entry = example["files"][role]
    return send_file(os.path.join(tracker.example_dir(example_id), entry["stored"]),
                     as_attachment=True, download_name=entry["filename"])


@bp.route("/maestro/tracker/examples/<example_id>/delete", methods=["POST"])
@admin_required
def tracker_example_delete(example_id):
    if not tracker.delete_example(example_id):
        abort(404)
    flash("Sample deleted.", "ok")
    return redirect(url_for(".tracker_page"))


@bp.route("/maestro/tracker/run", methods=["POST"])
@admin_required
def tracker_run():
    try:
        run = tracker.new_run({key: request.files.get(key) for key, _ in tracker.INPUTS})
    except tracker.TrackerError as e:
        flash(str(e), "run")
        return redirect(url_for(".tracker_page"))
    return redirect(url_for(".tracker_page", run=run["id"]))


@bp.route("/maestro/tracker/runs/<run_id>/<kind>")
@admin_required
def tracker_run_download(run_id, kind):
    run = tracker.load_run(run_id)
    if not run:
        abort(404)
    if kind == "output" and run.get("output"):
        name, download_name = run["output"], run["output"]
    elif kind in run["inputs"]:
        name, download_name = run["inputs"][kind]["stored"], run["inputs"][kind]["filename"]
    else:
        abort(404)
    return send_file(os.path.join(tracker.run_dir(run_id), name), as_attachment=True,
                     download_name=download_name)


@bp.route("/maestro/tracker/runs/<run_id>/delete", methods=["POST"])
@admin_required
def tracker_run_delete(run_id):
    if not tracker.delete_run(run_id):
        abort(404)
    flash("Run deleted.", "run-ok")
    return redirect(url_for(".tracker_page"))
