"""
mac_apps.py
IT Workspace: Apps Version Control, the catalog of apps the IT department manages in
Jamf and the versions of each one. Everything is entered by hand (there is
no Jamf API connection).

  /it/apps                 catalog: search, add an app, CSV export
  /it/apps/<id>            one app: details, versions, activity log
  /it/apps/<id>/timeline   one app's updates drawn on a timeline
  /it/apps/<id>/icon.png   the app's icon (optional; mac_app_icons.py normalizes uploads)
  /it/apps/log             activity log of all apps
  /it/apps/releases        release history: every deployment, by year, with a timeline
  /it/apps/import          Excel import: upload, preview, confirm (mac_apps_import.py)

Version statuses: Testing -> Approved -> Deployed, plus On hold and
Deprecated. An app has at most one Deployed version: deploying a new one
retires the previous one and stamps its "replaced on" date, which gives
each app an update history (deployed -> replaced, days in use). Every
change is written to the activity log.
"""
import csv
import io
import json
import os
import re
import time
import uuid
from datetime import date, timedelta

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, send_file, url_for

import database as db
import mac_app_icons
import mac_apps_import
from auth import admin_required
from automations.workbook import ALLOWED_EXTENSIONS as WORKBOOK_EXTENSIONS, WorkbookError

STATUSES = ["Testing", "Approved", "Deployed", "On hold", "Deprecated"]
IN_PROGRESS = ("Testing", "Approved", "On hold")
DEPLOYMENTS = [
    "Jamf policy",
    "Jamf App Installers",
    "Self Service",
    "App Store (VPP)",
    "Patch Management",
    "Manual / other",
]
CATEGORY_PRESETS = ["Browser", "Communication", "Productivity", "Security", "Remote support", "VPN", "Utilities",
                    "Development", "Design"]
CATEGORY_OTHER = "__other__"  # the Category drop-down's "Other" choice; the text box beside it holds the name
APP_FIELDS = ("name", "bundle_id", "vendor", "category", "deployment", "notes")
VERSION_FIELDS = ("version", "status", "release_date", "deployed_date", "retired_date", "deployed_by")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_TEXT = 2000

bp = Blueprint("mac_apps", __name__, url_prefix="/it/apps")


@bp.before_request
@admin_required
def require_it_login():
    return None


# ------------------------------------------------------------------ helpers


def version_key(version):
    """Sort versions naturally: 10.2 after 9.10, 1.0.10 after 1.0.9."""
    parts = re.findall(r"\d+|[A-Za-z]+", version or "")
    return [(1, int(p), "") if p.isdigit() else (0, 0, p.lower()) for p in parts]


def _today():
    return date.today().isoformat()


def _log(conn, app_id, app_name, message):
    conn.execute(
        "INSERT INTO mac_app_log (app_id, app_name, ts, message) VALUES (?, ?, ?, ?)",
        (app_id, app_name, db._now(), message),
    )


def _clean(form, fields):
    return {f: " ".join(form.get(f, "").split()) if f != "notes" else form.get(f, "").strip()
            for f in fields}


def _app_form(form):
    """The app fields of a submitted add/edit form. Category comes from a
    drop-down; its Other choice takes the typed name from category_other."""
    data = _clean(form, APP_FIELDS)
    if data["category"] == CATEGORY_OTHER:
        data["category"] = " ".join(form.get("category_other", "").split())
    return data


def categories():
    """Choices for the Category drop-down: the usual ones plus every category already in use."""
    with db.get_conn() as conn:
        used = [r[0] for r in conn.execute("SELECT DISTINCT category FROM mac_apps WHERE category != ''")]
    seen = {}
    for c in CATEGORY_PRESETS + used:
        seen.setdefault(c.lower(), c)
    return sorted(seen.values(), key=str.lower)


def _app_problem(data, app_id=None):
    if not data["name"]:
        return "The app name is required."
    if any(len(v) > MAX_TEXT for v in data.values()):
        return "A field is too long."
    if data["deployment"] and data["deployment"] not in DEPLOYMENTS:
        return "Choose a deployment method from the list."
    with db.get_conn() as conn:
        clash = conn.execute("SELECT id FROM mac_apps WHERE name = ? COLLATE NOCASE AND id IS NOT ?",
                             (data["name"], app_id)).fetchone()
    if clash:
        return f"There is already an app called “{data['name']}”."
    return None


DEPLOYED_BY_REQUIRED = "Enter who deployed the version (Deployed by)."


def needs_deployed_by(status, deployed_date, full_form=True):
    """Deployed by is required for a version that is rolled out: marked
    Deployed, or saved from the add/edit form with a Deployed on date."""
    return status == "Deployed" or bool(full_form and deployed_date)


