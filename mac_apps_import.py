"""
mac_apps_import.py
Excel import for Apps Version Control.

  read_file(path)      -> rows found in the spreadsheet (+ problems)
  plan(rows)           -> what importing would do, compared with the database
  apply(rows, source)  -> do it (one transaction), returns counts

Columns are found by their header (first 15 rows of each sheet, first sheet
with an app-name column wins), so the columns can be in any order and have
common alternative names. Each row is one app, optionally with one version.
An app on several rows gets every version: deployed versions are applied
oldest first, so the history (deployed -> replaced) builds itself.

Rules for apps that already exist (same name, ignoring case):
  vendor, bundle ID, category, deployment: a filled cell replaces the value
  notes: only filled in if the app has none
  blank cells never erase anything; versions already listed are left alone
"""
import re
from datetime import date, datetime

import database as db
import mac_apps as ma
from automations.workbook import read_sheets

MAX_ROWS = 5000
HEADERS = {
    "name": ["app", "app name", "application", "application name", "name", "software", "software name",
             "product", "title"],
    "vendor": ["vendor", "publisher", "developer", "manufacturer", "company"],
    "bundle_id": ["bundle id", "bundle identifier", "bundleid", "bundle", "identifier"],
    "category": ["category", "type", "group"],
    "deployment": ["deployment", "deployment method", "deployed via", "deploy method", "install method",
                   "installation method", "method", "delivery", "distribution"],
    "notes": ["notes", "note", "comments", "comment", "description", "remarks"],
    "version": ["version", "current version", "deployed version", "installed version", "app version",
                "latest version"],
    "status": ["status", "version status", "state"],
    "deployed_date": ["deployed on", "deployed", "deployed date", "deployment date", "date deployed",
                      "last updated", "updated", "update date", "last update"],
    "release_date": ["release date", "released", "released on"],
    "deployed_by": ["deployed by", "deployer", "installed by", "updated by", "technician", "engineer", "owner"],
}
TEMPLATE_HEADERS = ["App name", "Vendor", "Bundle ID", "Category", "Deployment", "Version", "Status",
                    "Deployed on", "Release date", "Notes", "Deployed by"]
STATUS_WORDS = {
    "Deployed": ["deployed", "production", "prod", "live", "current", "installed", "active", "in use"],
    "Testing": ["testing", "test", "pilot", "beta", "uat", "qa"],
    "Approved": ["approved", "ready"],
    "On hold": ["on hold", "hold", "paused", "blocked"],
    "Deprecated": ["deprecated", "retired", "old", "removed", "replaced", "previous"],
}


class ImportError_(Exception):
    pass


