"""SNOW DB: upload the old ticketing system's CSVs, then search them."""
import io
import zipfile

import it_login
import pytest

import app as app_module
import snow_db
import snow_store as store

CSV = '''Number,Opened,Caller,CIM Number,Short description,State,Work notes
INC001,2024-03-01 09:00:00,José Pérez,0012345,VPN disconnects,Closed,"Reset the client
second line, with a comma"
INC002,2024-05-01 09:00:00,"Smith, Anna",67890,Headset has no sound,Closed,Replaced. Reported by 12345
INC003,2023-01-01 09:00:00,Bob Stone,555,<b>Mouse</b> broken,Open,
'''


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(snow_db, "_run_in_background", lambda work, *a: work(*a))
    with store.connect() as conn:
        conn.execute("DELETE FROM tickets")
        conn.execute("DELETE FROM imports")
    app_module.app.config["TESTING"] = True
    c = app_module.app.test_client()
    with c.session_transaction() as s:
        it_login.login_it(s)
    return c


def send(client, *files):
    return client.post("/it/snow-db/upload", data={"file": [
        (io.BytesIO(d.encode() if isinstance(d, str) else d), n) for n, d in files]})


def load(client, *files, **form):
    r = send(client, *files)
    assert r.status_code == 302, r.data.decode()
    url = r.headers["Location"]
    token = url.rsplit("/", 1)[1]
    headers = store.all_headers(snow_db._sources(snow_db._folder(token)))
    r = client.post(url + "/import", data={**store.guess_columns(headers), **form})
    assert r.status_code == 302, r.data.decode()
    return client.get(r.headers["Location"] + "?json=1").get_json()


def numbers(**criteria):
    total, rows = store.search(**criteria)
    assert total == len(rows)
    return [r["number"] for r in rows]


def test_needs_login():
    c = app_module.app.test_client()
    for url in ("/it/snow-db", "/it/snow-db/ticket/1", "/it/snow-db/upload/" + "a" * 32):
        assert "/admin/login" in c.get(url).headers["Location"]
    for url in ("/it/snow-db/upload", "/it/snow-db/imports/1/delete", f"/it/snow-db/upload/{'a' * 32}/import"):
        assert "/admin/login" in c.post(url).headers["Location"]


def test_linked_from_the_it_assistant(client):
    page = client.get("/it/chat").data.decode()
    assert "Open SNOW DB" in page and page.count('href="/it/snow-db"') == 2


def test_search_by_name_cim_and_issue(client):
    assert load(client, ("t.csv", CSV)) == {
        "state": "done", "rows": 3, "added": 3, "updated": 0, "repeated": 0, "extra_cells": 0}
    assert numbers() == ["INC002", "INC001", "INC003"]  # newest first
    assert numbers(advisor="perez jose") == ["INC001"]
    assert numbers(advisor="anna smi") == ["INC002"]
    assert numbers(advisor="vpn") == []
    # the CIM column first (leading zeros don't matter), then tickets that mention it
    assert numbers(cim="12345") == ["INC001", "INC002"]
    assert numbers(cim="0012345", advisor="jose") == ["INC001"]
    assert numbers(cim="1234") == []
    assert numbers(issue="disconnect") == ["INC001"]
    assert numbers(issue="second line") == ["INC001"]
    assert numbers(issue="inc003") == ["INC003"]


@pytest.mark.parametrize("text", ['"', "???", "a OR", "x* NEAR(", "issue:", "'; DROP TABLE tickets", "-"])
def test_any_text_is_a_safe_search(client, text):
    load(client, ("t.csv", CSV))
    for field in store.SEARCHABLE:
        assert client.get("/it/snow-db", query_string={field: text}).status_code == 200
    assert store.ticket_count() == 3


def test_ticket_page_shows_every_column_escaped(client):
    load(client, ("t.csv", CSV))
    ids = {r["number"]: r["id"] for r in store.search()[1]}
    page = client.get(f"/it/snow-db/ticket/{ids['INC001']}?advisor=jose").data.decode()
    assert "second line, with a comma" in page and "Work notes" in page and "advisor=jose" in page
    assert "<b>Mouse</b>" not in client.get(f"/it/snow-db/ticket/{ids['INC003']}").data.decode()
    assert client.get("/it/snow-db/ticket/999999").status_code == 404


