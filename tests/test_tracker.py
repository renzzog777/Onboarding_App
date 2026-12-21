"""Automations > Alternative Tracker: admin-only generator page."""
import it_login  # noqa: E402
import io
import json
import os

import pytest

import app as app_module
from automations import tracker


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def admin(client):
    with client.session_transaction() as s:
        it_login.login_it(s)
    return client


@pytest.fixture(autouse=True)
def clean():
    yield
    for r in tracker.list_runs(100):
        tracker.delete_run(r["id"])


def test_tracker_needs_admin(client):
    r = client.get("/automations/tracker")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    client.post("/automations/tracker/run", data={})
    assert not tracker.list_runs()


def test_tracker_is_its_own_automation(admin):
    hub = admin.get("/automations/").data.decode()
    assert 'class="home-tile" href="/automations/tracker"' in hub
    maestro = admin.get("/automations/maestro").data.decode()
    assert "/automations/tracker" not in maestro and "subnav" not in maestro
    r = admin.get("/automations/maestro/tracker")  # old address
    assert r.status_code == 301 and r.headers["Location"].endswith("/automations/tracker")
    assert admin.get("/automations/maestro/tracker/runs/x/output").status_code == 301
    page = admin.get("/automations/tracker").data.decode()
    for label in ("Wave Tracker", "Shipping Sheet", "Credentials Roster", "Upload and generate"):
        assert label in page
    assert "Samples" not in page and "sample" not in page.lower()
    assert admin.post("/automations/tracker/examples").status_code in (404, 405)
    assert "Maestro" not in page.split("</header>")[1].split("Check whether")[0]


# ---------- generator ----------

import csv as _csv

import openpyxl


def csv_file(rows):
    buf = io.StringIO()
    _csv.writer(buf).writerows(rows)
    return io.BytesIO(buf.getvalue().encode("utf-8"))


WAVE = [
    ["11-11-2026 CAN Wave(iMac)"] + [""] * 9,
    ["Shipped 11/4/26", "Bar Code Split", "Bar Code S/N", "Jamf Cleared?", "",
     "Shipped ", "Bar Code Split", "Bar Code S/N", "Jamf Cleared?", ""],
    ["4665 | SNA1", "4665", "SNA1", "", "", "7001 | SNC3", "7001", "SNC3", "", ""],
    ["4694 | SNB2", "4694", "SNB2", "", "", "", "", "", "", ""],
    ["5000 | SNZ9", "5000", "SNZ9", "", "", "", "", "", "", ""],
]
SHIPPING = [
    ["Status", "CIM", "First name", "Last name", "Full Name", "Email", "Kit #", "Total Shipped: 3"],
    ["Ready", "10000003", "Zed", "Young", "Zed Young", "zed@example.com", "4694", ""],
    ["Ready", "10000001", "Ann", "Bell", "Ann Bell", "ann@example.com", "4665", ""],
    ["Ready", "10000002", "Cy", "Moe", "Cy Moe", "cy@example.com", "7001", ""],
    ["", "10000009", "No", "Kit", "No Kit", "nokit@example.com", "", ""],
    ["Ready", "10000004", "Lost", "Kit", "Lost Kit", "lost@example.com", "9999", ""],
    ["", "", "", "", "", "", "", ""],
]
CREDS = [
    ["CIM", "Fname", "Lname", "NT", "NT password", "Google account", "Google password",
     "O365 Email", "O365 password", "Personal email", "Result", "Error Message"],
    ["10000001", "Ann", "Bell", "ann.bell", "pw-a1", "", "", "ann.bell@ac.example.com", "o-a1", "ann@example.com", "Sent", ""],
    ["10000002", "Cy", "Moe", "cy.moe", "pw-c1", "", "", "cy.moe@ac.example.com", "o-c1", "cy@example.com", "Sent", ""],
    ["10000003", "Zed", "Young", "zed.young", "pw-z1", "", "", "zed.young@ac.example.com", "o-z1", "zed@example.com", "Sent", ""],
]


def _write(tmp_path, name, rows):
    path = tmp_path / name
    path.write_bytes(csv_file(rows).getvalue())
    return str(path)