def _norm(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


_LOOKUP = {syn: field for field, syns in HEADERS.items() for syn in syns}


def _find_table(sheets):
    for sheet, rows in sheets.items():
        for i, row in enumerate(rows[:15]):
            cols = {}
            for c, cell in enumerate(row):
                field = _LOOKUP.get(_norm(cell))
                if field and field not in cols.values():
                    cols[c] = field
            if "name" in cols.values():
                return sheet, i, cols
    return None


def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        value = value.date()
    return " ".join(str(value).split())


def _date(value):
    """ISO date, or (None, why) when the cell can't be read safely."""
    if value in (None, ""):
        return "", None
    if isinstance(value, (datetime, date)):
        return (value.date() if isinstance(value, datetime) else value).isoformat(), None
    text = _text(value)
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$", text)
        if not m:
            return None, f"“{text}” is not a date"
        a, b, y = map(int, m.groups())
        if a > 12:
            d, mo = a, b
        elif b > 12:
            mo, d = a, b
        elif a == b:
            d = mo = a
        else:
            return None, f"“{text}” could be day/month or month/day; use 2026-12-31"
    try:
        return date(y, mo, d).isoformat(), None
    except ValueError:
        return None, f"“{text}” is not a date"


def map_deployment(text):
    t = _norm(text)
    for d in ma.DEPLOYMENTS:
        if t == _norm(d):
            return d
    for words, d in ((("installer",), "Jamf App Installers"), (("self",), "Self Service"),
                     (("vpp", "app store", "appstore", "mac app store"), "App Store (VPP)"),
                     (("patch",), "Patch Management"), (("policy", "jamf"), "Jamf policy"),
                     (("manual", "other", "script"), "Manual / other")):
        if any(w in t for w in words):
            return d
    return None


def map_status(text):
    t = _norm(text)
    for status, words in STATUS_WORDS.items():
        if t in words:
            return status
    for status, words in STATUS_WORDS.items():
        if any(w in t for w in words if len(w) > 3):
            return status
    return None


def read_file(path):
    """Rows of the first table with an app-name column, each a dict with the
    app fields, an optional version and the row's warnings."""
    sheets = read_sheets(path)  # raises automations.workbook.WorkbookError
    found = _find_table(sheets)
    if not found:
        raise ImportError_("No column with the app names was found. Name the column “App name” "
                           "(or Application, Name, Software…) in the first rows of the sheet.")
    sheet, header_row, cols = found
    rows, skipped = [], []
    for n, raw in enumerate(sheets[sheet][header_row + 1:], start=header_row + 2):
        cells = {field: raw[c] if c < len(raw) else None for c, field in cols.items()}
        if all(_text(v) == "" for v in cells.values()):
            continue
        if len(rows) >= MAX_ROWS:
            raise ImportError_(f"The sheet has more than {MAX_ROWS} rows.")
        r = {"row": n, "warnings": []}
        for f in ("name", "vendor", "bundle_id", "category", "version", "deployed_by"):
            r[f] = _text(cells.get(f))[:200]
        r["notes"] = str(cells.get("notes") or "").strip()[:ma.MAX_TEXT]
        if not r["name"]:
            skipped.append(n)
            continue
        if isinstance(cells.get("version"), float) and not cells["version"].is_integer():
            r["warnings"].append(f"version {r['version']} is stored as a number in Excel; "
                                 f"check it (24.10 would show as 24.1)")
        dep = _text(cells.get("deployment"))
        r["deployment"] = map_deployment(dep) if dep else ""
        if dep and not r["deployment"]:
            r["warnings"].append(f"unknown deployment “{dep}”, added to the notes")
            r["notes"] = (r["notes"] + "\n" if r["notes"] else "") + f"Deployment: {dep}"
        st = _text(cells.get("status"))
        r["status"] = (map_status(st) if st else "Deployed") if r["version"] else ""
        if r["version"] and st and not map_status(st):
            r["status"] = "Deployed"
            r["warnings"].append(f"unknown status “{st}”, imported as Deployed")
        for f in ("deployed_date", "release_date"):
            r[f], why = _date(cells.get(f))
            if why:
                r[f] = ""
                r["warnings"].append(f"{'deployed' if f == 'deployed_date' else 'release'} date ignored: {why}")
        if not r["version"] and (r["deployed_date"] or r["release_date"]):
            r["warnings"].append("dates ignored: there is no version on this row")
        rows.append(r)
    missing = [r["row"] for r in rows if r["version"] and not r["deployed_by"]
               and ma.needs_deployed_by(r["status"], r["deployed_date"])]
    if missing:
        shown = ", ".join(map(str, missing[:15])) + ("…" if len(missing) > 15 else "")
        raise ImportError_(f"“Deployed by” is missing on row{'s' * (len(missing) > 1)} {shown}. It is required "
                           f"for every deployed version (status Deployed or empty, or a Deployed on date). "
                           f"If the sheet has no such column, add one named “Deployed by”.")
    return {"sheet": sheet, "columns": sorted(set(cols.values()), key=list(HEADERS).index),
            "rows": rows, "skipped": skipped}


def _group(rows):
    """{lower name: {'name', app fields (first filled value wins), 'versions': [...], 'warnings'}}"""
    apps = {}
    for r in rows:
        a = apps.setdefault(r["name"].lower(), {"name": r["name"], "versions": [], "warnings": [], "rows": []})
        a["rows"].append(r["row"])
        for f in ("vendor", "bundle_id", "category", "deployment", "notes"):
            if r[f] and not a.get(f):
                a[f] = r[f]
        a["warnings"] += [f"row {r['row']}: {w}" for w in r["warnings"]]
        if r["version"]:
            if any(v["version"].lower() == r["version"].lower() for v in a["versions"]):
                a["warnings"].append(f"row {r['row']}: version {r['version']} is repeated, used once")
            else:
                a["versions"].append({k: r[k] for k in ("version", "status", "deployed_date", "release_date", "deployed_by")})
    for a in apps.values():
        # oldest deployment first, so each newer Deployed version replaces the previous one
        a["versions"].sort(key=lambda v: (v["status"] == "Deployed", v["deployed_date"] or "9999",
                                          ma.version_key(v["version"])))
    return apps


def plan(rows):
    """What apply() would do, without changing anything."""
    apps = _group(rows)
    with db.get_conn() as conn:
        existing = {r["name"].lower(): r for r in conn.execute("SELECT * FROM mac_apps")}
        listed = {}
        for v in conn.execute("SELECT app_id, version FROM mac_app_versions"):
            listed.setdefault(v["app_id"], set()).add(v["version"].lower())
    out = []
    for key, a in sorted(apps.items()):
        cur = existing.get(key)
        changes, new_versions, kept_versions = [], [], []
        if cur:
            for f, label in (("vendor", "Vendor"), ("bundle_id", "Bundle ID"), ("category", "Category"),
                             ("deployment", "Deployment")):
                if a.get(f) and a[f] != cur[f]:
                    changes.append((f, label, cur[f], a[f]))
            if a.get("notes") and not cur["notes"]:
                changes.append(("notes", "Notes", "", a["notes"]))
            elif a.get("notes") and a["notes"] != cur["notes"]:
                a["warnings"].append("the app already has notes; they were kept")
        known = listed.get(cur["id"], set()) if cur else set()
        for v in a["versions"]:
            (kept_versions if v["version"].lower() in known else new_versions).append(v)
        action = "new" if not cur else ("update" if changes or new_versions else "same")
        out.append({"key": key, "name": cur["name"] if cur else a["name"], "action": action, "app": a,
                    "changes": changes, "new_versions": new_versions, "kept_versions": kept_versions,
                    "warnings": a["warnings"]})
    counts = {k: sum(1 for p in out if p["action"] == k) for k in ("new", "update", "same")}
    counts["versions"] = sum(len(p["new_versions"]) for p in out)
    return out, counts


def _fill_replaced_dates(conn, app_id, imported):
    """Imported Deprecated versions with a deployed date but no replaced date were
    replaced when the next version (by deployed date) was rolled out."""
    deployed = sorted((v["deployed_date"], v["id"]) for v in conn.execute(
        "SELECT id, deployed_date FROM mac_app_versions WHERE app_id = ? AND deployed_date != ''", (app_id,)))
    for v in conn.execute("SELECT id, version, deployed_date FROM mac_app_versions WHERE app_id = ? "
                          "AND status = 'Deprecated' AND deployed_date != '' AND retired_date = ''", (app_id,)).fetchall():
        if v["version"].lower() not in imported:
            continue
        later = [d for d, i in deployed if d > v["deployed_date"] and i != v["id"]]
        if later:
            conn.execute("UPDATE mac_app_versions SET retired_date = ? WHERE id = ?", (later[0], v["id"]))


def apply(rows, source):
    """Import everything plan() shows, in one transaction."""
    steps, counts = plan(rows)
    now, today = db._now(), ma._today()
    with db.get_conn() as conn:
        for p in steps:
            a = p["app"]
            if p["action"] == "same":
                continue
            if p["action"] == "new":
                cur = conn.execute(
                    "INSERT INTO mac_apps (name, bundle_id, vendor, category, deployment, notes, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (a["name"], a.get("bundle_id", ""), a.get("vendor", ""), a.get("category", ""),
                     a.get("deployment", ""), a.get("notes", ""), now, now))
                app = {"id": cur.lastrowid, "name": a["name"]}
                ma._log(conn, app["id"], app["name"], f"App added (imported from {source})")
            else:
                app = dict(conn.execute("SELECT id, name FROM mac_apps WHERE name = ? COLLATE NOCASE",
                                        (p["name"],)).fetchone())
                for f, label, old, new in p["changes"]:
                    conn.execute(f"UPDATE mac_apps SET {f} = ? WHERE id = ?", (new, app["id"]))
                if p["changes"]:
                    parts = [f"{label}: “{old or '—'}” → “{new}”" if f != "notes" else "Notes added"
                             for f, label, old, new in p["changes"]]
                    ma._log(conn, app["id"], app["name"], f"Imported from {source}: " + "; ".join(parts))
            for v in p["new_versions"]:
                deployed = v["deployed_date"] or (today if v["status"] == "Deployed" else "")
                cur = conn.execute(
                    "INSERT INTO mac_app_versions (app_id, version, status, release_date, deployed_date, "
                    "retired_date, deployed_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?)",
                    (app["id"], v["version"], v["status"], v["release_date"], deployed, v.get("deployed_by", ""),
                     now, now))
                ma._log(conn, app["id"], app["name"],
                        f"Version {v['version']} added as {v['status']} (imported from {source})")
                if v["status"] == "Deployed":
                    ma._retire_other_deployed(conn, app, cur.lastrowid, deployed)
            if p["new_versions"]:
                _fill_replaced_dates(conn, app["id"], {v["version"].lower() for v in p["new_versions"]})
            conn.execute("UPDATE mac_apps SET updated_at = ? WHERE id = ?", (now, app["id"]))
    return counts


