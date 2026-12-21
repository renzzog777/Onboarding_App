"""
Maestro > Alternative Tracker: an alternative tracker for the onboarding
process, built from the Wave Tracker, the Shipping Sheet and the
Credentials Roster.

Rules (worked out from the admin's 11-11-2026 CAN wave sample and the
layout of their example tracker, 2026-12-21):
- One row per person on the Shipping Sheet who has a CIM and a Kit #.
  Shipping Sheet rows without a Kit # are not on the tracker.
- The kit's serial number comes from the Wave Tracker, matched on the kit
  number ("Bar Code Split"; the Wave Tracker may hold several
  Shipped / Bar Code Split / Bar Code S/N blocks side by side).
- Name and personal email come from the Shipping Sheet (Full Name, Email);
  if empty, from the Credentials Roster.
- ADusername, AD Password, O365 email and O365 Password come from the
  Credentials Roster, matched on CIM (headers NT / NT password are accepted
  for ADusername / AD Password).
- Columns: (unnamed) "Kit | S/N", S/N, Kit, CIM, Name, Personal Email,
  ADusername, AD Password, O365 email, O365 Password, TDO. TDO starts as
  "Pending" with a Pending/Done drop-down. Rows sorted by Name A-Z.
  Arial 10; grey header row, bold except the unnamed first column.
- Values, not formulas (the example's S/N and Kit were Google Sheets
  formulas that break in Excel).

Samples (source files and finished trackers) uploaded to build the rules
are kept under data/automations/maestro_tracker/examples/<set id>/, and
generated trackers under .../maestro_tracker/runs/<run id>/. Both hold
personal data and passwords, so each can be deleted.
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

RULES_READY = True
RUNS_DIR = os.environ.get(
    "MAESTRO_TRACKER_RUNS_DIR",
    os.path.join(BASE_DIR, "data", "automations", "maestro_tracker", "runs"),
)
# Inputs of a tracker run: (key, label).
INPUTS = (
    ("wave", "Wave Tracker"),
    ("shipping", "Shipping Sheet"),
    ("credentials", "Credentials Roster"),
)
HEADERS = [None, "S/N", "Kit", "CIM", "Name", "Personal Email ", "ADusername",
           "AD Password", "O365 email", "O365 Password", "TDO"]
WIDTHS = [18, 14, 8, 12, 22, 30, 22, 16, 32, 17, 10]
TDO_CHOICES = ("Pending", "Done")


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


# ---------- generator ----------

class TrackerError(Exception):
    """A problem with the inputs that the admin can fix (shown on the page)."""


def output_filename():
    return f"Alternative_Tracker_{datetime.now():%Y-%m-%d}.xlsx"


def _header_index(row):
    from .maestro import _norm
    return {_norm(h): n for n, h in enumerate(row) if _norm(h)}


def _find_table(path, wanted, label, optional=()):
    """Rows (dicts) under the first header row (in the first 10 rows of any
    sheet) that has, for every key in wanted, one of its header names.
    Keys in optional are filled when their column exists."""
    from .maestro import _norm, _clean
    from .workbook import WorkbookError, read_sheets
    try:
        sheets = read_sheets(path)
    except WorkbookError as e:
        raise TrackerError(f"{label}: {e}") from e
    for rows in sheets.values():
        for i, row in enumerate(rows[:10]):
            index = _header_index(row)
            pick = lambda names: next((index[_norm(n)] for n in names if _norm(n) in index), None)
            cols = {key: pick(names) for key, names in wanted.items()}
            if None in cols.values():
                continue
            cols.update({key: c for key, names in optional.items()
                         if (c := pick(names)) is not None} if optional else {})
            out = []
            for r in rows[i + 1:]:
                rec = {k: _clean(r[c]) if c < len(r) else "" for k, c in cols.items()}
                if any(rec.values()):
                    out.append(rec)
            return out
    missing = "; ".join(" or ".join(f'"{n}"' for n in names) for names in wanted.values())
    raise TrackerError(f"{label}: couldn't find a header row with the columns {missing}.")


def _kit_key(value):
    from .maestro import _clean
    text = _clean(value)
    return str(int(text)) if text.isdigit() else text.upper()


def _wave_kits(path):
    """{kit number: serial} from every Bar Code Split / Bar Code S/N block."""
    from .maestro import _norm, _clean
    from .workbook import WorkbookError, read_sheets
    try:
        sheets = read_sheets(path)
    except WorkbookError as e:
        raise TrackerError(f"Wave Tracker: {e}") from e
    for rows in sheets.values():
        for i, row in enumerate(rows[:10]):
            heads = [_norm(h) for h in row]
            blocks = [j for j, h in enumerate(heads)
                      if h == "bar code split" and j + 1 < len(heads) and heads[j + 1] == "bar code s/n"]
            if not blocks:
                continue
            kits, dupes = {}, []
            for r in rows[i + 1:]:
                for j in blocks:
                    kit = _clean(r[j]) if j < len(r) else ""
                    sn = _clean(r[j + 1]) if j + 1 < len(r) else ""
                    combined = _clean(r[j - 1]) if j >= 1 and j - 1 < len(r) else ""
                    if (not kit or not sn) and "|" in combined:
                        k2, _, s2 = combined.partition("|")
                        kit, sn = kit or k2.strip(), sn or s2.strip()
                    if not kit:
                        continue
                    key = _kit_key(kit)
                    if key in kits:
                        dupes.append(kit)
                        continue
                    kits[key] = (kit, sn)
            return kits, dupes
    raise TrackerError('Wave Tracker: couldn\'t find the "Bar Code Split" and "Bar Code S/N" columns.')


SHIPPING_COLUMNS = {"cim": ["CIM"], "kit": ["Kit #", "Kit", "Kit#", "Kit Number"]}
SHIPPING_OPTIONAL = {"name": ["Full Name", "Name"], "first": ["First name", "First"],
                     "last": ["Last name", "Last"], "email": ["Email", "Personal Email"]}
CREDENTIAL_COLUMNS = {"cim": ["CIM"], "ad_user": ["ADusername", "NT", "AD username"],
                      "o365": ["O365 email"]}
CREDENTIAL_OPTIONAL = {
    "first": ["Fname", "First", "First Name"], "last": ["Lname", "Last", "Last Name"],
    "ad_pass": ["AD Password", "NT password"], "o365_pass": ["O365 password"],
    "personal": ["Personal email"],
}


def build_tracker(wave_path, shipping_path, credentials_path, output_path):
    """Write the Alternative Tracker to output_path; return a one-line summary."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    from .maestro import _cim

    kits, wave_dupes = _wave_kits(wave_path)
    shipping = _find_table(shipping_path, SHIPPING_COLUMNS, "Shipping Sheet", SHIPPING_OPTIONAL)
    credentials = _find_table(credentials_path, CREDENTIAL_COLUMNS, "Credentials Roster", CREDENTIAL_OPTIONAL)
    creds = {}
    for c in credentials:
        cim = _cim(c["cim"])
        if cim != "":
            creds.setdefault(cim, c)

    people, seen = [], set()
    no_kit_in_wave, no_creds, dupes, kit_twice = [], [], [], []
    used_kits = {}
    for s in shipping:
        cim = _cim(s["cim"])
        if cim == "" or not s["kit"]:
            continue
        if cim in seen:
            dupes.append(cim)
            continue
        seen.add(cim)
        key = _kit_key(s["kit"])
        if key in used_kits:
            kit_twice.append(s["kit"])
        used_kits[key] = cim
        kit, sn = kits.get(key, (s["kit"], ""))
        if key not in kits:
            no_kit_in_wave.append(cim)
        c = creds.get(cim)
        if c is None:
            no_creds.append(cim)
            c = {}
        name = s.get("name") or " ".join(x for x in (s.get("first"), s.get("last")) if x) \
            or " ".join(x for x in (c.get("first"), c.get("last")) if x)
        email = s.get("email") or c.get("personal", "")
        people.append([f"{kit} | {sn}" if sn else "", sn, kit, cim, name, email,
                       c.get("ad_user", ""), c.get("ad_pass", ""), c.get("o365", ""),
                       c.get("o365_pass", ""), TDO_CHOICES[0]])
    if not people:
        raise TrackerError("Shipping Sheet: no one has both a CIM and a Kit #.")
    people.sort(key=lambda p: (p[4].lower(), str(p[3])))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Alternative Tracker"
    ws.append(HEADERS)
    for p in people:
        ws.append([v if v != "" else None for v in p])
    grey = PatternFill("solid", fgColor="FFB7B7B7")
    for row in ws.iter_rows():
        for cell in row:
            cell.font = Font(name="Arial", size=10)
    for cell in ws[1]:
        cell.fill = grey
        if cell.value:  # like the example: the unnamed "Kit | S/N" header isn't bold
            cell.font = Font(name="Arial", size=10, bold=True)
    for n, w in enumerate(WIDTHS, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(n)].width = w
    dv = DataValidation(type="list", formula1='"%s"' % ",".join(TDO_CHOICES), allow_blank=True)
    dv.add(f"K2:K{len(people) + 1}")
    ws.add_data_validation(dv)
    wb.save(output_path)

    def few(items):
        shown = ", ".join(str(c) for c in items[:5])
        return shown + (f" and {len(items) - 5} more" if len(items) > 5 else "")

    notes = []
    if no_kit_in_wave:
        notes.append(f"{len(no_kit_in_wave)} kit{'s' if len(no_kit_in_wave) > 1 else ''} not found in the Wave Tracker (CIM {few(no_kit_in_wave)}): S/N left blank")
    if no_creds:
        notes.append(f"{len(no_creds)} not in the Credentials Roster (CIM {few(no_creds)}): logins left blank")
    if kit_twice:
        notes.append(f"kit{'s' if len(kit_twice) > 1 else ''} {few(kit_twice)} assigned to more than one person")
    if dupes:
        notes.append(f"{len(dupes)} duplicate CIM{'s' if len(dupes) > 1 else ''} in the Shipping Sheet (CIM {few(dupes)}): first row kept")
    if wave_dupes:
        notes.append(f"kit{'s' if len(wave_dupes) > 1 else ''} {few(wave_dupes)} listed twice in the Wave Tracker: first kept")
    unused = len(set(kits) - set(used_kits))
    summary = f"{len(people)} people."
    if unused:
        summary += f" {unused} Wave Tracker kit{'s' if unused > 1 else ''} not assigned to anyone on the Shipping Sheet."
    if notes:
        summary += " Check: " + "; ".join(notes) + "."
    return summary