def test_build_tracker(tmp_path):
    out = tmp_path / "out.xlsx"
    summary = tracker.build_tracker(_write(tmp_path, "w.csv", WAVE), _write(tmp_path, "s.csv", SHIPPING),
                                    _write(tmp_path, "c.csv", CREDS), str(out))
    assert summary.startswith("5 people. 1 Wave Tracker kit not assigned")
    assert "1 without a Kit # on the Shipping Sheet (CIM 10000009): kit columns left blank" in summary
    assert "1 kit not found in the Wave Tracker (CIM 10000004)" in summary
    assert "2 not in the Credentials Roster (CIM 10000009, 10000004)" in summary
    ws = openpyxl.load_workbook(out).active
    assert ws.title == "Alternative Tracker"
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    assert rows[0] == tracker.HEADERS
    assert rows[1:] == [
        ["4665 | SNA1", "SNA1", "4665", 10000001, "Ann Bell", "ann@example.com", "ann.bell", "pw-a1", "ann.bell@ac.example.com", "o-a1", "Pending"],
        ["7001 | SNC3", "SNC3", "7001", 10000002, "Cy Moe", "cy@example.com", "cy.moe", "pw-c1", "cy.moe@ac.example.com", "o-c1", "Pending"],
        [None, None, "9999", 10000004, "Lost Kit", "lost@example.com", None, None, None, None, "Pending"],
        [None, None, None, 10000009, "No Kit", "nokit@example.com", None, None, None, None, "Pending"],
        ["4694 | SNB2", "SNB2", "4694", 10000003, "Zed Young", "zed@example.com", "zed.young", "pw-z1", "zed.young@ac.example.com", "o-z1", "Pending"],
    ]
    [dv] = ws.data_validations.dataValidation
    assert dv.formula1 == '"Pending,Done"' and str(dv.sqref) == "K2:K6"
    assert ws["B1"].font.b and ws["B1"].fill.fgColor.rgb == "FFB7B7B7"
    assert not ws["A1"].font.b and ws["A1"].fill.fgColor.rgb == "FFB7B7B7"
    assert {(c.font.name, c.font.sz) for r in ws.iter_rows() for c in r} == {("Arial", 10)}


def test_build_tracker_reads_excel_and_maestro_style_credentials(tmp_path):
    def save(name, rows):
        wb = openpyxl.Workbook()
        for r in rows:
            wb.active.append(r)
        wb.save(tmp_path / name)
        return str(tmp_path / name)
    creds = [["CIM", "First", "Last", "Fullname", "ADusername", "AD Password", "O365 email", "O365 Password"],
             [10000001.0, "Ann", "Bell", "", "ann.bell", "pw", "ann.bell@ac.example.com", "o"]]
    wave = [WAVE[1][:4], [4665.0, "", "", ""]]  # combined cell only filled
    wave[1][0] = "4665 | SNA1"
    ship = [["CIM", "Full Name", "Email", "Kit #"], [10000001.0, "Ann Bell", "ann@example.com", 4665.0]]
    out = tmp_path / "o.xlsx"
    assert tracker.build_tracker(save("w.xlsx", wave), save("s.xlsx", ship), save("c.xlsx", creds), str(out)) == "1 people."
    row = [c.value for c in openpyxl.load_workbook(out).active[2]]
    assert row[:4] == ["4665 | SNA1", "SNA1", "4665", 10000001] and row[6] == "ann.bell"


def test_build_tracker_errors(tmp_path):
    w, c = _write(tmp_path, "w.csv", WAVE), _write(tmp_path, "c.csv", CREDS)
    with pytest.raises(tracker.TrackerError, match="Shipping Sheet: couldn't find"):
        tracker.build_tracker(w, _write(tmp_path, "s.csv", [["CIM", "Name"], ["1", "A"]]), c, str(tmp_path / "o.xlsx"))
    with pytest.raises(tracker.TrackerError, match="no one with a CIM"):
        tracker.build_tracker(w, _write(tmp_path, "s2.csv", [["CIM", "Kit #", "Name"], ["", "", "Nobody"]]), c, str(tmp_path / "o.xlsx"))
    with pytest.raises(tracker.TrackerError, match="Wave Tracker"):
        tracker.build_tracker(c, _write(tmp_path, "s3.csv", SHIPPING), c, str(tmp_path / "o.xlsx"))


def test_run_page_generate_download_delete(admin):
    r = admin.post("/automations/tracker/run", data={
        "wave": (csv_file(WAVE), "Wave.csv"), "shipping": (csv_file(SHIPPING), "Ship.csv"),
        "credentials": (csv_file(CREDS), "Creds.csv")}, content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "Alternative Tracker ready. 5 people." in page and "Check:" in page
    [run] = tracker.list_runs()
    r = admin.get(f"/automations/tracker/runs/{run['id']}/output")
    assert r.status_code == 200 and run["output"] in r.headers["Content-Disposition"]
    assert admin.get(f"/automations/tracker/runs/{run['id']}/shipping").data.startswith(b"Status,CIM")
    assert admin.get(f"/automations/tracker/runs/{run['id']}/nope").status_code == 404
    r = admin.post(f"/automations/tracker/runs/{run['id']}/delete", follow_redirects=True)
    assert "Run deleted." in r.data.decode() and not tracker.list_runs()


def test_run_needs_all_three_files(admin, client):
    r = admin.post("/automations/tracker/run", data={
        "wave": (csv_file(WAVE), "Wave.csv")}, content_type="multipart/form-data", follow_redirects=True)
    assert "Choose the Wave Tracker, the Shipping Sheet and the Credentials Roster" in r.data.decode()
    assert not tracker.list_runs()
    assert admin.get("/automations/tracker?run=20990101-000000-abcdef").status_code == 404
