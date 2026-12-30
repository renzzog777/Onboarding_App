"""
app.py
Onboarding Test Webapp - Flask entry point.

Flow:
  /               -> advisor enters full name + CIM number
  /test/mouse/<token>     -> mouse test
  /test/keyboard/<token>  -> keyboard test
  /test/headset/<token>   -> headset (speaker + mic) test
  /test/webcam/<token>    -> webcam test
  /test/network/<token>   -> network test (last step -> auto-generates PDF + saves)
  /result/<token>         -> shows final result
  The token is random (database.new_token), so a session's pages can only be
  reached through the link the advisor was given.
  /history        -> searchable list of past sessions
"""
import base64
import hashlib
import json
import os
import re
import shutil
import secrets
import subprocess
import uuid
from functools import wraps

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

import automations
import chatbot
import it_knowledge
import mac_apps
import password_reset
import ready_answers
import snow_db
import snow_store
import users
import csrf
import pingmon.web as ping_monitor
import database as db
import network_lookup
import pdf_report
from kb import config as kb_config
from kb import store as kb_store
from kb import worker as kb_worker

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT_DIR = os.path.join(BASE_DIR, "reports", "snapshots")
RECORDINGS_DIR = os.path.join(BASE_DIR, "reports", "recordings")
# Same folder the knowledge base worker reads (KB_TUTORIALS_DIR overrides it).
TUTORIALS_DIR = kb_config.TUTORIALS_DIR
THUMBNAIL_DIR = os.path.join(TUTORIALS_DIR, "thumbnails")
SECRET_KEY_FILE = os.path.join(BASE_DIR, "data", ".flask_secret")

ALLOWED_EXTENSIONS = {
    "pdf": {"pdf"},
}

# The admin password gates the IT Workspace (Peripheral Test Results, Manage Advisors Knowledge,
# Automations). Set it via the
# ADMIN_PASSWORD environment variable in production (see deploy/README.md
# and deploy/peripheral-test.service) - the fallback below is only for
# local development and prints a warning so it's never mistaken for secure.
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")
if not ADMIN_PASSWORD:
    ADMIN_PASSWORD = "changeme"
    print(
        "WARNING: ADMIN_PASSWORD is not set - using the insecure default "
        "'changeme'. Set the ADMIN_PASSWORD environment variable before "
        "deploying this anywhere advisors or the internet can reach."
    )


def _load_or_create_secret_key():
    os.makedirs(os.path.dirname(SECRET_KEY_FILE), exist_ok=True)
    if os.path.exists(SECRET_KEY_FILE):
        with open(SECRET_KEY_FILE, "r") as f:
            key = f.read().strip()
        if key:
            return key
    key = secrets.token_hex(32)
    with open(SECRET_KEY_FILE, "w") as f:
        f.write(key)
    return key


app = Flask(__name__)
app.secret_key = _load_or_create_secret_key()
csrf.init_app(app)  # forms and fetch() POSTs must carry the session token
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100MB, for PDF uploads

# The app runs behind Nginx (see deploy/nginx.conf), which sets
# X-Forwarded-For and X-Forwarded-Proto. Without ProxyFix, request.remote_addr
# would always be Nginx's own address (127.0.0.1) instead of the advisor's
# real IP, and request.host_url would report "http://" even though the
# public site is HTTPS.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

db.init_db()
snow_store.init_db()
os.makedirs(SNAPSHOT_DIR, exist_ok=True)
os.makedirs(RECORDINGS_DIR, exist_ok=True)
os.makedirs(TUTORIALS_DIR, exist_ok=True)
os.makedirs(THUMBNAIL_DIR, exist_ok=True)

app.register_blueprint(chatbot.bp)
app.register_blueprint(automations.bp)
app.register_blueprint(it_knowledge.bp)
app.register_blueprint(ping_monitor.bp)
app.register_blueprint(mac_apps.bp)
app.register_blueprint(users.bp)
app.register_blueprint(password_reset.bp)
app.register_blueprint(ready_answers.bp)
app.register_blueprint(snow_db.bp)

