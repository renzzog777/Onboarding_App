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


def test_run_reads_both_files(admin):
    r = admin.post("/automations/maestro/run", content_type="multipart/form-data", data={
        "training": (xlsx([["Name", "Course"], ["Ana", "Intro"], ["Bo", "Intro"]]), "Training Roster.xlsx"),
        "credentials": (io.BytesIO(b"Name,User\nAna,ana1\n"), "creds.csv"),
    })
    assert r.status_code == 302
    page = admin.get(r.headers["Location"]).data.decode()
    assert "Training Roster.xlsx" in page and "creds.csv" in page
    assert "Course" in page and "2 rows" in page and "ana1" in page
    run_id = r.headers["Location"].split("run=")[1]
    assert admin.get(f"/automations/maestro/{run_id}/training").status_code == 200
    assert admin.post(f"/automations/maestro/{run_id}/delete").status_code == 302
    assert not os.path.exists(os.path.join(automations.RUNS_DIR, run_id))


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
