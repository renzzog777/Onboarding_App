"""
Maestro: Training Roster + Credentials Roster -> Onboarding file.

Rules (checked cell by cell against the reference Onboarding file, plus
the admin's rules of 2026-12-01):
- Everyone on the Training Roster is included (any Status), except people
  marked in red: a red fill or red font on their Trainer, CIM, First Name or
  Last Name cell (a whole red row counts too). Other cells, such as notes,
  don't count. A .csv has no colours, so the page only accepts the Training
  Roster as .xlsx or .xls.
- The same cells' other colours (admin's rules, 2026-12-21) raise alerts on
  the run page, people still included: blue = rewave and green = rehire
  (check whether their Maestro account already exists), yellow = under 21
  (send equipment without a signature requirement). Any other colour is
  listed for checking.
- People only on the Credentials Roster are left out. The two rosters may be
  in any order: people are matched on CIM.
- Dashes in first and last names become spaces ("Mary-Jane" -> "Mary Jane").
- The O365 email comes from the Credentials Roster, matched on CIM.
- "Master" sheet: Trainer | CIM | First Name | Last Name | O365 email,
  grouped by trainer (A-Z), CIM ascending within each trainer.
- Then, per trainer, class sheets of up to 10 people in the same order,
  named "<Trainer> 1 of 5", "<Trainer> 2 of 5", ... (Excel forbids "/" in
  sheet names, so not "1/5"), with the account request columns; only Last Name, First Name, Email and Employee ID (CIM)
  are filled.

Columns are found by their header text (any order, any case), so extra or
moved columns in the rosters don't matter.

Plain, deterministic code (no LLM): the same inputs always give the same
file, and nothing in the rosters leaves this server.
"""
import colorsys
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime

import openpyxl
from openpyxl.styles import Font
from openpyxl.styles.colors import COLOR_INDEX

from .workbook import WorkbookError, read_sheets

RULES_READY = True

GROUP_SIZE = 10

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
    """Rows of the first sheet that has every wanted header, as dicts with
    "_sheet", "_row" (Excel row number) and "_cols" (key -> column number)."""
    try:
        sheets = read_sheets(path)
    except WorkbookError as e:
        raise MaestroError(f"{label}: {e}") from e
    for sheet, rows in sheets.items():
        for i, row in enumerate(rows[:10]):  # header within the first rows
            index = {_norm(h): n for n, h in enumerate(row) if _norm(h)}
            if all(_norm(h) in index for h in wanted.values()):
                cols = {key: index[_norm(h)] for key, h in wanted.items()}
                out = []
                for n, r in enumerate(rows[i + 1:], start=i + 2):
                    rec = {k: (r[c] if c < len(r) else None) for k, c in cols.items()}
                    if any(_clean(v) for v in rec.values()):
                        rec.update(_sheet=sheet, _row=n, _cols=cols)
                        out.append(rec)
                return out
    missing = ", ".join(f'"{h}"' for h in wanted.values())
    raise MaestroError(f"{label}: couldn't find a header row with the columns {missing}.")


DASHES = re.compile(r"[-\u2010-\u2015\u2212]+")


def _name(value):
    """'Mary-Jane ' -> 'Mary Jane' (any kind of dash, spaces tidied)."""
    return re.sub(r"\s+", " ", DASHES.sub(" ", _clean(value))).strip()


# ---------- red marks ----------

_THEME_ORDER = ["lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3",
                "accent4", "accent5", "accent6", "hlink", "folHlink"]


def _theme_colors(wb):
    """Theme index -> RGB hex from the workbook's own theme."""
    try:
        root = ET.fromstring(wb.loaded_theme)
    except Exception:
        return {}
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    scheme = root.find(f".//{ns}clrScheme")
    if scheme is None:
        return {}
    named = {}
    for el in scheme:
        tag = el.tag.replace(ns, "")
        srgb, sys_ = el.find(f"{ns}srgbClr"), el.find(f"{ns}sysClr")
        if srgb is not None:
            named[tag] = srgb.get("val")
        elif sys_ is not None:
            named[tag] = sys_.get("lastClr")
    return {i: named[n] for i, n in enumerate(_THEME_ORDER) if named.get(n)}


