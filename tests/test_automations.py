"""Automations > Maestro: admin-only, reads both rosters, keeps each run."""
import io
import os

import openpyxl
import pytest

import app as app_module
import automations


def xlsx(rows):
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def admin(client):
    with client.session_transaction() as s:
        s["is_admin"] = True
    return client


def test_pages_need_admin(client):
    for url in ("/automations/", "/automations/maestro"):
        r = client.get(url)
        assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_home_tile_not_top_menu(admin):
    page = admin.get("/").data.decode()
    assert 'class="home-tile" href="/automations/"' in page
    assert '<a href="/automations/" class=' not in page  # no top-bar link
    assert "/automations/" not in admin.get("/tests").data.decode()
    assert b"Maestro" in admin.get("/automations/").data


TRAINING = [
    ["Trainer", "Training Supervisor", "CIM", "Rehire (Yes or No)", "First Name", "Last Name", "Email", "Status"],
    ["Zoe Park", "Sup", 103.0, "No", "Cy", "Moe", "cy@gmail.com", "Ready"],
    ["Al Bee", "Sup", 102.0, "No", "Bo", "Lu", "bo@gmail.com", "Pending"],
    ["Al Bee", "Sup", 101.0, "No", "Ana", "Diaz", "ana.personal@example.org", "Ready"],
] + [["Al Bee", "Sup", 200.0 + i, "No", f"F{i}", f"L{i}", "", "Ready"] for i in range(10)]
CREDENTIALS = [
    ["CIM", "First", "Last", "Fullname", "ADusername", "AD Password", "O365 email"],
    [100.0, "Not", "Training", "", "", "", "not.training@ac.example.com"],
    [101.0, "Ana", "Diaz", "", "", "", "ana.diaz@ac.example.com"],
    ["102", "Bo", "Lu", "", "", "", "bo.lu@ac.example.com"],
    [103.0, "Cy", "Moe", "", "", "", "cy.moe@ac.example.com"],
] + [[200.0 + i, "", "", "", "", "", f"p{i}@ac.example.com"] for i in range(9)]  # CIM 209 has none


def run_maestro(admin, training=TRAINING, credentials=CREDENTIALS):
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (xlsx(training), "Training Roster.xlsx"),
        "credentials": (xlsx(credentials), "Credentials.xlsx"),
    })
    assert r.status_code == 302
    return r.headers["Location"].split("run=")[1]


def test_generates_onboarding_file(admin):
    run_id = run_maestro(admin)
    page = admin.get(f"/automations/maestro?run={run_id}").data.decode()
    assert "Onboarding file ready. 13 people, 2 trainers, 3 trainer sheets." in page
    assert "1 without an O365 email" in page and "CIM 209" in page
    out = admin.get(f"/automations/maestro/{run_id}/output")
    wb = openpyxl.load_workbook(io.BytesIO(out.data))
    assert wb.sheetnames == ["Master", "Al Bee 1 of 2", "Al Bee 2 of 2", "Zoe Park 1 of 1"]
    master = list(wb["Master"].iter_rows(values_only=True))
    assert master[0] == ("Trainer", "CIM", "First Name", "Last Name", "O365 email")
    # grouped by trainer A-Z, CIM ascending; Pending people included
    assert master[1] == ("Al Bee", 101, "Ana", "Diaz", "ana.diaz@ac.example.com")
    assert master[2] == ("Al Bee", 102, "Bo", "Lu", "bo.lu@ac.example.com")
    assert master[-1] == ("Zoe Park", 103, "Cy", "Moe", "cy.moe@ac.example.com")
    assert 100 not in [r[1] for r in master]  # only on the Credentials Roster
    first = list(wb["Al Bee 1 of 2"].iter_rows(values_only=True))
    assert first[0][4] == "Email" and len(first) == 11
    assert first[1] == (None, "Diaz", "Ana", None, "ana.diaz@ac.example.com", None, 101, None)
    second = list(wb["Al Bee 2 of 2"].iter_rows(values_only=True))
    assert len(second) == 3 and second[-1][6] == 209 and second[-1][4] is None
    assert admin.get(f"/automations/maestro/{run_id}/training").status_code == 200
    assert admin.post(f"/automations/maestro/{run_id}/delete").status_code == 302
    assert not os.path.exists(os.path.join(automations.RUNS_DIR, run_id))


def test_missing_column_is_explained(admin):
    run_id = run_maestro(admin, credentials=[["CIM", "Email"], [101, "x@y.com"]])
    page = admin.get(f"/automations/maestro?run={run_id}").data.decode()
    assert "Credentials Roster: couldn&#39;t find a header row" in page and "O365 email" in page


def test_missing_or_wrong_file_is_refused(admin):
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (io.BytesIO(b"x"), "notes.pdf"),
        "credentials": (io.BytesIO(b"a,b\n"), "c.csv"),
    }, follow_redirects=True)
    assert b"Training Roster: use an Excel" in r.data


def test_corrupt_workbook_reports_error(admin):
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (io.BytesIO(b"not really excel"), "t.xlsx"),
        "credentials": (io.BytesIO(b"a,b\n"), "c.csv"),
    }, follow_redirects=True)
    assert b"Could not read the file" in r.data


def test_bad_run_id_is_404(admin):
    assert admin.get("/automations/maestro/../../etc/output").status_code == 404
    assert admin.get("/automations/maestro?run=nope").status_code == 404