def _version_problem(data, app_id, version_id=None, full_form=True):
    if not data["version"]:
        return "The version number is required."
    if data["status"] not in STATUSES:
        return "Choose a status from the list."
    if not data["deployed_by"] and needs_deployed_by(data["status"], data["deployed_date"], full_form):
        return DEPLOYED_BY_REQUIRED
    if any(len(v) > MAX_TEXT for v in data.values()):
        return "A field is too long."
    for f in ("release_date", "deployed_date", "retired_date"):
        if data[f] and not DATE_RE.match(data[f]):
            return "Dates must look like 2026-12-31."
    if data["retired_date"] and data["deployed_date"] and data["retired_date"] < data["deployed_date"]:
        return "The replaced date can't be before the deployed date."
    with db.get_conn() as conn:
        clash = conn.execute(
            "SELECT id FROM mac_app_versions WHERE app_id = ? AND version = ? COLLATE NOCASE AND id IS NOT ?",
            (app_id, data["version"], version_id)).fetchone()
    if clash:
        return f"Version {data['version']} is already listed for this app."
    return None


def _retire_other_deployed(conn, app, keep_version_id, on_date):
    """Only one Deployed version per app, and it is the one deployed last.

    Called after version `keep_version_id` was marked Deployed on `on_date`.
    If it is the newest deployment, the previously deployed version becomes
    Deprecated, replaced on `on_date`. If it was deployed BEFORE the current one
    (an old version being recorded for the history), it is the one that goes
    to Deprecated instead, replaced on the date the next version was deployed,
    and the version it took over from gets its replaced date moved to
    `on_date`. Returns the replaced date when `keep_version_id` itself was
    retired, else None."""
    rows = conn.execute(
        "SELECT id, version, status, deployed_date, retired_date FROM mac_app_versions "
        "WHERE app_id = ? AND deployed_date != '' AND status IN ('Deployed', 'Deprecated')",
        (app["id"],)).fetchall()
    deployed = [r for r in rows if r["status"] == "Deployed"]
    if len(deployed) < 2:
        return None
    newest = max(deployed, key=lambda r: (r["deployed_date"], r["id"] == keep_version_id, version_key(r["version"])))
    result = None
    for old in deployed:
        if old["id"] == newest["id"]:
            continue
        later = [r["deployed_date"] for r in rows if r["id"] != old["id"] and r["deployed_date"] > old["deployed_date"]]
        replaced = min(later) if later else newest["deployed_date"]
        conn.execute("UPDATE mac_app_versions SET status = 'Deprecated', retired_date = ?, updated_at = ? WHERE id = ?",
                     (replaced, db._now(), old["id"]))
        if old["id"] == keep_version_id:
            result = replaced
            _log(conn, app["id"], app["name"],
                 f"Version {old['version']}: deployed {old['deployed_date']}, before the current version "
                 f"{newest['version']}, so recorded as Deprecated (replaced on {replaced})")
            # the version that was in use when this one came out now ends on its deployed date
            for prev in rows:
                if (prev["status"] == "Deprecated" and prev["id"] != old["id"]
                        and prev["deployed_date"] < old["deployed_date"] < (prev["retired_date"] or "9999")):
                    conn.execute("UPDATE mac_app_versions SET retired_date = ?, updated_at = ? WHERE id = ?",
                                 (old["deployed_date"], db._now(), prev["id"]))
                    _log(conn, app["id"], app["name"],
                         f"Version {prev['version']}: replaced date {prev['retired_date'] or '—'} → "
                         f"{old['deployed_date']} (replaced by {old['version']})")
        else:
            _log(conn, app["id"], app["name"],
                 f"Version {old['version']}: Deployed → Deprecated (replaced on {replaced})")
    return result


def _touch(conn, app_id):
    conn.execute("UPDATE mac_apps SET updated_at = ? WHERE id = ?", (db._now(), app_id))


def get_app(app_id):
    with db.get_conn() as conn:
        app = conn.execute("SELECT * FROM mac_apps WHERE id = ?", (app_id,)).fetchone()
    if not app:
        abort(404, description="App not found.")
    return app


def versions_of(conn, app_id):
    rows = conn.execute("SELECT * FROM mac_app_versions WHERE app_id = ?", (app_id,)).fetchall()
    return sorted(rows, key=lambda v: version_key(v["version"]), reverse=True)


