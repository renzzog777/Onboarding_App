"""
Maestro > Alternative Tracker: a second output of Maestro, an alternative
tracker for the onboarding process.

Its rules are not written yet: the admin uploads one or more example
trackers (with a note on what they show), which are kept under
data/automations/maestro_tracker/examples/<example id>/ so the generator can
be built from them. Examples hold personal data, so each can be deleted.
"""
import json
import os
import re
import secrets
import shutil
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES_DIR = os.environ.get(
    "MAESTRO_TRACKER_EXAMPLES_DIR",
    os.path.join(BASE_DIR, "data", "automations", "maestro_tracker", "examples"),
)
EXAMPLE_EXTENSIONS = {"xlsx", "xlsm", "xls", "csv", "pdf", "docx"}
EXAMPLE_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
NOTES_MAX = 4000

# Turned on once the tracker generator is built from the examples.
RULES_READY = False


class ExampleError(Exception):
    pass


def _ext(filename):
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def example_dir(example_id):
    if not EXAMPLE_ID_RE.match(example_id or ""):
        return None
    path = os.path.join(EXAMPLES_DIR, example_id)
    return path if os.path.isfile(os.path.join(path, "example.json")) else None


def load_example(example_id):
    path = example_dir(example_id)
    if not path:
        return None
    with open(os.path.join(path, "example.json")) as f:
        return json.load(f)


def list_examples():
    if not os.path.isdir(EXAMPLES_DIR):
        return []
    found = (load_example(n) for n in sorted(os.listdir(EXAMPLES_DIR), reverse=True))
    return [e for e in found if e]


def save_example(upload, notes=""):
    """Store an uploaded example (a werkzeug FileStorage) and its notes."""
    if not upload or not upload.filename:
        raise ExampleError("Choose the example file to upload.")
    ext = _ext(upload.filename)
    if ext not in EXAMPLE_EXTENSIONS:
        raise ExampleError("Use an Excel (.xlsx, .xlsm, .xls), .csv, .pdf or .docx file. Nothing was uploaded.")
    notes = (notes or "").strip()
    if len(notes) > NOTES_MAX:
        raise ExampleError(f"Keep the notes under {NOTES_MAX} characters. Nothing was uploaded.")

    example_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    path = os.path.join(EXAMPLES_DIR, example_id)
    os.makedirs(path)
    stored = f"example.{ext}"
    upload.save(os.path.join(path, stored))
    example = {
        "id": example_id,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "filename": os.path.basename(upload.filename),
        "stored": stored,
        "size": os.path.getsize(os.path.join(path, stored)),
        "notes": notes,
    }
    with open(os.path.join(path, "example.json"), "w") as f:
        json.dump(example, f, indent=2)
    return example


def delete_example(example_id):
    path = example_dir(example_id)
    if not path:
        return False
    shutil.rmtree(path)
    return True
