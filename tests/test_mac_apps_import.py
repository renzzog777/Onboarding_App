"""Apps Version Control: Excel import (upload -> preview -> confirm)."""
import it_login  # noqa: E402
import io
import os
from datetime import datetime

import openpyxl
import pytest

import app as app_module
import database as db
import mac_apps
import mac_apps_import


@pytest.fixture(autouse=True)
def clean():
    with db.get_conn() as conn:
        conn.execute("DELETE FROM mac_app_log")
        conn.execute("DELETE FROM mac_apps")
    yield


@pytest.fixture
def it():
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        it_login.login_it(s)
    return c


def xlsx(rows, title_rows=()):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in title_rows:
        ws.append(r)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


SHEET = xlsx([
    ["Application", "Publisher", "Current version", "Deployed via", "Status", "Deployed on", "Comments", "Deployed by"],
    ["Google Chrome", "Google", "130.0", "Patch Management", "Deprecated", datetime(2026, 10, 1), "auto-update", "Ana"],
    ["Google Chrome", "", "131.0.6778", "", "Production", "15/11/2026", "", "Ana"],
    ["Zoom", "Zoom", 6.2, "self-service", "pilot", "03/04/2026", "", "Ana"],
    [None, None, None, None, None, None, None, None],
    ["", "Nobody", "1.0", "", "", "", "", ""],
    ["Slack", "", "", "Carrier pigeon", "", "", "", ""],
], title_rows=[["IT apps list"], []])


def preview(it, data, name="apps.xlsx"):
    return it.post("/it/apps/import", data={"file": (io.BytesIO(data), name)}, content_type="multipart/form-data")


def token_of(page):
    return page.split('action="/it/apps/import/')[1].split('"')[0]


def versions(name):
    with db.get_conn() as conn:
        return {r["version"]: (r["status"], r["deployed_date"], r["retired_date"]) for r in conn.execute(
            "SELECT v.* FROM mac_app_versions v JOIN mac_apps a ON a.id = v.app_id WHERE a.name = ?", (name,))}


def test_needs_login():
    c = app_module.app.test_client()
    for url in ("/it/apps/import", "/it/apps/import/template.xlsx"):
        assert "/admin/login" in c.get(url).headers["Location"]


def test_preview_saves_nothing_then_import(it):
    r = preview(it, SHEET)
    page = r.data.decode()
    assert r.status_code == 200 and "Nothing has been saved yet" in page
    assert "Skipped row 8: no app name" in page
    assert "version 6.2 is stored as a number" in page
    assert "“03/04/2026” could be day/month or month/day" in page
    assert "unknown deployment “Carrier pigeon”, added to the notes" in page
    assert "Import 3 apps" in page
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mac_apps").fetchone()[0] == 0

    r = it.post(f"/it/apps/import/{token_of(page)}")
    assert r.status_code == 302
    assert versions("Google Chrome") == {
        "130.0": ("Deprecated", "2026-10-01", "2026-11-15"),       # history built from the rows
        "131.0.6778": ("Deployed", "2026-11-15", ""),
    }
    assert versions("Zoom") == {"6.2": ("Testing", "", "")}
    with db.get_conn() as conn:
        apps = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM mac_apps")}
    assert apps["Google Chrome"]["deployment"] == "Patch Management" and apps["Google Chrome"]["notes"] == "auto-update"
    assert apps["Zoom"]["deployment"] == "Self Service"
    assert apps["Slack"]["deployment"] == "" and apps["Slack"]["notes"] == "Deployment: Carrier pigeon"
    assert "Imported apps.xlsx: 3 new apps, 0 updated, 3 versions added." in it.get("/it/apps").data.decode()
    assert "imported from apps.xlsx" in it.get("/it/apps/log").data.decode()
    # the same preview can't be applied twice
    assert it.post(f"/it/apps/import/{token_of(page)}").status_code == 400


