"""Maestro > Alternative Tracker: admin-only page with an example upload."""
import it_login  # noqa: E402
import io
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


def test_tracker_needs_admin(client):
    r = client.get("/automations/maestro/tracker")
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]
    r = client.post("/automations/maestro/tracker/examples", data={})
    assert r.status_code in (302, 400)
    assert not tracker.list_examples()


def test_maestro_links_to_tracker(admin):
    page = admin.get("/automations/maestro").data.decode()
    assert 'href="/automations/maestro/tracker"' in page
    page = admin.get("/automations/maestro/tracker").data.decode()
    assert "Upload an example" in page and "Not set up yet" in page


def test_upload_download_delete_example(admin):
    r = admin.post("/automations/maestro/tracker/examples", data={
        "example": (io.BytesIO(b"CIM,Name\n1,Ana\n"), "My Tracker.csv"),
        "notes": "Weekly tracker",
    }, content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "Example uploaded: My Tracker.csv." in page and "Weekly tracker" in page
    assert "Example received" in page
    [e] = tracker.list_examples()
    r = admin.get(f"/automations/maestro/tracker/examples/{e['id']}/download")
    assert r.data == b"CIM,Name\n1,Ana\n" and "My Tracker.csv" in r.headers["Content-Disposition"]
    r = admin.post(f"/automations/maestro/tracker/examples/{e['id']}/delete", follow_redirects=True)
    assert "Example deleted." in r.data.decode()
    assert not tracker.list_examples()
    assert admin.post("/automations/maestro/tracker/examples/../x/delete").status_code == 404


def test_rejects_bad_type_and_missing_file(admin):
    r = admin.post("/automations/maestro/tracker/examples", data={
        "example": (io.BytesIO(b"x"), "run.exe")}, content_type="multipart/form-data", follow_redirects=True)
    assert "Nothing was uploaded" in r.data.decode()
    r = admin.post("/automations/maestro/tracker/examples", data={}, follow_redirects=True)
    assert "Choose the example file" in r.data.decode()
    assert not tracker.list_examples()