def template_workbook(path):
    """An empty import template with drop-down lists for Deployment and Status."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = "Apps"
    ws.append(TEMPLATE_HEADERS)
    ws.append(["Microsoft Teams", "Microsoft", "com.microsoft.teams2", "Communication", "Jamf App Installers",
               "24295.605.3225.8804", "Deployed", date(2026, 11, 3), "", "Example row: replace or delete it", "J. Smith"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for col, width in zip("ABCDEFGHIJK", (28, 18, 28, 18, 22, 20, 12, 14, 14, 40, 18)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    lists = wb.create_sheet("Lists")
    lists.append(["Deployment", "Status"])
    for i in range(max(len(ma.DEPLOYMENTS), len(ma.STATUSES))):
        lists.append([ma.DEPLOYMENTS[i] if i < len(ma.DEPLOYMENTS) else None,
                      ma.STATUSES[i] if i < len(ma.STATUSES) else None])
    for col, ref in (("E", f"Lists!$A$2:$A${len(ma.DEPLOYMENTS) + 1}"),
                     ("G", f"Lists!$B$2:$B${len(ma.STATUSES) + 1}")):
        dv = DataValidation(type="list", formula1=ref, allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"{col}2:{col}1000")
    for row in ws.iter_rows(min_row=2, max_row=1000, min_col=6, max_col=6):
        row[0].number_format = "@"  # versions as text, so 24.10 stays 24.10
    for row in ws.iter_rows(min_row=2, max_row=1000, min_col=8, max_col=9):
        for cell in row:
            cell.number_format = "yyyy-mm-dd"
    wb.save(path)
