"""
Maestro: Training Roster + Credentials Roster -> Onboarding file.

Rules (checked cell by cell against the reference Onboarding file):
- Everyone on the Training Roster is included (any Status); people only on
  the Credentials Roster are left out.
- The O365 email comes from the Credentials Roster, matched on CIM.
- "Master" sheet: Trainer | CIM | First Name | Last Name | O365 email,
  grouped by trainer (A-Z), CIM ascending within each trainer.
- Then, per trainer, sheets of up to 10 people in the same order, named
  "<Trainer> 15", "<Trainer> 25", "<Trainer> 35", ... with the account
  request columns; only Last Name, First Name, Email and Employee ID (CIM)
  are filled.

Columns are found by their header text (any order, any case), so extra or
moved columns in the rosters don't matter.

Plain, deterministic code (no LLM): the same inputs always give the same
file, and nothing in the rosters leaves this server.
"""
import re
from datetime import datetime

import openpyxl
from openpyxl.styles import Font

from .workbook import WorkbookError, read_sheets

RULES_READY = True

GROUP_SIZE = 10
FIRST_SUFFIX, SUFFIX_STEP = 15, 10

MASTER_HEADERS = ["Trainer", "CIM", "First Name", "Last Name", "O365 email"]
GROUP_HEADERS = ["DSID", "Last Name", "First Name", "Preferred Name", "Email",
                 "Training Class ID (if applicable)", "Employee ID", "Support Email"]
MASTER_WIDTHS = [18, 12, 14, 14, 36]
GROUP_WIDTHS = [6, 14, 14, 14, 34, 28, 12, 14]

TRAINING_COLUMNS = {"trainer": "Trainer", "cim": "CIM",
                    "first": "First Name", "last": "Last Name"}
CREDENTIAL_COLUMNS = {"cim": "CIM", "email": "O365 email"}

FONT = Font(name="Arial", size=10)


class MaestroError(Exception):
    """A problem with the inputs that the admin can fix (shown on the page)."""


def output_filename():
    return f"Onboarding_{datetime.now():%Y-%m-%d}.xlsx"


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _clean(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _cim(value):
    """CIMs arrive as 10377013, 10377013.0 or '10377013 '; keep digits as int."""
    text = _clean(value)
    return int(text) if text.isdigit() else text


def _table(path, wanted, label):
    """Rows of the first sheet that has every wanted header, as dicts."""
    try:
        sheets = read_sheets(path)
    except WorkbookError as e:
        raise MaestroError(f"{label}: {e}") from e
    for rows in sheets.values():
        for i, row in enumerate(rows[:10]):  # header within the first rows
            index = {_norm(h): n for n, h in enumerate(row) if _norm(h)}
            if all(_norm(h) in index for h in wanted.values()):
                cols = {key: index[_norm(h)] for key, h in wanted.items()}
                out = []
                for r in rows[i + 1:]:
                    rec = {k: (r[c] if c < len(r) else None) for k, c in cols.items()}
                    if any(_clean(v) for v in rec.values()):
                        out.append(rec)
                return out
    missing = ", ".join(f'"{h}"' for h in wanted.values())
    raise MaestroError(f"{label}: couldn't find a header row with the columns {missing}.")


def _sheet_title(trainer, suffix, used):
    base = re.sub(r"[\[\]:*?/\\]", "", trainer).strip() or "No trainer"
    title = f"{base[:31 - len(str(suffix)) - 1]} {suffix}"
    n = 2
    while title.lower() in used:
        tag = f"{suffix}-{n}"
        title = f"{base[:31 - len(tag) - 1]} {tag}"
        n += 1
    used.add(title.lower())
    return title


def _write_sheet(ws, headers, widths, rows, freeze=True):
    ws.append(headers)
    for r in rows:
        ws.append(r)
    for row in ws.iter_rows():
        for cell in row:
            cell.font = FONT
    for n, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(n)].width = w
    if freeze:
        ws.freeze_panes = "A2"


def build_onboarding(training_path, credentials_path, output_path):
    """Write the Onboarding file to output_path; return a one-line summary."""
    training = _table(training_path, TRAINING_COLUMNS, "Training Roster")
    credentials = _table(credentials_path, CREDENTIAL_COLUMNS, "Credentials Roster")
    if not training:
        raise MaestroError("Training Roster: no people found under the header row.")

    emails = {}
    for c in credentials:
        cim = _cim(c["cim"])
        if cim != "":
            emails.setdefault(cim, _clean(c["email"]))

    people, seen, notes = [], set(), []
    no_cim, dupes, no_email, no_trainer = 0, [], [], []
    for t in training:
        cim = _cim(t["cim"])
        if cim == "":
            no_cim += 1
            continue
        if cim in seen:
            dupes.append(cim)
            continue
        seen.add(cim)
        trainer = _clean(t["trainer"])
        if not trainer:
            no_trainer.append(cim)
            trainer = "No trainer"
        email = emails.get(cim, "")
        if not email:
            no_email.append(cim)
        people.append((trainer, cim, _clean(t["first"]), _clean(t["last"]), email))

    people.sort(key=lambda p: (p[0].lower(), (0, p[1]) if isinstance(p[1], int) else (1, str(p[1]))))

    wb = openpyxl.Workbook()
    master = wb.active
    master.title = "Master"
    _write_sheet(master, MASTER_HEADERS, MASTER_WIDTHS, [list(p) for p in people], freeze=False)

    groups, used = {}, {"master"}
    for p in people:
        groups.setdefault(p[0], []).append(p)
    sheets = 0
    for trainer, members in groups.items():
        for i in range(0, len(members), GROUP_SIZE):
            suffix = FIRST_SUFFIX + SUFFIX_STEP * (i // GROUP_SIZE)
            ws = wb.create_sheet(_sheet_title(trainer, suffix, used))
            rows = [[None, last, first, None, email, None, cim, None]
                    for _, cim, first, last, email in members[i:i + GROUP_SIZE]]
            _write_sheet(ws, GROUP_HEADERS, GROUP_WIDTHS, rows)
            sheets += 1
    wb.save(output_path)

    def few(cims):
        shown = ", ".join(str(c) for c in cims[:5])
        return shown + (f" and {len(cims) - 5} more" if len(cims) > 5 else "")

    if no_email:
        notes.append(f"{len(no_email)} without an O365 email in the Credentials Roster (CIM {few(no_email)}): email left blank")
    if no_trainer:
        notes.append(f"{len(no_trainer)} without a trainer (CIM {few(no_trainer)}): put under \"No trainer\"")
    if dupes:
        notes.append(f"{len(dupes)} duplicate CIM{'s' if len(dupes) > 1 else ''} in the Training Roster (CIM {few(dupes)}): first row kept")
    if no_cim:
        notes.append(f"{no_cim} Training Roster row{'s' if no_cim > 1 else ''} without a CIM skipped")
    summary = (f"{len(people)} people, {len(groups)} trainer{'s' if len(groups) != 1 else ''}, "
               f"{sheets} trainer sheet{'s' if sheets != 1 else ''}.")
    if notes:
        summary += " Check: " + "; ".join(notes) + "."
    return summary