def update_history(versions, today=None):
    """Every version that was deployed, newest deployment first, with when it
    was replaced and how many days it was in use."""
    today = today or _today()
    rows = []
    for v in versions:
        if not v["deployed_date"] or v["status"] not in ("Deployed", "Deprecated", "On hold"):
            continue
        if v["status"] == "On hold" and not v["retired_date"]:
            continue  # put on hold before it was ever rolled out
        current = v["status"] == "Deployed"
        end = today if current or not v["retired_date"] else v["retired_date"]
        days = (date.fromisoformat(end) - date.fromisoformat(v["deployed_date"])).days
        rows.append({"version": v, "current": current, "days": max(days, 0)})
    return sorted(rows, key=lambda r: (r["version"]["deployed_date"], version_key(r["version"]["version"])),
                  reverse=True)


def catalog():
    """Every app with its deployed version and the newest version in progress."""
    with db.get_conn() as conn:
        apps = conn.execute("SELECT * FROM mac_apps ORDER BY name COLLATE NOCASE").fetchall()
        rows = []
        for a in apps:
            versions = versions_of(conn, a["id"])
            deployed = next((v for v in versions if v["status"] == "Deployed"), None)
            pending = next((v for v in versions if v["status"] in IN_PROGRESS
                            and (not deployed or version_key(v["version"]) > version_key(deployed["version"]))), None)
            rows.append({"app": a, "deployed": deployed, "pending": pending, "count": len(versions)})
    return rows


def deployment_records(today=None):
    """Every deployment of every app (the Update histories put together), newest
    first, each with the version it replaced."""
    out = []
    with db.get_conn() as conn:
        apps = conn.execute("SELECT * FROM mac_apps").fetchall()
        for a in apps:
            hist = update_history(versions_of(conn, a["id"]), today)  # newest first
            for i, h in enumerate(hist):
                v = h["version"]
                out.append({
                    "app": a, "version": v["version"], "status": v["status"], "deployed_by": v["deployed_by"],
                    "deployed": v["deployed_date"], "current": h["current"], "days": h["days"],
                    "replaced_on": "" if h["current"] else v["retired_date"],
                    "previous": hist[i + 1]["version"]["version"] if i + 1 < len(hist) else "",
                })
    out.sort(key=lambda r: (r["deployed"], r["app"]["name"].lower(), version_key(r["version"])), reverse=True)
    return out


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def year_report(records, year, today=None):
    """One year of the release history: the deployments made that year (oldest
    first), counts per month, and one timeline lane per app updated that year
    showing which version was in use on each day (clipped to the year)."""
    today = today or _today()
    first, last = date(year, 1, 1), date(year, 12, 31)
    span = (last - first).days + 1
    entries = sorted((r for r in records if r["deployed"][:4] == str(year)),
                     key=lambda r: (r["deployed"], r["app"]["name"].lower()))
    months = [0] * 12
    for r in entries:
        months[int(r["deployed"][5:7]) - 1] += 1

    def pct(d):
        return round(max(0, min(span, (d - first).days)) / span * 100, 3)

    lanes = []
    for app_id in dict.fromkeys(r["app"]["id"] for r in entries):
        segs = []
        for r in records:  # this app's deployments in use at some point of the year
            if r["app"]["id"] != app_id:
                continue
            start = date.fromisoformat(r["deployed"])
            end = date.fromisoformat(today if r["current"] or not r["replaced_on"] else r["replaced_on"])
            if start > last or end < first:
                continue
            left, right = pct(start), pct(end + timedelta(days=1)) if r["current"] else pct(end)
            segs.append({"r": r, "left": left, "width": round(max(right - left, 0.4), 3),
                         "carried": start < first, "new": start >= first,
                         "short": f"from {start.year}" if start < first else f"{MONTHS[start.month - 1]} {start.day}"})
        segs.sort(key=lambda s: (s["left"], s["r"]["deployed"]))
        up, down = _place_labels(segs, RELEASE_LABEL_W)
        lane_app = next(r["app"] for r in entries if r["app"]["id"] == app_id)
        lanes.append({"app": lane_app, "segs": segs, "up": up, "down": down,
                      "count": sum(1 for r in entries if r["app"]["id"] == app_id)})
    lanes.sort(key=lambda l: l["app"]["name"].lower())
    t = date.fromisoformat(today)
    return {
        "year": year, "entries": entries, "months": months, "month_max": max(months) or 1,
        "lanes": lanes, "apps_updated": len(lanes),
        "busiest": MONTHS[months.index(max(months))] if entries else "",
        "today_pct": pct(t) if first <= t <= last else None,
        "month_ticks": [{"name": MONTHS[m], "left": pct(date(year, m + 1, 1))} for m in range(12)],
    }