# Advisor test pages need no login, so their uploads are capped.
SAVE_TEST_MAX_BYTES = 30 * 1024 * 1024   # whole JSON body (base64 inflates ~4/3)
SNAPSHOT_MAX_BYTES = 5 * 1024 * 1024     # one webcam JPEG
RECORDING_MAX_BYTES = 20 * 1024 * 1024   # one voice recording (~10+ minutes)
MIN_FREE_DISK_BYTES = 2 * 1024 ** 3      # stop accepting media below this
START_LIMIT = (500, 3600)                # new test sessions per IP per hour (a class of 200 can share one IP)
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")


@app.after_request
def _security_headers(resp):
    # No other site may frame these pages (clickjacking); the ping monitor's
    # same-site iframe still works.
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


def safe_next(url, default):
    """A same-site path to go to after login, or `default`. Browsers drop
    tabs and newlines inside URLs, so "/\t/evil.com" would become
    "//evil.com": any control character or space means no."""
    if (not url or not url.startswith("/") or url.startswith("//") or "\\" in url
            or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
        return default
    return url


@app.before_request
def _check_it_login():
    # A login ends at once when its account is removed, disabled or reset.
    if request.endpoint != "static":
        users.check_session()

TEST_ORDER = db.TEST_ORDER  # ["mouse", "keyboard", "headset", "webcam", "network"]


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def _require_session_id(session_id):
    """IT-only pages (behind admin_required) address sessions by row id."""
    session = db.get_session(session_id)
    if not session:
        abort(404, description="Test session not found.")
    return session


def _require_session(token):
    session = db.get_session_by_token(token) if TOKEN_RE.fullmatch(token or "") else None
    if not session:
        abort(404, description="Test session not found.")
    return session


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/tests")
def tests_start():
    return render_template("tests.html")


@app.route("/start", methods=["POST"])
def start():
    full_name = request.form.get("full_name", "").strip()
    cim_number = request.form.get("cim_number", "").strip()
    network_type = request.form.get("network_type", "").strip()
    if not full_name or not cim_number:
        return render_template(
            "tests.html", error="Full name and CIM number are both required."
        )
    if network_type not in ("Wi-Fi", "Ethernet"):
        return render_template(
            "tests.html", error="Please select whether this Mac is on Wi-Fi or Ethernet."
        )
    client_ip = request.remote_addr
    if chatbot.rate_limited(f"start:{client_ip}", *START_LIMIT):
        return render_template(
            "tests.html", error="Too many tests were started from this connection. Try again in an hour."
        ), 429
    session_id = db.create_session(full_name, cim_number, network_type, client_ip)
    return redirect(url_for("test_mouse", token=db.get_session(session_id)["token"]))


@app.route("/test/mouse/<token>")
def test_mouse(token):
    session = _require_session(token)
    return render_template("test_mouse.html", test_session=session)


@app.route("/test/keyboard/<token>")
def test_keyboard(token):
    session = _require_session(token)
    return render_template("test_keyboard.html", test_session=session)


@app.route("/test/headset/<token>")
def test_headset(token):
    session = _require_session(token)
    return render_template("test_headset.html", test_session=session)


@app.route("/test/webcam/<token>")
def test_webcam(token):
    session = _require_session(token)
    return render_template("test_webcam.html", test_session=session)


@app.route("/test/network/<token>")
def test_network(token):
    session = _require_session(token)
    return render_template(
        "test_network.html",
        test_session=session,
        thresholds=pdf_report.NETWORK_THRESHOLDS,
        connection_paths=pdf_report.CONNECTION_PATHS,
    )


def _decode_media(data_url, mime_prefix, max_bytes, what):
    """Bytes from a data: URL, or abort(400). Checks the declared type and
    the size before decoding."""
    header, sep, encoded = (data_url or "").partition(",")
    if not sep or not header.startswith(f"data:{mime_prefix}") or ";base64" not in header:
        abort(400, description=f"The {what} isn't in a supported format.")
    if len(encoded) * 3 // 4 > max_bytes:
        abort(413, description=f"The {what} is too large.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception:
        abort(400, description=f"The {what} couldn't be read.")
    return header, raw


def _replace_file(old_path, folder):
    """Remove a session's earlier snapshot/recording when the test is redone,
    so retries don't pile up files. Only inside `folder`."""
    if old_path and os.path.dirname(os.path.realpath(old_path)) == os.path.realpath(folder):
        try:
            os.remove(old_path)
        except OSError:
            pass


def _save_snapshot(session_id, data_url):
    """Decode a data:image/jpeg;base64,... string and save it to disk.
    Returns the file path; aborts with 400/413 if it isn't a JPEG or is too big."""
    _, raw = _decode_media(data_url, "image/jpeg", SNAPSHOT_MAX_BYTES, "webcam snapshot")
    if not raw.startswith(b"\xff\xd8\xff"):
        abort(400, description="The webcam snapshot isn't a JPEG image.")
    filename = f"snapshot_{session_id}_{uuid.uuid4().hex[:8]}.jpg"
    path = os.path.join(SNAPSHOT_DIR, filename)
    with open(path, "wb") as f:
        f.write(raw)
    return path


def _save_recording(session_id, full_name, cim_number, data_url):
    """Decode a data:audio/...;base64,... string and save it to disk,
    tagged with the advisor's name and CIM so it's unambiguous in the
    recordings folder. Returns the file path; aborts with 400/413 if it
    isn't WebM, MP4 or Ogg audio, or is too big."""
    header, raw = _decode_media(data_url, "audio/", RECORDING_MAX_BYTES, "voice recording")
    # MediaRecorder produces audio/webm in Chrome, audio/mp4 in Safari,
    # audio/ogg in Firefox; check the file really starts like one.
    if raw.startswith(b"\x1a\x45\xdf\xa3"):
        ext = "webm"
    elif raw[4:8] == b"ftyp":
        ext = "m4a"
    elif raw.startswith(b"OggS"):
        ext = "ogg"
    else:
        abort(400, description="The voice recording isn't a supported audio file.")
    safe_name = secure_filename(f"{full_name}_{cim_number}") or "recording"
    filename = f"recording_{session_id}_{safe_name}_{uuid.uuid4().hex[:6]}.{ext}"
    path = os.path.join(RECORDINGS_DIR, filename)
    with open(path, "wb") as f:
        f.write(raw)
    return path


@app.route("/api/save-test/<test_type>/<token>", methods=["POST"])
def save_test(test_type, token):
    if test_type not in TEST_ORDER:
        abort(400, description="Unknown test type.")
    session = _require_session(token)
    session_id = session["id"]
    if session["status"] == "completed":
        # The report is final: its results can't be changed afterwards.
        abort(409, description="This test session is already finished.")
    request.max_content_length = SAVE_TEST_MAX_BYTES
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        abort(400, description="Expected a JSON object.")
    if test_type in ("webcam", "headset") and (data.get("snapshot") or data.get("recording")):
        if shutil.disk_usage(SNAPSHOT_DIR).free < MIN_FREE_DISK_BYTES:
            abort(503, description="The server is low on disk space. Please tell IT.")
    previous = json.loads(session[f"{test_type}_result"] or "{}") if test_type in ("webcam", "headset") else {}

    if test_type == "keyboard":
        percent_tested = data.get("percent_tested", 0)
        incomplete_reason = (data.get("incomplete_reason") or "").strip()
        if percent_tested < 100 and not incomplete_reason:
            abort(
                400,
                description="An explanation is required when not all keys were tested.",
            )

    if test_type == "webcam":
        has_snapshot = bool(data.get("snapshot"))
        has_reason = bool((data.get("capture_skipped_reason") or "").strip())
        if not has_snapshot and not has_reason:
            abort(
                400,
                description="A webcam snapshot or a written explanation is required.",
            )
        if has_snapshot:
            data["snapshot_path"] = _save_snapshot(session_id, data.pop("snapshot"))
        _replace_file(previous.get("snapshot_path"), SNAPSHOT_DIR)

    if test_type == "headset":
        recording_data_url = data.get("recording")
        if not recording_data_url:
            abort(400, description="A voice recording is required.")
        data["recording_path"] = _save_recording(
            session_id, session["full_name"], session["cim_number"], data.pop("recording")
        )
        _replace_file(previous.get("recording_path"), RECORDINGS_DIR)

    if test_type == "network":
        measured = isinstance(data.get("download_mbps"), (int, float))
        has_reason = bool((data.get("test_skipped_reason") or "").strip())
        if not measured and not has_reason:
            abort(
                400,
                description="Run the speed test or explain why it couldn't be run.",
            )
        if data.get("connection_path") not in pdf_report.CONNECTION_PATHS:
            abort(400, description="Please answer how this Mac is connected.")
        # Always looked up server-side, never trusted from the browser.
        data["isp_lookup"] = network_lookup.lookup(request.remote_addr)

    db.save_test_result(session_id, test_type, data)

    idx = TEST_ORDER.index(test_type)
    finalized = False
    if idx + 1 < len(TEST_ORDER):
        next_test = TEST_ORDER[idx + 1]
        next_url = url_for(f"test_{next_test}", token=token)
    else:
        # Network was the last test - finalize automatically.
        import json as _json

        refreshed = db.get_session(session_id)
        mouse = _json.loads(refreshed["mouse_result"] or "{}")
        keyboard = _json.loads(refreshed["keyboard_result"] or "{}")
        headset = _json.loads(refreshed["headset_result"] or "{}")
        webcam = _json.loads(refreshed["webcam_result"] or "{}")
        network = _json.loads(refreshed["network_result"] or "{}")
        pdf_path, overall = pdf_report.generate(
            session_id,
            refreshed["full_name"],
            refreshed["cim_number"],
            mouse,
            keyboard,
            headset,
            webcam,
            network=network,
            started_at=refreshed["created_at"],
            network_type=refreshed["network_type"],
            client_ip=refreshed["client_ip"],
        )
        db.finalize_session(session_id, overall, pdf_path)
        next_url = url_for("result", token=token)
        finalized = True

    return jsonify({"ok": True, "next_url": next_url, "finalized": finalized})


@app.route("/result/<token>")
def result(token):
    session = _require_session(token)
    if session["status"] != "completed":
        return redirect(url_for("test_mouse", token=token))
    return render_template("result.html", test_session=session)


@app.route("/report/<int:session_id>/download")
@admin_required
def download_report(session_id):
    session = _require_session_id(session_id)
    if not session["pdf_path"] or not os.path.exists(session["pdf_path"]):
        abort(404, description="Report not found.")
    download_name = f"onboarding_test_{session['cim_number']}_{session_id}.pdf"
    return send_file(session["pdf_path"], as_attachment=True, download_name=download_name)


@app.route("/recordings/<int:session_id>/download")
@admin_required
def download_recording(session_id):
    session = _require_session_id(session_id)
    import json as _json

    headset = _json.loads(session["headset_result"] or "{}")
    recording_path = headset.get("recording_path")
    if not recording_path or not os.path.exists(recording_path):
        abort(404, description="Recording not found.")
    ext = recording_path.rsplit(".", 1)[-1]
    download_name = f"recording_{session['cim_number']}_{session_id}.{ext}"
    return send_file(recording_path, as_attachment=True, download_name=download_name)


@app.route("/history")
@admin_required
def history():
    import json as _json

    query = request.args.get("q", "").strip()
    sessions = db.list_sessions(search=query or None)
    has_recording = {}
    for s in sessions:
        headset = _json.loads(s["headset_result"] or "{}")
        has_recording[s["id"]] = bool(headset.get("recording_path"))
    return render_template(
        "history.html", sessions=sessions, query=query, has_recording=has_recording
    )


@app.route("/history/<int:session_id>/delete", methods=["POST"])
@admin_required
def delete_session(session_id):
    import json as _json

    session = _require_session_id(session_id)

    # Remove every file this session generated - PDF report, webcam
    # snapshot, and voice recording - before deleting the DB row, so
    # nothing orphaned is left behind on disk.
    if session["pdf_path"] and os.path.exists(session["pdf_path"]):
        os.remove(session["pdf_path"])

    webcam = _json.loads(session["webcam_result"] or "{}")
    snapshot_path = webcam.get("snapshot_path")
    if snapshot_path and os.path.exists(snapshot_path):
        os.remove(snapshot_path)

    headset = _json.loads(session["headset_result"] or "{}")
    recording_path = headset.get("recording_path")
    if recording_path and os.path.exists(recording_path):
        os.remove(recording_path)

    db.delete_session(session_id)

    query = request.form.get("q", "")
    return redirect(url_for("history", q=query) if query else url_for("history"))


@app.route("/tutorials")
def tutorials():
    resources = db.list_resources()
    pdfs = [r for r in resources if r["resource_type"] == "pdf" and not chatbot.is_markdown_file(r)]
    return render_template(
        "tutorials.html",
        pdfs=pdfs,
        assistant_ready=chatbot.ready(),
        ready_questions=[r["question"] for r in ready_answers.shown()],
    )


@app.route("/tutorials/<int:resource_id>/download")
def download_tutorial(resource_id):
    resource = db.get_resource(resource_id)
    if not resource or chatbot.is_markdown_file(resource):  # advisors never download Markdown
        abort(404, description="Resource not found.")
    path = os.path.join(TUTORIALS_DIR, resource["filename"])
    if not os.path.exists(path):
        abort(404, description="File missing on disk.")
    return send_file(path, as_attachment=True, download_name=resource["original_filename"])


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    """IT Workspace login: username and password of an IT user account
    (users.py). While no account exists yet, ADMIN_PASSWORD opens it once so
    the first account can be created."""
    error = None
    setup = users.count_users() == 0
    # Only same-site paths, so the login can't bounce people elsewhere.
    next_url = safe_next(request.values.get("next"), url_for("it_workspace"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if setup:
            if secrets.compare_digest(password.encode(), ADMIN_PASSWORD.encode()):
                users.start_bootstrap()
                users.log("setup", "-", "Logged in with the setup password to create the first account")
                return redirect(url_for("users.index"))
            error = "Incorrect password."
        else:
            user, error = users.authenticate(request.form.get("username", ""), password)
            if user and user["must_change_password"]:
                users.start_pending(user)
                return redirect(url_for("users.change_password"))
            if user:
                users.start_session(user)
                return redirect(next_url)
    return render_template("admin_login.html", error=error, setup=setup,
                           username=request.form.get("username", "")), (401 if error else 200)


@app.route("/it")
@admin_required
def it_workspace():
    """IT department workspace: IT Assistant, Manage IT Knowledge, Peripheral Test Results,
    Manage Advisors Knowledge, Automations.
    Same password and session as the former Admin pages."""
    return render_template("it_workspace.html")


@app.route("/admin/logout")
def admin_logout():
    users.log_out()
    return redirect(url_for("index"))


@app.route("/admin/resources")
@admin_required
def admin_resources():
    return _render_admin_resources()


def _render_admin_resources(error=None):
    uploaded = request.args.get("uploaded", type=int) if not error else None
    return render_template(
        "admin_resources.html",
        resources=db.list_resources(),
        error=error,
        uploaded=uploaded,
        kb_docs=_kb_docs(),
    )


def _kb_docs():
    """Knowledge base status per guide; the admin page must still load if
    kb.db can't be opened."""
    try:
        return kb_store.all_documents()
    except Exception as exc:
        app.logger.warning("Knowledge base status unavailable: %s", exc)
        return {}


def _sha256_upload(file):
    h = hashlib.sha256()
    for block in iter(lambda: file.stream.read(1 << 20), b""):
        h.update(block)
    file.stream.seek(0)
    return h.hexdigest()


def _is_pdf_name(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext in ALLOWED_EXTENSIONS["pdf"]


@app.route("/admin/resources/upload", methods=["POST"])
@admin_required
def upload_resource():
    resource_type = "pdf"
    files = [f for f in request.files.getlist("file") if f and f.filename]
    if not files:
        return _render_admin_resources(error="Choose at least one PDF file to upload.")

    # Check every file before saving any, so a bad file never leaves a
    # half-uploaded batch behind.
    allowed = ALLOWED_EXTENSIONS[resource_type]
    rejected = [
        f.filename for f in files
        if (f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else "") not in allowed
    ]
    if rejected:
        names = ", ".join(rejected)
        return _render_admin_resources(
            error=f"Only PDF files can be uploaded. Nothing was uploaded; remove: {names}"
        )

    # A typed title only makes sense for a single file; with several, each
    # one is named after its file.
    typed_title = request.form.get("title", "").strip() if len(files) == 1 else ""
    saved = 0
    seen = {}
    for file in files:
        # Same bytes as a guide we already have (or earlier in this batch):
        # skip it instead of creating a duplicate download + duplicate chunks.
        sha = _sha256_upload(file)
        existing = db.find_resource_by_sha256(sha)
        if existing or sha in seen:
            same_as = existing["title"] if existing else seen[sha]
            flash(f"Skipped {file.filename}: it is already uploaded as “{same_as}”.")
            continue
        title = typed_title or _title_from_filename(file.filename)
        seen[sha] = title
        safe_name = secure_filename(file.filename) or "guide.pdf"
        stored_name = f"{uuid.uuid4().hex[:12]}_{safe_name}"
        saved_path = os.path.join(TUTORIALS_DIR, stored_name)
        file.save(saved_path)
        thumbnail = _generate_thumbnail(saved_path, resource_type, stored_name)
        rid = db.add_resource(title, resource_type, stored_name, file.filename, thumbnail, sha)
        kb_store.enqueue(rid, sha)
        saved += 1

    if saved:
        kb_worker.spawn()
    return redirect(url_for("admin_resources", uploaded=saved))


@app.errorhandler(413)
def upload_too_large(error):
    message = "That upload is over the 100 MB limit. Upload the PDFs in smaller batches."
    if request.path == url_for("upload_resource") and session.get("is_admin"):
        return _render_admin_resources(error=message), 413
    if request.path == url_for("snow_db.upload") and session.get("is_admin"):
        return snow_db.index(error=snow_db.TOO_LARGE, status=413)
    return message, 413


def _title_from_filename(filename):
    """'Office_WiFi_Setup.pdf' -> 'Office WiFi Setup'. Used when the admin
    leaves the Title field blank."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = os.path.splitext(name)[0].replace("_", " ")
    return " ".join(name.split()) or "Untitled guide"


@app.route("/admin/resources/<int:resource_id>/delete", methods=["POST"])
@admin_required
def delete_resource(resource_id):
    resource = db.get_resource(resource_id)
    if resource:
        path = os.path.join(TUTORIALS_DIR, resource["filename"])
        if os.path.exists(path):
            os.remove(path)
        if resource["thumbnail"]:
            thumb_path = os.path.join(THUMBNAIL_DIR, resource["thumbnail"])
            if os.path.exists(thumb_path):
                os.remove(thumb_path)
        db.delete_resource(resource_id)
        # PDF, Markdown, chunks and vectors go together.
        kb_store.delete_document(resource_id)
    return redirect(url_for("admin_resources"))


def _require_resource(resource_id):
    resource = db.get_resource(resource_id)
    if not resource or resource["resource_type"] != "pdf":
        abort(404, description="Guide not found.")
    return resource


@app.route("/admin/resources/<int:resource_id>/replace", methods=["POST"])
@admin_required
def replace_resource(resource_id):
    """Upload a new version of a guide: same id (download link), new PDF,
    old Markdown edits discarded, chunks rebuilt."""
    resource = _require_resource(resource_id)
    file = request.files.get("file")
    if not file or not file.filename:
        return _render_admin_resources(error="Choose the new PDF for the guide you want to replace.")
    if not _is_pdf_name(file.filename):
        return _render_admin_resources(error=f"Only PDF files can be uploaded ({file.filename}).")
    sha = _sha256_upload(file)
    if sha == resource["sha256"]:
        flash(f"“{resource['title']}” already has exactly this PDF; nothing to replace.")
        return redirect(url_for("admin_resources"))
    other = db.find_resource_by_sha256(sha)
    if other:
        return _render_admin_resources(
            error=f"That PDF is already uploaded as “{other['title']}”."
        )

    safe_name = secure_filename(file.filename) or "guide.pdf"
    stored_name = f"{uuid.uuid4().hex[:12]}_{safe_name}"
    saved_path = os.path.join(TUTORIALS_DIR, stored_name)
    file.save(saved_path)
    thumbnail = _generate_thumbnail(saved_path, "pdf", stored_name)
    title = request.form.get("title", "").strip() or None
    db.replace_resource_file(resource_id, stored_name, file.filename, sha, thumbnail, title)

    old_pdf = os.path.join(TUTORIALS_DIR, resource["filename"])
    old_thumb = os.path.join(THUMBNAIL_DIR, resource["thumbnail"]) if resource["thumbnail"] else None
    for path in (old_pdf, old_thumb):
        if path and os.path.exists(path):
            os.remove(path)

    kb_worker.enqueue_and_spawn(resource_id, sha, keep_edits=False)
    flash(f"Replaced the PDF of “{title or resource['title']}”. It is being re-indexed.")
    return redirect(url_for("admin_resources"))


@app.route("/admin/resources/<int:resource_id>/reindex", methods=["POST"])
@admin_required
def reindex_resource(resource_id):
    """Index / Retry button, and "re-convert from PDF" in the Markdown
    editor (from_pdf=1 discards edited Markdown)."""
    resource = _require_resource(resource_id)
    from_pdf = request.form.get("from_pdf") == "1"
    kb_worker.enqueue_and_spawn(resource_id, resource["sha256"], keep_edits=not from_pdf)
    flash(f"“{resource['title']}” is queued for indexing.")
    target = request.form.get("next")
    if target == "markdown":
        return redirect(url_for("edit_markdown", resource_id=resource_id))
    return redirect(url_for("admin_resources"))


@app.route("/admin/resources/<int:resource_id>/markdown", methods=["GET", "POST"])
@admin_required
def edit_markdown(resource_id):
    """View / edit the Markdown the assistant uses for a guide. Saving
    re-chunks and re-embeds it; the edit is kept until the PDF is replaced
    or re-converted."""
    resource = _require_resource(resource_id)
    error = None
    if request.method == "POST":
        text = request.form.get("markdown", "").replace("\r\n", "\n")
        if not text.strip():
            error = "The Markdown is empty. To start over from the PDF, use Re-convert from PDF."
        elif len(text.encode("utf-8")) > kb_config.MAX_MARKDOWN_BYTES:
            error = "The Markdown is over 1 MB."
        else:
            kb_store.save_edited_markdown(resource_id, text.rstrip() + "\n", resource["sha256"])
            kb_worker.spawn()
            flash("Saved. The guide is being re-indexed with your Markdown.")
            return redirect(url_for("edit_markdown", resource_id=resource_id))
    markdown = request.form.get("markdown") if error else kb_store.read_markdown(resource_id)
    return render_template(
        "admin_markdown.html",
        resource=resource,
        doc=kb_store.get(resource_id),
        markdown=markdown,
        chunks=kb_store.chunks_for(resource_id),
        error=error,
    )


@app.route("/admin/resources/kb-status")
@admin_required
def kb_status():
    """Polled by the Manage Advisors Knowledge page while guides are being indexed."""
    return jsonify(
        {
            str(rid): {"status": d["status"], "chunks": d["chunks"], "error": d["error"]}
            for rid, d in _kb_docs().items()
        }
    )


@app.route("/tutorials/<int:resource_id>/thumbnail")
def resource_thumbnail(resource_id):
    resource = db.get_resource(resource_id)
    if not resource or not resource["thumbnail"]:
        abort(404, description="No thumbnail available.")
    path = os.path.join(THUMBNAIL_DIR, resource["thumbnail"])
    if not os.path.exists(path):
        abort(404, description="Thumbnail missing on disk.")
    return send_file(path)


def _generate_thumbnail(saved_path, resource_type, stored_name):
    """Best-effort thumbnail generation. Returns the thumbnail filename, or
    None if generation fails - a missing thumbnail is not a fatal error,
    the tutorials page just shows a generic icon instead."""
    thumb_name = f"{os.path.splitext(stored_name)[0]}.jpg"
    thumb_path = os.path.join(THUMBNAIL_DIR, thumb_name)
    try:
        if resource_type == "pdf":
            subprocess.run(
                [
                    "pdftoppm",
                    "-jpeg",
                    "-f", "1", "-l", "1",
                    # -singlefile writes exactly "<prefix>.jpg". Without it
                    # pdftoppm zero-pads the page suffix to the document's
                    # page count ("-01.jpg" for 10+ pages), which broke
                    # thumbnails for longer PDFs.
                    "-singlefile",
                    "-scale-to-x", "320",
                    "-scale-to-y", "-1",
                    saved_path,
                    thumb_path[:-4],  # pdftoppm appends ".jpg" itself
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        else:
            return None
        return thumb_name if os.path.exists(thumb_path) else None
    except Exception as e:
        print(f"WARNING: thumbnail generation failed for {stored_name}: {e}")
        return None


def _backfill_thumbnails():
    """Regenerate thumbnails for resources that don't have one (e.g. uploaded
    before a generation bug was fixed, or before pdftoppm was
    installed). Runs once at startup; failures are left as fallback icons."""
    for resource in db.list_resources():
        if resource["thumbnail"]:
            continue
        saved_path = os.path.join(TUTORIALS_DIR, resource["filename"])
        if not os.path.exists(saved_path):
            continue
        thumbnail = _generate_thumbnail(
            saved_path, resource["resource_type"], resource["filename"]
        )
        if thumbnail:
            db.set_resource_thumbnail(resource["id"], thumbnail)


def _backfill_sha256():
    """Fingerprint guides uploaded before duplicate detection existed."""
    for resource in db.list_resources():
        if resource["sha256"]:
            continue
        path = os.path.join(TUTORIALS_DIR, resource["filename"])
        if os.path.exists(path):
            db.set_resource_sha256(resource["id"], kb_worker.sha256_file(path))


_backfill_thumbnails()
_backfill_sha256()
# Resume knowledge base jobs interrupted by a restart (new guides are
# queued on upload; existing ones are indexed with `python -m kb reindex-all`).
kb_worker.startup()


if __name__ == "__main__":
    # Local development only (`python app.py` on your own computer); the
    # server runs Gunicorn. Browsers allow camera and microphone on
    # http://localhost, so no certificate is needed. Never expose the
    # debugger beyond this machine: it can run any code.
    app.run(host="127.0.0.1", port=5000, debug=True)
