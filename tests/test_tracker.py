"""Maestro > Alternative Tracker: admin-only page with sample-set uploads."""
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
    for e in tracker.list_examples():
        tracker.delete_example(e["id"])
    for r in tracker.list_runs(100):
        tracker.delete_run(r["id"])


def test_tracker_needs_admin(client):
    r = client.get("/automations/maestro/tracker")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    client.post("/automations/maestro/tracker/examples", data={})
    assert not tracker.list_examples()


def test_maestro_links_to_tracker(admin):
    page = admin.get("/automations/maestro").data.decode()
    assert 'href="/automations/maestro/tracker"' in page
    page = admin.get("/automations/maestro/tracker").data.decode()
    for label in ("Wave Tracker", "Shipping Sheet", "Credentials Roster", "Upload and generate", "Samples"):
        assert label in page


def test_upload_download_delete_sample(admin):
    r = admin.post("/automations/maestro/tracker/examples", data={
        "wave": (io.BytesIO(b"CIM,Wave\n1,W1\n"), "Wave Tracker.csv"),
        "shipping": (io.BytesIO(b"CIM,Kit\n1,K1\n"), "Shipping Sheet.csv"),
        "notes": "Week 51",
    }, content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "Sample uploaded: Wave Tracker, Shipping Sheet." in page and "Week 51" in page
    [e] = tracker.list_examples()
    assert set(e["files"]) == {"wave", "shipping"}
    r = admin.get(f"/automations/maestro/tracker/examples/{e['id']}/shipping/download")
    assert r.data == b"CIM,Kit\n1,K1\n" and "Shipping Sheet.csv" in r.headers["Content-Disposition"]
    assert admin.get(f"/automations/maestro/tracker/examples/{e['id']}/tracker/download").status_code == 404
    r = admin.post(f"/automations/maestro/tracker/examples/{e['id']}/delete", follow_redirects=True)
    assert "Sample deleted." in r.data.decode()
    assert not tracker.list_examples()


def test_reads_first_version_single_file_examples(admin):
    path = os.path.join(tracker.EXAMPLES_DIR, "20261221-183538-253b22")
    os.makedirs(path)
    open(os.path.join(path, "example.xlsx"), "wb").write(b"x")
    json.dump({"id": "20261221-183538-253b22", "uploaded_at": "2026-12-21T18:35:38",
               "filename": "Alternative Tracker (1).xlsx", "stored": "example.xlsx", "size": 1, "notes": ""},
              open(os.path.join(path, "example.json"), "w"))
    page = admin.get("/automations/maestro/tracker").data.decode()
    assert "Alternative Tracker (1).xlsx" in page
    r = admin.get("/automations/maestro/tracker/examples/20261221-183538-253b22/tracker/download")
    assert r.data == b"x"


def test_rejects_bad_type_and_no_files(admin):
    r = admin.post("/automations/maestro/tracker/examples", data={
        "wave": (io.BytesIO(b"x"), "wave.csv"),
        "shipping": (io.BytesIO(b"x"), "run.exe")}, content_type="multipart/form-data", follow_redirects=True)
    assert "Shipping Sheet: use an Excel" in r.data.decode()
    r = admin.post("/automations/maestro/tracker/examples", data={}, follow_redirects=True)
    assert "Choose at least one file" in r.data.decode()
    assert not tracker.list_examples()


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
    assert summary.startswith("4 people. 1 Wave Tracker kit not assigned")
    assert "1 kit not found in the Wave Tracker (CIM 10000004)" in summary
    assert "1 not in the Credentials Roster (CIM 10000004)" in summary
    ws = openpyxl.load_workbook(out).active
    assert ws.title == "Alternative Tracker"
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    assert rows[0] == tracker.HEADERS
    assert rows[1:] == [
        ["4665 | SNA1", "SNA1", "4665", 10000001, "Ann Bell", "ann@example.com", "ann.bell", "pw-a1", "ann.bell@ac.example.com", "o-a1", "Pending"],
        ["7001 | SNC3", "SNC3", "7001", 10000002, "Cy Moe", "cy@example.com", "cy.moe", "pw-c1", "cy.moe@ac.example.com", "o-c1", "Pending"],
        [None, None, "9999", 10000004, "Lost Kit", "lost@example.com", None, None, None, None, "Pending"],
        ["4694 | SNB2", "SNB2", "4694", 10000003, "Zed Young", "zed@example.com", "zed.young", "pw-z1", "zed.young@ac.example.com", "o-z1", "Pending"],
    ]
    [dv] = ws.data_validations.dataValidation
    assert dv.formula1 == '"Pending,Done"' and str(dv.sqref) == "K2:K5"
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
    with pytest.raises(tracker.TrackerError, match="no one has both"):
        tracker.build_tracker(w, _write(tmp_path, "s2.csv", [["CIM", "Kit #"], ["1", ""]]), c, str(tmp_path / "o.xlsx"))
    with pytest.raises(tracker.TrackerError, match="Wave Tracker"):
        tracker.build_tracker(c, _write(tmp_path, "s3.csv", SHIPPING), c, str(tmp_path / "o.xlsx"))


def test_run_page_generate_download_delete(admin):
    r = admin.post("/automations/maestro/tracker/run", data={
        "wave": (csv_file(WAVE), "Wave.csv"), "shipping": (csv_file(SHIPPING), "Ship.csv"),
        "credentials": (csv_file(CREDS), "Creds.csv")}, content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "Alternative Tracker ready. 4 people." in page and "Check:" in page
    [run] = tracker.list_runs()
    r = admin.get(f"/automations/maestro/tracker/runs/{run['id']}/output")
    assert r.status_code == 200 and run["output"] in r.headers["Content-Disposition"]
    assert admin.get(f"/automations/maestro/tracker/runs/{run['id']}/shipping").data.startswith(b"Status,CIM")
    assert admin.get(f"/automations/maestro/tracker/runs/{run['id']}/nope").status_code == 404
    r = admin.post(f"/automations/maestro/tracker/runs/{run['id']}/delete", follow_redirects=True)
    assert "Run deleted." in r.data.decode() and not tracker.list_runs()


def test_run_needs_all_three_files(admin, client):
    r = admin.post("/automations/maestro/tracker/run", data={
        "wave": (csv_file(WAVE), "Wave.csv")}, content_type="multipart/form-data", follow_redirects=True)
    assert "Choose the Wave Tracker, the Shipping Sheet and the Credentials Roster" in r.data.decode()
    assert not tracker.list_runs()
    assert admin.get("/automations/maestro/tracker?run=20990101-000000-abcdef").status_code == 404