def _month_add(d, months):
    m = d.month - 1 + months
    return date(d.year + m // 12, m % 12 + 1, 1)


TIMELINE_LABEL_W = 18  # a version label's width, in % of the narrowest timeline (9rem of 50rem)
RELEASE_LABEL_W = 16   # release history lanes: compact labels, 6.5rem of a 42rem lane


def _place_labels(lanes, w=TIMELINE_LABEL_W):
    """Give each deployment's label a place on the timeline: above or below
    the axis ("side"), how far out ("level", 0 = next to the axis) and how it
    lines up with its dot ("align": centred, or left/right-anchored near the
    ends). Labels alternate above and below; one that would overlap a label
    already placed moves to the other side, then further out. Returns how many
    levels each side uses. `lanes` must be ordered left to right."""
    taken = {"up": [], "down": []}  # per side, per level: right edge of the last label
    for i, l in enumerate(lanes):
        x = l["left"]
        align, lo = ("start", x - 2) if x < w / 2 else ("end", x - w + 2) if x > 100 - w / 2 else ("center", x - w / 2)
        pref = ("up", "down") if i % 2 == 0 else ("down", "up")
        level = 0
        while True:
            side = next((sd for sd in pref if len(taken[sd]) <= level or taken[sd][level] <= lo), None)
            if side:
                break
            level += 1
        if len(taken[side]) <= level:
            taken[side].append(0)
        taken[side][level] = lo + w + 1
        l.update(side=side, level=level, align=align)
    return len(taken["up"]), len(taken["down"])


def app_timeline(versions, today=None):
    """One app's whole update history for drawing: one lane per deployed
    version (oldest first), each bar from the day it was deployed to the day
    it was replaced (or today), on an axis from the first deployment's month
    to the end of the current month. Ticks are months, quarters or years
    depending on how long the history is."""
    today = today or _today()
    hist = list(reversed(update_history(versions, today)))  # oldest first
    if not hist:
        return None
    t = date.fromisoformat(today)
    first_day = min(date.fromisoformat(h["version"]["deployed_date"]) for h in hist)
    start = date(first_day.year, first_day.month, 1)
    end = _month_add(date(t.year, t.month, 1), 1)  # first day after the axis
    span = (end - start).days

    def pct(d):
        return round(max(0, min(span, (d - start).days)) / span * 100, 3)

    months = (end.year - start.year) * 12 + end.month - start.month
    step = 1 if months <= 18 else 3 if months <= 48 else 12
    ticks, d = [], start
    if step == 12 and start.month != 1:
        d = date(start.year + 1, 1, 1)
    elif step == 3 and (start.month - 1) % 3:
        d = _month_add(start, 3 - (start.month - 1) % 3)
    while d < end:
        name = str(d.year) if step == 12 else (f"{MONTHS[d.month - 1]} {d.year}" if d.month == 1 or not ticks
                                                else MONTHS[d.month - 1])
        ticks.append({"name": name, "left": pct(d)})
        d = _month_add(d, step)

    lanes, gaps = [], []
    for i, h in enumerate(hist):
        v = h["version"]
        deployed = date.fromisoformat(v["deployed_date"])
        stop = t if h["current"] or not v["retired_date"] else date.fromisoformat(v["retired_date"])
        left = pct(deployed)
        right = pct(stop + timedelta(days=1)) if h["current"] else pct(stop)  # a replaced bar ends where the next starts
        prev = hist[i - 1]["version"] if i else None
        after = (deployed - date.fromisoformat(prev["deployed_date"])).days if prev else None
        if after is not None:
            gaps.append(after)
        lanes.append({"v": v, "current": h["current"], "days": h["days"], "left": left,
                      "width": round(max(right - left, 0.6), 3), "previous": prev["version"] if prev else "",
                      "after": after, "open_ended": not h["current"] and not v["retired_date"]})
    up, down = _place_labels(lanes)
    return {
        "lanes": lanes, "ticks": ticks, "today_pct": pct(t), "up": up, "down": down,
        "first": hist[0]["version"]["deployed_date"], "updates": len(hist),
        "current": next((l for l in lanes if l["current"]), None),
        "avg_gap": round(sum(gaps) / len(gaps)) if gaps else None,
        "longest": max(lanes, key=lambda l: l["days"]),
        "milestones": list(reversed(lanes)),  # newest first for the list
    }


# -------------------------------------------------------------------- pages


@bp.get("")
def index(error=None, form=None, status=200):
    rows = catalog()
    counts = {
        "apps": len(rows),
        "pending": sum(1 for r in rows if r["pending"]),
        "on_hold": sum(1 for r in rows if r["pending"] and r["pending"]["status"] == "On hold"),
        "none": sum(1 for r in rows if not r["deployed"]),
    }
    return render_template("mac_apps/index.html", rows=rows, counts=counts, deployments=DEPLOYMENTS,
                           statuses=STATUSES, error=error, form=form or {}, icon_accept=mac_app_icons.ACCEPT,
                           categories=categories()), status


@bp.post("")
def create():
    data = _app_form(request.form)
    first = _clean(request.form, ("first_version", "first_status", "first_deployed_by"))
    if first["first_status"] not in STATUSES:
        first["first_status"] = "Deployed"
    problem = _app_problem(data)
    if not problem and first["first_version"] and not first["first_deployed_by"] \
            and needs_deployed_by(first["first_status"], ""):
        problem = DEPLOYED_BY_REQUIRED
    if not problem and len(first["first_deployed_by"]) > 200:
        problem = "A field is too long."
    icon = None
    upload = request.files.get("icon")
    if not problem and upload and upload.filename:
        try:
            icon = mac_app_icons.normalize(upload.read(mac_app_icons.MAX_BYTES + 1))
        except mac_app_icons.IconError as e:
            problem = f"Icon: {e}"
    if problem:
        return index(error=problem, form={**data, **first}, status=400)
    with db.get_conn() as conn:
        now = db._now()
        cur = conn.execute(
            "INSERT INTO mac_apps (name, bundle_id, vendor, category, deployment, notes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (*[data[f] for f in APP_FIELDS], now, now))
        app_id = cur.lastrowid
        _log(conn, app_id, data["name"], "App added")
        if icon:
            mac_app_icons.save(app_id, icon)
            conn.execute("UPDATE mac_apps SET icon_at = ? WHERE id = ?", (now, app_id))
            _log(conn, app_id, data["name"], "Icon uploaded")
        if first["first_version"]:
            status = first["first_status"]
            conn.execute(
                "INSERT INTO mac_app_versions (app_id, version, status, deployed_date, deployed_by, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (app_id, first["first_version"], status, _today() if status == "Deployed" else "",
                 first["first_deployed_by"], now, now))
            _log(conn, app_id, data["name"], f"Version {first['first_version']} added as {status}"
                 + (f", deployed by {first['first_deployed_by']}" if first["first_deployed_by"] else ""))
    flash(f"Added “{data['name']}”.")
    return redirect(url_for(".detail", app_id=app_id))


@bp.get("/<int:app_id>")
def detail(app_id, error=None, status=200, open_form=None):
    app = get_app(app_id)
    with db.get_conn() as conn:
        versions = versions_of(conn, app_id)
        log = conn.execute("SELECT * FROM mac_app_log WHERE app_id = ? ORDER BY ts DESC, id DESC LIMIT 200",
                           (app_id,)).fetchall()
    return render_template("mac_apps/detail.html", app=app, versions=versions, log=log,
                           history=update_history(versions),
                           deployments=DEPLOYMENTS, statuses=STATUSES, error=error,
                           open_form=open_form, today=_today(), icon_accept=mac_app_icons.ACCEPT, categories=categories(),
                           icon_size=mac_app_icons.ICON_SIZE), status


@bp.get("/<int:app_id>/timeline")
def timeline(app_id):
    app = get_app(app_id)
    with db.get_conn() as conn:
        versions = versions_of(conn, app_id)
    upcoming = [v for v in versions if v["status"] in ("Testing", "Approved")]
    return render_template("mac_apps/timeline.html", app=app, t=app_timeline(versions),
                           upcoming=upcoming, today=_today())


@bp.post("/<int:app_id>/edit")
def edit(app_id):
    app = get_app(app_id)
    data = _app_form(request.form)
    problem = _app_problem(data, app_id)
    if problem:
        return detail(app_id, error=problem, status=400, open_form="app")
    labels = {"name": "Name", "bundle_id": "Bundle ID", "vendor": "Vendor", "category": "Category",
              "deployment": "Deployment", "notes": "Notes"}
    changed = [f for f in APP_FIELDS if data[f] != app[f]]
    if changed:
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE mac_apps SET name = ?, bundle_id = ?, vendor = ?, category = ?, deployment = ?, notes = ?, "
                "updated_at = ? WHERE id = ?", (*[data[f] for f in APP_FIELDS], db._now(), app_id))
            parts = [f"{labels[f]}: “{app[f] or '—'}” → “{data[f] or '—'}”" for f in changed if f != "notes"]
            if "notes" in changed:
                parts.append("Notes updated")
            _log(conn, app_id, data["name"], "; ".join(parts))
        flash("Saved.")
    return redirect(url_for(".detail", app_id=app_id))