def test_one_roster_alone_is_refused_and_nothing_saved(admin):
    before = len(os.listdir(automations.RUNS_DIR)) if os.path.isdir(automations.RUNS_DIR) else 0
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (xlsx([["Name"]]), "t.xlsx"),
    }, follow_redirects=True)
    assert b"Choose the Credentials Roster file too" in r.data
    after = len(os.listdir(automations.RUNS_DIR)) if os.path.isdir(automations.RUNS_DIR) else 0
    assert after == before


def test_no_previews_or_reference_upload(admin):
    run_id = run_maestro(admin)
    page = admin.get(f"/automations/maestro?run={run_id}").data.decode()
    assert "<th>Training Supervisor</th>" not in page  # no roster preview tables
    assert "Reference Onboarding file" not in page and 'name="reference"' not in page
    assert admin.get("/automations/maestro/reference/download").status_code == 404


def styled_xlsx(rows, styles):
    """styles: {(excel_row, col_letter): openpyxl style kwargs}"""
    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    for (row, col), st in styles.items():
        cell = ws[f"{col}{row}"]
        if "fill" in st:
            cell.fill = PatternFill("solid", fgColor=st["fill"])
        if "font" in st:
            cell.font = Font(color=st["font"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def test_red_marks_dashes_and_any_order(admin):
    header = ["Trainer", "CIM", "First Name", "Last Name", "Day 3 Notes"]
    rows = [header,
            ["Al Bee", 5, "Mary-Jane", "Smith–Lopez", ""],   # row 2: kept, dashes
            ["Al Bee", 1, "Red", "Row", ""],                 # row 3: whole row red fill
            ["Al Bee", 4, "Red", "Font", ""],                # row 4: red font on last name
            ["Al Bee", 3, "Light", "Red", ""],               # row 5: Excel light red highlight
            ["Al Bee", 2, "Notes", "Only", "Absent"],        # row 6: red note only -> kept
            ["Al Bee", 6, "Orange", "Fill", ""]]             # row 7: orange -> kept
    styles = {(3, c): {"fill": "FFFF0000"} for c in "ABCDE"}
    styles[(4, "D")] = {"font": "FFC00000"}
    styles[(5, "C")] = {"fill": "FFFFC7CE"}
    styles[(6, "E")] = {"fill": "FFFF0000"}
    styles[(7, "C")] = {"fill": "FFFFC000"}
    creds = [["O365 email", "CIM"]] + [[f"p{c}@ac.example.com", c] for c in (6, 2, 5, 4, 3, 1)]
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (styled_xlsx(rows, styles), "t.xlsx"),
        "credentials": (xlsx(creds), "c.xlsx"),
    })
    run_id = r.headers["Location"].split("run=")[1]
    page = admin.get(f"/automations/maestro?run={run_id}").data.decode()
    assert "3 people" in page and "Left out 3 marked in red (CIM 1, 4, 3)" in page
    wb = openpyxl.load_workbook(io.BytesIO(admin.get(f"/automations/maestro/{run_id}/output").data))
    master = list(wb["Master"].iter_rows(min_row=2, values_only=True))
    assert master == [("Al Bee", 2, "Notes", "Only", "p2@ac.example.com"),
                      ("Al Bee", 5, "Mary Jane", "Smith Lopez", "p5@ac.example.com"),
                      ("Al Bee", 6, "Orange", "Fill", "p6@ac.example.com")]


@pytest.mark.parametrize("hex6, red", [
    ("FF0000", True), ("C00000", True), ("FFC7CE", True), ("9C0006", True),
    ("FFC000", False), ("ED7D31", False), ("FFFFFF", False), ("000000", False),
    ("808080", False), ("4472C4", False), ("FFFF00", False),
])
def test_is_red(hex6, red):
    from automations import maestro
    assert maestro.is_red(hex6) is red


def test_class_csvs_zip(admin):
    import csv
    import zipfile
    run_id = run_maestro(admin)
    page = admin.get(f"/automations/maestro?run={run_id}").data.decode()
    assert "Download class CSVs (ZIP)" in page
    r = admin.get(f"/automations/maestro/{run_id}/classes")
    assert r.status_code == 200 and r.mimetype == "application/zip"
    assert "_classes.zip" in r.headers["Content-Disposition"]
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    assert zf.namelist() == ["Al Bee 1 of 2.csv", "Al Bee 2 of 2.csv", "Zoe Park 1 of 1.csv"]
    raw = zf.read("Al Bee 1 of 2.csv")
    assert not raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8"))))
    assert rows[0] == ["DSID", "Last Name", "First Name", "Preferred Name", "Email",
                       "Training Class ID (if applicable)", "Employee ID", "Support Email"]
    assert rows[1] == ["", "Diaz", "Ana", "", "ana.diaz@ac.example.com", "", "101", ""]
    assert len(rows) == 11
    last = list(csv.reader(io.StringIO(zf.read("Al Bee 2 of 2.csv").decode())))
    assert len(last) == 3 and last[-1][6] == "209" and last[-1][4] == ""


def test_no_classes_zip_without_output(admin):
    run_id = run_maestro(admin, credentials=[["CIM", "Email"], [101, "x@y.com"]])  # fails
    assert admin.get(f"/automations/maestro/{run_id}/classes").status_code == 404