def test_existing_apps_are_updated_never_erased(it):
    it.post("/it/apps", data={"name": "Zoom", "vendor": "Zoom Video", "category": "", "deployment": "Jamf policy",
                              "notes": "keep me", "first_version": "6.1", "first_status": "Deployed",
                              "first_deployed_by": "Ana"})
    data = xlsx([["App name", "Vendor", "Category", "Version", "Status", "Notes", "Deployment", "Deployed by"],
                 ["zoom", "", "Communication", "6.1", "Deployed", "other notes", "", "Ana"],
                 ["ZOOM", "", "", "6.3", "", "", "", "Ana"]])
    page = preview(it, data).data.decode()
    assert "1</b><span>apps updated" in page and "6.1 already listed" in page
    assert "the app already has notes; they were kept" in page
    it.post(f"/it/apps/import/{token_of(page)}")
    with db.get_conn() as conn:
        z = conn.execute("SELECT * FROM mac_apps").fetchone()
    assert (z["name"], z["vendor"], z["category"], z["deployment"], z["notes"]) == \
        ("Zoom", "Zoom Video", "Communication", "Jamf policy", "keep me")
    v = versions("Zoom")
    assert v["6.3"][0] == "Deployed" and v["6.1"][0] == "Deprecated"

    page = preview(it, data).data.decode()
    assert "Everything in this file is already in Apps Version Control" in page


def test_csv_and_bad_files(it):
    csv = "Name,Version,Release date,Deployed by\nFirefox,133.0,2026-11-26,Ana\n".encode()
    page = preview(it, csv, "apps.csv").data.decode()
    it.post(f"/it/apps/import/{token_of(page)}")
    with db.get_conn() as conn:
        assert conn.execute("SELECT release_date FROM mac_app_versions").fetchone()[0] == "2026-11-26"

    assert "No column with the app names" in preview(it, xlsx([["Foo", "Bar"], ["a", "b"]])).data.decode()
    assert preview(it, b"%PDF", "apps.pdf").status_code == 400
    assert "Could not read the file" in preview(it, b"not excel", "apps.xlsx").data.decode()
    assert preview(it, xlsx([["App name"]])).status_code == 400
    assert it.post("/it/apps/import/" + "0" * 32).status_code == 400


def test_template_round_trip(it):
    r = it.get("/it/apps/import/template.xlsx")
    assert r.status_code == 200 and "template.xlsx" in r.headers["Content-Disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    ws = wb["Apps"]
    assert [c.value for c in ws[1]] == mac_apps_import.TEMPLATE_HEADERS
    assert len(ws.data_validations.dataValidation) == 2 and ws["F2"].number_format == "@"
    page = preview(it, r.data, "template.xlsx").data.decode()
    assert "Microsoft Teams" in page and "1</b><span>new apps" in page
    assert not [f for f in os.listdir(mac_apps.IMPORT_DIR) if not f.endswith(".json")]  # uploads not kept


def test_date_and_status_parsing():
    assert mac_apps_import._date("2026-12-31") == ("2026-12-31", None)
    assert mac_apps_import._date("31/12/2026") == ("2026-12-31", None)
    assert mac_apps_import._date("12/31/2026") == ("2026-12-31", None)
    assert mac_apps_import._date("05/05/2026") == ("2026-05-05", None)
    assert mac_apps_import._date("31/02/2026")[0] is None
    assert mac_apps_import.map_status("In Production") == "Deployed"
    assert mac_apps_import.map_status("on hold") == "On hold"
    assert mac_apps_import.map_deployment("VPP") == "App Store (VPP)"
    assert mac_apps_import.map_deployment("Jamf App Installer") == "Jamf App Installers"


def test_deployed_by_column(it):
    data = xlsx([["Application", "Version", "Deployed on", "Installed by"],
                 ["Zoom", "6.2", datetime(2026, 3, 2), "Renzzo"]])
    page = preview(it, data).data.decode()
    assert "by Renzzo" in page
    it.post(f"/it/apps/import/{token_of(page)}")
    with db.get_conn() as conn:
        assert conn.execute("SELECT deployed_by FROM mac_app_versions").fetchone()[0] == "Renzzo"
    assert "Deployed by" in mac_apps_import.TEMPLATE_HEADERS


def test_deployed_by_required_in_import(it):
    data = xlsx([["App name", "Version", "Status", "Deployed on", "Deployed by"],
                 ["Zoom", "6.1", "", "", ""],                 # empty status = Deployed
                 ["Zoom", "6.0", "Deprecated", "2026-01-05", ""],  # has a deployed date
                 ["Slack", "4.4", "Testing", "", ""],         # not deployed: fine
                 ["Teams", "24.1", "Deployed", "", "Ana"]])
    r = preview(it, data)
    assert r.status_code == 400 and "is missing on rows 2, 3. It is required" in r.data.decode()
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mac_apps").fetchone()[0] == 0