@bp.post("/<int:app_id>/delete")
def delete(app_id):
    app = get_app(app_id)
    with db.get_conn() as conn:
        _log(conn, app_id, app["name"], "App deleted (with its versions)")
        conn.execute("DELETE FROM mac_apps WHERE id = ?", (app_id,))
    mac_app_icons.remove(app_id)
    flash(f"Deleted “{app['name']}”. Its history stays in the activity log.")
    return redirect(url_for(".index"))


# ------------------------------------------------------------------ icons


@bp.get("/<int:app_id>/icon.png")
def icon(app_id):
    app = get_app(app_id)
    if not app["icon_at"] or not os.path.exists(mac_app_icons.path(app_id)):
        abort(404)
    # The page links it as icon.png?v=<icon_at>, so a new upload gets a new URL.
    return send_file(mac_app_icons.path(app_id), mimetype="image/png", max_age=30 * 86400)


@bp.post("/<int:app_id>/icon")
def upload_icon(app_id):
    app = get_app(app_id)
    upload = request.files.get("icon")
    try:
        png = mac_app_icons.normalize(upload.read(mac_app_icons.MAX_BYTES + 1) if upload and upload.filename else b"")
    except mac_app_icons.IconError as e:
        return detail(app_id, error=f"Icon: {e}", status=400, open_form="icon")
    mac_app_icons.save(app_id, png)
    with db.get_conn() as conn:
        conn.execute("UPDATE mac_apps SET icon_at = ?, updated_at = ? WHERE id = ?", (db._now(), db._now(), app_id))
        _log(conn, app_id, app["name"], "Icon replaced" if app["icon_at"] else "Icon uploaded")
    flash(f"Icon saved, resized to {mac_app_icons.ICON_SIZE}×{mac_app_icons.ICON_SIZE}.")
    return redirect(url_for(".detail", app_id=app_id))


