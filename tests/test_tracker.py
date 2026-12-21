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


def test_tracker_needs_admin(client):
    r = client.get("/automations/maestro/tracker")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    client.post("/automations/maestro/tracker/examples", data={})
    assert not tracker.list_examples()


def test_maestro_links_to_tracker(admin):
    page = admin.get("/automations/maestro").data.decode()
    assert 'href="/automations/maestro/tracker"' in page
    page = admin.get("/automations/maestro/tracker").data.decode()
    for label in ("Wave Tracker", "Shipping Sheet", "Credentials Roster", "Upload a sample", "Not set up yet"):
        assert label in page


def test_upload_download_delete_sample(admin):
    r = admin.post("/automations/maestro/tracker/examples", data={
        "wave": (io.BytesIO(b"CIM,Wave\n1,W1\n"), "Wave Tracker.csv"),
        "shipping": (io.BytesIO(b"CIM,Kit\n1,K1\n"), "Shipping Sheet.csv"),
        "notes": "Week 51",
    }, content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "Sample uploaded: Wave Tracker, Shipping Sheet." in page and "Week 51" in page
    assert "Sample received" in page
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