# ---------- runs ----------

def run_dir(run_id):
    if not EXAMPLE_ID_RE.match(run_id or ""):
        return None
    path = os.path.join(RUNS_DIR, run_id)
    return path if os.path.isfile(os.path.join(path, "run.json")) else None


def load_run(run_id):
    path = run_dir(run_id)
    if not path:
        return None
    with open(os.path.join(path, "run.json")) as f:
        return json.load(f)


def list_runs(limit=20):
    if not os.path.isdir(RUNS_DIR):
        return []
    found = (load_run(n) for n in sorted(os.listdir(RUNS_DIR), reverse=True))
    return [r for r in found if r][:limit]


def new_run(uploads):
    """Store the three inputs (werkzeug FileStorage) and generate; returns the run."""
    from .workbook import ALLOWED_EXTENSIONS
    picked = {k: uploads.get(k) for k, _ in INPUTS}
    for key, label in INPUTS:
        f = picked[key]
        if not f or not f.filename:
            raise TrackerError("Choose the Wave Tracker, the Shipping Sheet and the Credentials Roster. Nothing was uploaded.")
        if _ext(f.filename) not in ALLOWED_EXTENSIONS:
            raise TrackerError(f"{label}: use an Excel (.xlsx, .xlsm, .xls) or .csv file. Nothing was uploaded.")
    run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    path = os.path.join(RUNS_DIR, run_id)
    os.makedirs(path)
    run = {"id": run_id, "created_at": datetime.now().isoformat(timespec="seconds"),
           "inputs": {}, "output": None, "status": "failed", "message": ""}
    paths = {}
    for key, label in INPUTS:
        stored = f"{key}.{_ext(picked[key].filename)}"
        picked[key].save(os.path.join(path, stored))
        paths[key] = os.path.join(path, stored)
        run["inputs"][key] = {"label": label, "filename": os.path.basename(picked[key].filename), "stored": stored}
    out_name = output_filename()
    try:
        run["message"] = build_tracker(paths["wave"], paths["shipping"], paths["credentials"],
                                       os.path.join(path, out_name))
        run["status"], run["output"] = "generated", out_name
    except TrackerError as e:
        run["message"] = str(e)
    with open(os.path.join(path, "run.json"), "w") as f:
        json.dump(run, f, indent=2)
    return run


def delete_run(run_id):
    path = run_dir(run_id)
    if not path:
        return False
    shutil.rmtree(path)
    return True