@bp.post("/<int:app_id>/icon/delete")
def delete_icon(app_id):
    app = get_app(app_id)
    mac_app_icons.remove(app_id)
    if app["icon_at"]:
        with db.get_conn() as conn:
            conn.execute("UPDATE mac_apps SET icon_at = '', updated_at = ? WHERE id = ?", (db._now(), app_id))
            _log(conn, app_id, app["name"], "Icon removed")
        flash("Icon removed.")
    return redirect(url_for(".detail", app_id=app_id))


# ------------------------------------------------------------------ versions


@bp.post("/<int:app_id>/versions")
def add_version(app_id):
    app = get_app(app_id)
    data = _clean(request.form, VERSION_FIELDS)
    problem = _version_problem(data, app_id)
    if problem:
        return detail(app_id, error=problem, status=400, open_form="version")
    if data["status"] == "Deployed":
        data["deployed_date"] = data["deployed_date"] or _today()
        data["retired_date"] = ""
    with db.get_conn() as conn:
        now = db._now()
        cur = conn.execute(
            "INSERT INTO mac_app_versions (app_id, version, status, release_date, deployed_date, retired_date, "
            "deployed_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (app_id, *[data[f] for f in VERSION_FIELDS], now, now))
        _log(conn, app_id, app["name"], f"Version {data['version']} added as {data['status']}"
             + (f", deployed by {data['deployed_by']}" if data["deployed_by"] else ""))
        older = None
        if data["status"] == "Deployed":
            older = _retire_other_deployed(conn, app, cur.lastrowid, data["deployed_date"])
        _touch(conn, app_id)
    flash(f"Added version {data['version']}." + _older_note(data, older))
    return redirect(url_for(".detail", app_id=app_id))


def _get_version(app_id, version_id):
    with db.get_conn() as conn:
        v = conn.execute("SELECT * FROM mac_app_versions WHERE id = ? AND app_id = ?",
                         (version_id, app_id)).fetchone()
    if not v:
        abort(404, description="Version not found.")
    return v


@bp.post("/<int:app_id>/versions/<int:version_id>")
def edit_version(app_id, version_id):
    """Full edit (version, dates, deployed by) or just a status change."""
    app = get_app(app_id)
    old = _get_version(app_id, version_id)
    data = {f: old[f] for f in VERSION_FIELDS}
    data.update({k: v for k, v in _clean(request.form, VERSION_FIELDS).items() if k in request.form})
    if data["status"] == "Deployed":
        if old["status"] != "Deployed" and not data["deployed_date"]:
            data["deployed_date"] = _today()
        data["retired_date"] = ""  # in use again
    elif old["status"] == "Deployed" and not data["retired_date"] and data["deployed_date"]:
        data["retired_date"] = max(_today(), data["deployed_date"])  # taken out of use today
    problem = _version_problem(data, app_id, version_id, full_form="deployed_by" in request.form)
    if problem:
        return detail(app_id, error=problem, status=400)
    changed = [f for f in VERSION_FIELDS if data[f] != old[f]]
    if not changed:
        return redirect(url_for(".detail", app_id=app_id))
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE mac_app_versions SET version = ?, status = ?, release_date = ?, deployed_date = ?, "
            "retired_date = ?, deployed_by = ?, "
            "updated_at = ? WHERE id = ?", (*[data[f] for f in VERSION_FIELDS], db._now(), version_id))
        parts = []
        if "version" in changed:
            parts.append(f"renamed from {old['version']}")
        if "status" in changed:
            parts.append(f"{old['status']} → {data['status']}")
        for f, label in (("release_date", "release date"), ("deployed_date", "deployed date"),
                         ("retired_date", "replaced date")):
            if f in changed:
                parts.append(f"{label} {data[f] or 'cleared'}")
        if "deployed_by" in changed:
            parts.append(f"deployed by {data['deployed_by'] or 'cleared'}")
        _log(conn, app_id, app["name"], f"Version {data['version']}: " + ", ".join(parts))
        older = None
        if data["status"] == "Deployed":
            older = _retire_other_deployed(conn, app, version_id, data["deployed_date"])
        _touch(conn, app_id)
    flash(f"Version {data['version']} updated." + _older_note(data, older))
    return redirect(url_for(".detail", app_id=app_id))


