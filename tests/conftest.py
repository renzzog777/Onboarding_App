"""Point the app at a throwaway database and folders before it's imported,
so running the tests never touches data/tests.db, reports/ or uploads/."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="onboarding-tests-")
# Knowledge base paths are read from the environment at import time.
os.environ["KB_DATA_DIR"] = os.path.join(_TMP, "data")
os.environ["KB_TUTORIALS_DIR"] = os.path.join(_TMP, "uploads", "tutorials")
os.environ["KB_IT_DOCS_DIR"] = os.path.join(_TMP, "uploads", "it_docs")
os.environ["MAESTRO_RUNS_DIR"] = os.path.join(_TMP, "data", "automations", "maestro")
os.environ["ALT_TRACKER_RUNS_DIR"] = os.path.join(_TMP, "data", "automations", "alternative_tracker", "runs")
os.environ["PING_DATA_DIR"] = os.path.join(_TMP, "data", "ping")
os.environ["MAC_APP_ICONS_DIR"] = os.path.join(_TMP, "data", "mac_app_icons")
os.environ["SNOW_DB_PATH"] = os.path.join(_TMP, "data", "snow.db")
os.environ["SNOW_UPLOADS_DIR"] = os.path.join(_TMP, "data", "snow_uploads")
os.environ["PING_STATUS_FILE"] = os.path.join(_TMP, "ping_status.json")

import database  # noqa: E402

database.DB_PATH = os.path.join(_TMP, "tests.db")

import pdf_report  # noqa: E402

pdf_report.REPORTS_DIR = os.path.join(_TMP, "reports")

from kb import worker as kb_worker  # noqa: E402

# Never start the real background process from tests; tests that need
# indexing call kb_worker.run_pending() in-process.
kb_worker.spawn = lambda: None

import app  # noqa: E402

app.SNAPSHOT_DIR = os.path.join(_TMP, "reports", "snapshots")
app.RECORDINGS_DIR = os.path.join(_TMP, "reports", "recordings")
app.TUTORIALS_DIR = os.path.join(_TMP, "uploads", "tutorials")
app.THUMBNAIL_DIR = os.path.join(app.TUTORIALS_DIR, "thumbnails")
for d in (app.SNAPSHOT_DIR, app.RECORDINGS_DIR, app.THUMBNAIL_DIR):
    os.makedirs(d, exist_ok=True)

import chatbot  # noqa: E402

chatbot.DATA_DIR = os.path.join(_TMP, "data")
chatbot.RATE_DB = os.path.join(chatbot.DATA_DIR, "chatbot_ratelimit.db")
os.makedirs(chatbot.DATA_DIR, exist_ok=True)

# Most tests post forms without a CSRF token; tests/test_csrf.py turns the
# check back on.
app.app.config["CSRF_DISABLED"] = True