def test_columns_page_guesses_and_validates(client):
    url = send(client, ("t.csv", CSV)).headers["Location"]
    page = client.get(url).data.decode()
    for h in ("Caller", "CIM Number", "Short description"):
        assert f'<option value="{h}" selected>' in page
    assert "at least one of" in client.post(url + "/import", data={"number": "Number"}).data.decode()
    assert "chosen twice" in client.post(url + "/import", data={"cim": "Caller", "advisor": "Caller"}).data.decode()
    assert store.ticket_count() == 0
    client.post(url + "/cancel")
    assert client.get(url).status_code == 404


def test_guess_servicenow_field_names_and_split_names():
    g = store.guess_columns(["number", "caller_id", "caller_id.employee_number", "short_description",
                             "description", "opened_at", "state"])
    assert (g["advisor"], g["cim"], g["issue"], g["opened"]) == (
        "caller_id", "caller_id.employee_number", "short_description", "opened_at")
    g = store.guess_columns(["First name", "Last name", "CIM", "Issue"])
    assert (g["advisor"], g["advisor_last"]) == ("First name", "Last name")


def test_upload_again_updates_and_replace_starts_over(client):
    load(client, ("t.csv", CSV))
    s = load(client, ("new.csv", "Number,Caller,Short description\nINC001,Jose Perez,Fixed printer\nINC009,Zed,Other\n"))
    assert (s["added"], s["updated"]) == (1, 1)
    assert numbers(issue="vpn") == [] and numbers(issue="printer") == ["INC001"]
    load(client, ("t.csv", CSV), replace="1")
    assert store.ticket_count() == 3 and len(store.list_imports()) == 1


def test_rows_sharing_a_number_are_all_kept(client):
    text = "Number,Caller,Issue\nINC1,Ann,first\nINC1,Ann,second\nINC1,Ann,first\n,Ann,no number\n"
    s = load(client, ("t.csv", text))
    assert (s["added"], s["repeated"]) == (3, 1)
    assert load(client, ("t.csv", text))["updated"] == 3  # again: no duplicates


def test_delete_an_upload(client):
    load(client, ("t.csv", CSV))
    client.post(f"/it/snow-db/imports/{store.list_imports()[0]['id']}/delete")
    assert store.ticket_count() == 0 and numbers(issue="vpn") == []


def test_encodings_delimiters_and_zip(client):
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as a:
        a.writestr("x/a.csv", "Number;Caller;Issue\nA1;Zoë;semi, colon\n")
        a.writestr("b.csv", "\ufeffNumber\tCaller\tIssue\nA2\tZoë\ttab\n".encode("utf-16-le"))
        a.writestr("__MACOSX/._b.csv", "junk")
    s = load(client, ("all.zip", z.getvalue()), ("c.csv", "Number,Caller,Issue\nA3,Zoë,windows\n".encode("cp1252")))
    assert s["added"] == 3 and sorted(numbers(advisor="zoe")) == ["A1", "A2", "A3"]


@pytest.mark.parametrize("name, data, why", [
    ("t.xlsx", b"x", "Only .csv"), ("t.csv", b"", "is empty"), ("t.csv", b"hello\nworld", "only one column"),
    ("t.csv", b"PK\x03\x04abc", "Excel file"), ("t.zip", b"nope", "readable .zip"),
])
def test_files_that_cant_be_used(client, name, data, why):
    r = send(client, (name, data))
    assert r.status_code == 400 and why in r.data.decode()


def test_failed_import_saves_nothing_and_restart_is_reported(client, monkeypatch):
    load(client, ("t.csv", CSV))
    assert load(client, ("e.csv", "Number,Caller\n"), replace="1")["state"] == "failed"
    assert store.ticket_count() == 3
    monkeypatch.setattr(snow_db, "_run_in_background", lambda work, folder, lock, *a: lock.close())
    assert "restarted" in load(client, ("t.csv", CSV))["error"]


def test_extra_cells_are_kept_and_counted(client):
    assert load(client, ("t.csv", "Number,Caller,Issue\nA1,Ann,no sound, left ear\n"))["extra_cells"] == 1
    assert numbers(issue="left ear") == ["A1"]


def test_dates():
    assert store.to_iso("2024-03-01 09:05:06") == "2024-03-01 09:05:06"
    assert store.to_iso("3/4/2024 1:05 PM") == "2024-03-04 13:05:00"
    assert store.to_iso("3/4/2024", day_first=True) == "2024-04-03 00:00:00"
    assert store.to_iso("13/13/2024") == store.to_iso("yesterday") == ""


def test_too_large(client, monkeypatch):
    monkeypatch.setitem(app_module.app.config, "MAX_CONTENT_LENGTH", 1000)
    r = send(client, ("t.csv", CSV * 10))
    assert r.status_code == 413 and "Compress the CSV" in r.data.decode()