def _older_note(data, replaced_on):
    if not replaced_on:
        return ""
    return (f" It was deployed on {data['deployed_date']}, before the current version, so it is kept in the "
            f"history as Deprecated (replaced on {replaced_on}).")


@bp.post("/<int:app_id>/versions/<int:version_id>/delete")
def delete_version(app_id, version_id):
    app = get_app(app_id)
    v = _get_version(app_id, version_id)
    with db.get_conn() as conn:
        conn.execute("DELETE FROM mac_app_versions WHERE id = ?", (version_id,))
        _log(conn, app_id, app["name"], f"Version {v['version']} deleted (was {v['status']})")
        _touch(conn, app_id)
    flash(f"Deleted version {v['version']}.")
    return redirect(url_for(".detail", app_id=app_id))


# --------------------------------------------------------- log and exports


@bp.get("/log")
def log():
    with db.get_conn() as conn:
        entries = conn.execute("SELECT * FROM mac_app_log ORDER BY ts DESC, id DESC LIMIT 500").fetchall()
    return render_template("mac_apps/log.html", entries=entries)


@bp.get("/releases")
def releases():
    records = deployment_records()
    per_year = {}
    for r in records:
        per_year[int(r["deployed"][:4])] = per_year.get(int(r["deployed"][:4]), 0) + 1
    years = sorted(per_year, reverse=True)
    this_year = date.today().year
    year = request.args.get("year", type=int)
    if year is None or not 1990 <= year <= 2100:
        year = this_year if this_year in per_year or not years else years[0]
    with db.get_conn() as conn:
        deployed_apps = conn.execute("SELECT COUNT(DISTINCT app_id) FROM mac_app_versions "
                                     "WHERE status = 'Deployed'").fetchone()[0]
    return render_template("mac_apps/releases.html", report=year_report(records, year), years=years,
                           per_year=per_year, year_max=max(per_year.values(), default=1),
                           deployed_apps=deployed_apps, months=MONTHS)


def _csv(filename, header, rows):
    buf = io.StringIO()
    buf.write("﻿")  # Excel opens it as UTF-8
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.get("/export/catalog.csv")
def export_catalog():
    rows = [[r["app"]["name"], r["app"]["vendor"], r["app"]["category"], r["app"]["bundle_id"],
             r["app"]["deployment"],
             r["deployed"]["version"] if r["deployed"] else "",
             r["deployed"]["deployed_date"] if r["deployed"] else "",
             r["pending"]["version"] if r["pending"] else "",
             r["pending"]["status"] if r["pending"] else "",
             r["app"]["notes"]] for r in catalog()]
    return _csv(f"apps_version_control_{_today()}.csv",
                ["App", "Vendor", "Category", "Bundle ID", "Deployment", "Deployed version", "Deployed on",
                 "Next version", "Next version status", "Notes"], rows)


@bp.get("/export/versions.csv")
def export_versions():
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.name, v.version, v.status, v.release_date, v.deployed_date, v.retired_date, v.deployed_by, "
            "v.updated_at "
            "FROM mac_app_versions v JOIN mac_apps a ON a.id = v.app_id").fetchall()
    # by app, newest version first (two stable sorts)
    rows = sorted(rows, key=lambda r: version_key(r[1]), reverse=True)
    rows = sorted(rows, key=lambda r: r[0].lower())
    return _csv(f"apps_version_control_versions_{_today()}.csv",
                ["App", "Version", "Status", "Release date", "Deployed on", "Replaced on", "Deployed by",
                 "Last change (UTC)"],
                [list(r) for r in rows])


