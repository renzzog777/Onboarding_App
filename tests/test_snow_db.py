"""SNOW DB: upload the old ticketing system's CSVs, then search them."""
import io
import re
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


def send(client, *files, **form):
    return client.post("/it/snow-db/upload", data={**form, "file": [
        (io.BytesIO(d.encode() if isinstance(d, str) else d), n) for n, d in files]})


def load(client, *files, **form):
    r = send(client, *files, **form)
    assert r.status_code == 302, r.data.decode()
    assert client.get(r.headers["Location"]).status_code == 200
    return client.get(r.headers["Location"] + "?json=1").get_json()


def numbers(**criteria):
    total, rows = store.search(**criteria)
    assert total == len(rows)
    return [r["number"] for r in rows]


def test_needs_login():
    c = app_module.app.test_client()
    for url in ("/it/snow-db", "/it/snow-db/ticket/1", "/it/snow-db/upload/" + "a" * 32):
        assert "/admin/login" in c.get(url).headers["Location"]
    for url in ("/it/snow-db/upload", "/it/snow-db/imports/1/delete"):
        assert "/admin/login" in c.post(url).headers["Location"]


def test_it_assistant_has_two_sections(client):
    page = client.get("/it/assistant").data.decode()
    menu, body = page.split("</header>")
    assert re.findall(r'class="home-tile" href="([^"]+)"', body) == ["/it/chat", "/it/snow-db"]
    assert re.findall(r'class="nav-menu-sub" href="([^"]+)"', menu) == ["/it/chat", "/it/snow-db"]
    for url in ("/it/chat", "/it/snow-db"):
        assert '<a href="/it/assistant">IT Assistant</a> /' in client.get(url).data.decode().split("</header>")[1]


def test_search_by_name_cim_and_issue(client):
    s = load(client, ("t.csv", CSV))
    assert (s["state"], s["rows"], s["added"], s["updated"], s["repeated"], s["extra_cells"]) == ("done", 3, 3, 0, 0, 0)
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


def test_search_by_ticket_number(client):
    load(client, ("t.csv", "Number,Caller,CIM,Issue,Opened\nINC0012,Ann,1,vpn,2024-01-01\n"
                           "INC00123,Bob,2,see INC0099,2024-02-01\nRITM_5,Ann,2,mouse,2024-03-01\n"))
    assert numbers(number=" inc0012 ") == ["INC0012", "INC00123"]  # the exact one first, though older
    assert numbers(number="123") == ["INC00123"]
    assert numbers(number="0099") == []  # only the ticket's own number
    assert numbers(number="M_5") == ["RITM_5"] and numbers(number="C_0") == [] and numbers(number="%") == []
    assert numbers(number="inc", advisor="ann") == ["INC0012"]
    assert numbers(number="inc", cim="2") == ["INC00123"]
    page = client.get("/it/snow-db?number=inc0012").data.decode()
    assert 'name="number" value="inc0012"' in page and "2 tickets found" in page
    assert re.search(r'/it/snow-db/ticket/\d+\?number=inc0012', page)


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


def test_tickets_are_listed_only_after_a_search(client):
    load(client, ("t.csv", CSV))
    page = client.get("/it/snow-db").data.decode()
    assert "Latest tickets" not in page and "INC001" not in page and "3 tickets saved" in page
    assert "INC001" in client.get("/it/snow-db?issue=vpn").data.decode()


def test_name_from_who_created_the_ticket(client):
    text = """number,caller_id.employee_number,short_description,sys_created_by,assigned_to,comments
T1,111,vpn,anna.smith2,Tess Tech,
T2,111,opened by IT for her,tess.tech,Tess Tech,
T3,222,opened by IT,tess.tech,Tess Tech,Called Carl Jones
T4,333,odd login,12345678,Tess Tech,
"""
    s = load(client, ("t.csv", text))
    assert s["names_filled"] == 2 and s["columns"]["cim"] == "caller_id.employee_number"
    assert sorted(numbers(advisor="smith anna")) == ["T1", "T2"]
    assert numbers(advisor="carl jones") == ["T3"]  # name unknown: found by the text
    with store.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT advisor FROM tickets ORDER BY number")] == ["Anna Smith"] * 2 + ["", ""]


@pytest.mark.parametrize("header", ["assigned_to", "Assigned to", "Technician"])
def test_results_show_the_technician(client, header):
    load(client, ("t.csv", f"Number,Caller,Issue,{header}\nT1,Ann,vpn,Tess Tech\nT2,Bob,vpn,\n"))
    assert {t["number"]: t["technician"] for t in store.search(issue="vpn")[1]} == {"T1": "Tess Tech", "T2": ""}
    page = client.get("/it/snow-db?issue=vpn").data.decode()
    assert "<th>Technician</th>" in page and "<td>Tess Tech</td>" in page


def test_a_file_with_unknown_columns_is_still_searchable(client):
    load(client, ("t.csv", "Aaa,Bbb,Ccc\nJosé Pérez,12345,vpn down\n"))
    for q in ({"advisor": "perez"}, {"cim": "12345"}, {"issue": "vpn"}, {"number": "12345"}):
        assert store.search(**q)[0] == 1


def test_one_import_at_a_time(client):
    with snow_db._take_lock():
        r = send(client, ("t.csv", CSV))
    assert r.status_code == 400 and "Another import is running" in r.data.decode()


def test_guess_servicenow_field_names_and_split_names():
    g = store.guess_columns(["number", "caller_id", "caller_id.employee_number", "short_description",
                             "description", "opened_at", "state"])
    assert (g["advisor"], g["cim"], g["issue"], g["opened"]) == (
        "caller_id", "caller_id.employee_number", "short_description", "opened_at")
    g = store.guess_columns(["First name", "Last name", "CIM", "Issue"])
    assert (g["advisor"], g["advisor_last"]) == ("First name", "Last name")


def test_upload_again_updates_and_never_deletes(client):
    load(client, ("t.csv", CSV))
    s = load(client, ("new.csv", "Number,Caller,Short description\nINC001,Jose Perez,Fixed printer\nINC009,Zed,Other\n"))
    assert (s["added"], s["updated"]) == (1, 1)
    assert numbers(issue="vpn") == [] and numbers(issue="printer") == ["INC001"]
    load(client, ("t.csv", CSV), replace="1")  # the old checkbox, from a page still open
    assert store.ticket_count() == 4 and len(store.list_imports()) == 3
    assert 'name="replace"' not in client.get("/it/snow-db").data.decode()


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
    assert load(client, ("e.csv", "Number,Caller\n"))["state"] == "failed"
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
