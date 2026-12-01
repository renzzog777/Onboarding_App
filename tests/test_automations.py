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
    assert wb.sheetnames == ["Master", "Al Bee 15", "Al Bee 25", "Zoe Park 15"]
    master = list(wb["Master"].iter_rows(values_only=True))
    assert master[0] == ("Trainer", "CIM", "First Name", "Last Name", "O365 email")
    # grouped by trainer A-Z, CIM ascending; Pending people included
    assert master[1] == ("Al Bee", 101, "Ana", "Diaz", "ana.diaz@ac.example.com")
    assert master[2] == ("Al Bee", 102, "Bo", "Lu", "bo.lu@ac.example.com")
    assert master[-1] == ("Zoe Park", 103, "Cy", "Moe", "cy.moe@ac.example.com")
    assert 100 not in [r[1] for r in master]  # only on the Credentials Roster
    first = list(wb["Al Bee 15"].iter_rows(values_only=True))
    assert first[0][4] == "Email" and len(first) == 11
    assert first[1] == (None, "Diaz", "Ana", None, "ana.diaz@ac.example.com", None, 101, None)
    second = list(wb["Al Bee 25"].iter_rows(values_only=True))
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


def test_reference_file_upload_and_replace(admin):
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "reference": (xlsx([["Name", "Username", "Course"], ["Ana", "ana1", "Intro"]]), "Onboarding Nov.xlsx"),
    })
    assert r.status_code == 302
    page = admin.get("/automations/maestro").data.decode()
    assert "Onboarding Nov.xlsx" in page and "Username" in page and "already uploaded" in page
    admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "reference": (io.BytesIO(b"Name\nBo\n"), "Onboarding Dec.csv"),
    })
    page = admin.get("/automations/maestro").data.decode()
    assert "Onboarding Dec.csv" in page and "Onboarding Nov.xlsx" not in page
    d = admin.get("/automations/maestro/reference/download")
    assert d.status_code == 200 and d.data == b"Name\nBo\n"


def test_one_form_uploads_rosters_and_reference_together(admin):
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (xlsx([["Name"], ["Ana"]]), "t.xlsx"),
        "credentials": (io.BytesIO(b"Name,User\nAna,a1\n"), "c.csv"),
        "reference": (xlsx([["Trainer", "CIM"], ["Devon", 1]]), "Onboarding ref.xlsx"),
    })
    assert "run=" in r.headers["Location"]
    page = admin.get(r.headers["Location"]).data.decode()
    assert "Reference Onboarding file uploaded." in page
    assert "t.xlsx" in page and "Onboarding ref.xlsx" in page


def test_one_roster_alone_is_refused_and_nothing_saved(admin):
    before = automations._load_reference()
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (xlsx([["Name"]]), "t.xlsx"),
        "reference": (xlsx([["X"]]), "should-not-save.xlsx"),
    }, follow_redirects=True)
    assert b"Choose the Credentials Roster file too" in r.data
    assert automations._load_reference() == before