@bp.get("/export/releases.csv")
def export_releases():
    year = request.args.get("year", type=int)
    records = sorted(deployment_records(), key=lambda r: (r["deployed"], r["app"]["name"].lower()))
    if year:
        records = [r for r in records if r["deployed"][:4] == str(year)]
    rows = [[r["deployed"][:4], r["deployed"], r["app"]["name"], r["app"]["vendor"], r["app"]["category"],
             r["version"], r["previous"], "Yes" if r["current"] else r["replaced_on"], r["days"], r["deployed_by"]]
            for r in records]
    name = f"apps_release_history_{year}.csv" if year else f"apps_release_history_{_today()}.csv"
    return _csv(name, ["Year", "Deployed on", "App", "Vendor", "Category", "Version", "Replaced version",
                       "Replaced on (or still in use)", "Days in use", "Deployed by"], rows)


@bp.get("/export/log.csv")
def export_log():
    with db.get_conn() as conn:
        rows = conn.execute("SELECT ts, app_name, message FROM mac_app_log ORDER BY ts DESC, id DESC").fetchall()
    return _csv(f"apps_version_control_log_{_today()}.csv", ["Time (UTC)", "App", "Change"], [list(r) for r in rows])


# -------------------------------------------------------------- Excel import
# Upload -> preview (nothing saved) -> confirm. The parsed rows wait in a
# small JSON file between the two steps; the uploaded file itself is not kept.

IMPORT_DIR = os.path.join(os.path.dirname(db.DB_PATH), "apps_import")
TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")


def _import_cleanup():
    os.makedirs(IMPORT_DIR, exist_ok=True)
    cutoff = time.time() - 86400
    for f in os.listdir(IMPORT_DIR):
        p = os.path.join(IMPORT_DIR, f)
        if os.path.getmtime(p) < cutoff:
            os.remove(p)


@bp.get("/import")
def import_page(error=None, status=200):
    return render_template("mac_apps/import.html", error=error,
                           headers=mac_apps_import.TEMPLATE_HEADERS, deployments=DEPLOYMENTS,
                           statuses=STATUSES), status


@bp.get("/import/template.xlsx")
def import_template():
    _import_cleanup()
    path = os.path.join(IMPORT_DIR, f"template-{uuid.uuid4().hex}.xlsx")
    mac_apps_import.template_workbook(path)
    with open(path, "rb") as f:
        data = f.read()
    os.remove(path)
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="apps_version_control_template.xlsx"'})


@bp.post("/import")
def import_preview():
    f = request.files.get("file")
    if not f or not f.filename:
        return import_page(error="Choose an Excel or CSV file.", status=400)
    ext = os.path.splitext(f.filename)[1].lower().lstrip(".")
    if ext not in WORKBOOK_EXTENSIONS:
        return import_page(error="Only Excel (.xlsx, .xlsm, .xls) or CSV files can be imported.", status=400)
    _import_cleanup()
    token = uuid.uuid4().hex
    upload = os.path.join(IMPORT_DIR, f"{token}.{ext}")
    f.save(upload)
    try:
        parsed = mac_apps_import.read_file(upload)
    except (WorkbookError, mac_apps_import.ImportError_) as e:
        return import_page(error=str(e), status=400)
    finally:
        os.remove(upload)
    if not parsed["rows"]:
        return import_page(error="The sheet has an app-name column but no apps under it.", status=400)
    with open(os.path.join(IMPORT_DIR, f"{token}.json"), "w") as out:
        json.dump({"source": f.filename, **parsed}, out)
    steps, counts = mac_apps_import.plan(parsed["rows"])
    return render_template("mac_apps/import_preview.html", token=token, source=f.filename, parsed=parsed,
                           steps=steps, counts=counts)


@bp.post("/import/<token>")
def import_apply(token):
    path = os.path.join(IMPORT_DIR, f"{token}.json")
    if not TOKEN_RE.match(token) or not os.path.exists(path):
        return import_page(error="That preview has expired. Upload the file again.", status=400)
    with open(path) as f:
        pending = json.load(f)
    counts = mac_apps_import.apply(pending["rows"], pending["source"])
    os.remove(path)
    flash(f"Imported {pending['source']}: {counts['new']} new app{'s' * (counts['new'] != 1)}, "
          f"{counts['update']} updated, {counts['versions']} version{'s' * (counts['versions'] != 1)} added.")
    return redirect(url_for(".index"))
