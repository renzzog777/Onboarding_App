"""
Maestro > Alternative Tracker: a second output of Maestro, an alternative
tracker for the onboarding process, built from the Wave Tracker and the
Shipping Sheet (and possibly the Credentials Roster).

Its rules are not written yet: the admin uploads sample sets (the source
files, plus the finished Alternative Tracker made from them) so the
generator can be built and checked against them. Each set is kept under
data/automations/maestro_tracker/examples/<set id>/. They hold personal data,
so each set can be deleted.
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
# (key, label, hint) of each file of a sample set, in form order.
ROLES = (
    ("wave", "Wave Tracker", ""),
    ("shipping", "Shipping Sheet", ""),
    ("credentials", "Credentials Roster", "if the tracker needs it"),
    ("tracker", "Alternative Tracker", "the finished file made from the files above"),
)
ROLE_LABELS = {key: label for key, label, _ in ROLES}
EXAMPLE_EXTENSIONS = {"xlsx", "xlsm", "xls", "csv", "pdf", "docx"}
EXAMPLE_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
NOTES_MAX = 4000

# Turned on once the tracker generator is built from the samples.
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
        example = json.load(f)
    if "files" not in example:  # first version: a single file, the finished tracker
        example["files"] = {"tracker": {"filename": example.pop("filename"),
                                        "stored": example.pop("stored")}}
    return example


def list_examples():
    if not os.path.isdir(EXAMPLES_DIR):
        return []
    found = (load_example(n) for n in sorted(os.listdir(EXAMPLES_DIR), reverse=True))
    return [e for e in found if e]


def save_example(uploads, notes=""):
    """Store a sample set. uploads: {role key: werkzeug FileStorage or None}."""
    picked = {k: f for k, f in uploads.items() if k in ROLE_LABELS and f and f.filename}
    if not picked:
        raise ExampleError("Choose at least one file to upload.")
    for key, f in picked.items():
        if _ext(f.filename) not in EXAMPLE_EXTENSIONS:
            raise ExampleError(f"{ROLE_LABELS[key]}: use an Excel (.xlsx, .xlsm, .xls), .csv, "
                               ".pdf or .docx file. Nothing was uploaded.")
    notes = (notes or "").strip()
    if len(notes) > NOTES_MAX:
        raise ExampleError(f"Keep the notes under {NOTES_MAX} characters. Nothing was uploaded.")

    example_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    path = os.path.join(EXAMPLES_DIR, example_id)
    os.makedirs(path)
    files = {}
    for key, _, _ in ROLES:
        if key in picked:
            stored = f"{key}.{_ext(picked[key].filename)}"
            picked[key].save(os.path.join(path, stored))
            files[key] = {"filename": os.path.basename(picked[key].filename), "stored": stored}
    example = {
        "id": example_id,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "files": files,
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