def _rgb(color, theme):
    if color is None:
        return None
    try:
        if color.type == "rgb" and isinstance(color.rgb, str):
            return color.rgb[-6:]
        if color.type == "indexed" and color.indexed < len(COLOR_INDEX):
            return COLOR_INDEX[color.indexed][-6:]
        if color.type == "theme":
            return theme.get(color.theme)
    except (TypeError, AttributeError):
        pass
    return None


COLOURS = ("red", "blue", "yellow", "green")


def colour_of(hex6):
    """'red', 'yellow', 'green', 'blue', 'other' (orange, purple...) or None
    (no colour: white, black, greys). Light and dark shades count, from the
    Excel and Google Sheets palettes (e.g. light red 3 F4CCCC, light yellow
    3 FFF2CC, light green 3 D9EAD3, light blue 3 CFE2F3)."""
    if not hex6 or len(hex6) != 6:
        return None
    try:
        r, g, b = (int(hex6[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return None
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.08 or v < 0.3:
        return None
    hue = h * 360
    if hue <= 15 or hue >= 340:
        return "red"
    if 40 <= hue < 70:   # Google's yellows all sit at 45 (as does Excel's "Orange" FFC000)
        return "yellow"
    if 70 <= hue < 170:
        return "green"
    if 170 <= hue < 260:
        return "blue"
    return "other"


def is_red(hex6):
    return colour_of(hex6) == "red"


def _xls_row_colours(path, records):
    """_row_colours for old .xls files (openpyxl can't read them)."""
    import xlrd
    book = xlrd.open_workbook(path, formatting_info=True)

    def colour(index):
        rgb = book.colour_map.get(index)  # None for "automatic"
        return colour_of("%02X%02X%02X" % rgb) if rgb else None

    found = {}
    for rec in records:
        sheet = book.sheet_by_name(rec["_sheet"])
        colours = set()
        for c in rec["_cols"].values():
            xf = book.xf_list[sheet.cell_xf_index(rec["_row"] - 1, c)]
            fill = xf.background
            if fill.fill_pattern:  # 0 = no fill, 1 = solid
                colours.add(colour(fill.pattern_colour_index))
                if fill.fill_pattern != 1:
                    colours.add(colour(fill.background_colour_index))
            colours.add(colour(book.font_list[xf.font_index].colour_index))
        colours.discard(None)
        if colours:
            found[rec["_row"]] = colours
    return found


def _row_colours(path, records):
    """{Excel row number: set of colours} from the fill or font colour of the
    Trainer/CIM/name cells (a whole coloured row counts too)."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xls" and records:
        return _xls_row_colours(path, records)
    if ext not in (".xlsx", ".xlsm") or not records:
        return {}
    wb = openpyxl.load_workbook(path)
    theme = _theme_colors(wb)
    found = {}
    for rec in records:
        ws = wb[rec["_sheet"]]
        colours = set()
        for c in rec["_cols"].values():
            cell = ws.cell(rec["_row"], c + 1)
            fill = cell.fill
            if fill is not None and fill.fill_type and fill.fill_type != "none":
                # solid fills use fgColor; pattern fills may use either
                colours.add(colour_of(_rgb(fill.fgColor, theme)))
                if fill.fill_type != "solid":
                    colours.add(colour_of(_rgb(fill.bgColor, theme)))
            if cell.font is not None:
                colours.add(colour_of(_rgb(cell.font.color, theme)))
        colours.discard(None)
        if colours:
            found[rec["_row"]] = colours
    wb.close()
    return found


# What each colour means on the Training Roster (admin's rules, 2026-12-21).
ALERTS = (
    ("red", "Marked in red", "Removed from the Onboarding file."),
    ("blue", "Rewaves (blue)", "Check whether their Maestro account already exists."),
    ("green", "Rehires (green)", "Check whether their Maestro account already exists."),
    ("yellow", "Under 21 (yellow)", "Send their equipment without a signature requirement."),
    ("other", "Other colours", "Not red, blue, yellow or green, so nothing was done: check what these marks mean."),
)


def _sheet_title(trainer, suffix, used):
    base = re.sub(r"[\[\]:*?/\\]", "", trainer).strip() or "No trainer"
    title = f"{base[:31 - len(suffix) - 1]} {suffix}"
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


def build_onboarding(training_path, credentials_path, output_path, alerts=None):
    """Write the Onboarding file to output_path; return a one-line summary.
    If alerts is a list, the colour alerts are appended to it (see ALERTS)."""
    training = _table(training_path, TRAINING_COLUMNS, "Training Roster")
    credentials = _table(credentials_path, CREDENTIAL_COLUMNS, "Credentials Roster")
    if not training:
        raise MaestroError("Training Roster: no people found under the header row.")

    colours = _row_colours(training_path, training)
    marked = {key: [] for key, _, _ in ALERTS}

    emails = {}
    for c in credentials:
        cim = _cim(c["cim"])
        if cim != "":
            emails.setdefault(cim, _clean(c["email"]))

    people, seen, notes = [], set(), []
    no_cim, dupes, no_email, no_trainer = 0, [], [], []
    for t in training:
        cim = _cim(t["cim"])
        row_colours = colours.get(t["_row"], set())
        person = {"cim": cim if cim != "" else f"row {t['_row']}",
                  "name": " ".join(x for x in (_name(t["first"]), _name(t["last"])) if x),
                  "trainer": _clean(t["trainer"])}
        if "red" in row_colours:
            marked["red"].append(person)
            continue
        if cim == "":
            no_cim += 1
            continue
        if cim in seen:
            dupes.append(cim)
            continue
        seen.add(cim)
        for key in ("blue", "green", "yellow", "other"):
            if key in row_colours:
                marked[key].append(person)
        trainer = _clean(t["trainer"])
        if not trainer:
            no_trainer.append(cim)
            trainer = "No trainer"
        email = emails.get(cim, "")
        if not email:
            no_email.append(cim)
        people.append((trainer, cim, _name(t["first"]), _name(t["last"]), email))

    if alerts is not None:
        for key, title, action in ALERTS:
            if marked[key]:
                alerts.append({"kind": key, "title": title, "action": action, "people": marked[key]})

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
        total = -(-len(members) // GROUP_SIZE)
        for i in range(0, len(members), GROUP_SIZE):
            suffix = f"{i // GROUP_SIZE + 1} of {total}"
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
    removed_red = [p["cim"] for p in marked["red"]]
    if removed_red:
        summary += f" Left out {len(removed_red)} marked in red (CIM {few(removed_red)})."
    if notes:
        summary += " Check: " + "; ".join(notes) + "."
    return summary


def classes_zip(output_path):
    """Every class sheet of a generated Onboarding file (all sheets except
    Master) as "<sheet name>.csv" in one ZIP, read back from the file itself
    so the CSVs always match what the admin inspected. UTF-8, no BOM."""
    import csv
    import io
    import zipfile

    wb = openpyxl.load_workbook(output_path, read_only=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for ws in wb.worksheets:
            if ws.title == "Master":
                continue
            text = io.StringIO()
            writer = csv.writer(text, lineterminator="\r\n")
            for row in ws.iter_rows(values_only=True):
                if any(v not in (None, "") for v in row):
                    writer.writerow(["" if v is None else _clean(v) for v in row])
            zf.writestr(f"{ws.title}.csv", text.getvalue())
    wb.close()
    return buf.getvalue()
