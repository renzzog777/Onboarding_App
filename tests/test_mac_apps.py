"""Apps Version Control: a hand-kept catalog of the apps managed in Jamf, their
versions (Testing -> Approved -> Deployed, On hold, Deprecated) and a log
of every change."""
import it_login  # noqa: E402
import re

import pytest

import app as app_module
import database as db
import mac_apps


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
    post = c.post

    def post_with_deployer(url, data=None, **kw):
        # Deployed by is required for deployed versions: the add/edit version
        # forms in these tests fill it unless the test sets it (or tests it).
        if data is not None and re.fullmatch(r"/it/apps/\d+/versions(/\d+)?", url) and "version" in data:
            data = {"deployed_by": "Tester", **data}
        return post(url, data=data, **kw)

    c.post = post_with_deployer
    return c


def add_app(it, name="Microsoft Teams", **extra):
    data = {"name": name, "vendor": "Microsoft", "category": "Communication",
            "bundle_id": "com.microsoft.teams2", "deployment": "Jamf App Installers",
            "first_deployed_by": "Tester", **extra}
    return it.post("/it/apps", data=data)


def app_id(name="Microsoft Teams"):
    with db.get_conn() as conn:
        return conn.execute("SELECT id FROM mac_apps WHERE name = ?", (name,)).fetchone()[0]


def versions(i):
    with db.get_conn() as conn:
        return {r["version"]: r["status"] for r in conn.execute(
            "SELECT version, status FROM mac_app_versions WHERE app_id = ?", (i,))}


def log(i):
    with db.get_conn() as conn:
        return [r[0] for r in conn.execute("SELECT message FROM mac_app_log WHERE app_name IN "
                                           "(SELECT name FROM mac_apps WHERE id = ?) OR app_id = ? ORDER BY id", (i, i))]


@pytest.mark.parametrize("url", ["/it/apps", "/it/apps/1", "/it/apps/log", "/it/apps/export/catalog.csv",
                                 "/it/apps/releases", "/it/apps/export/releases.csv"])
def test_needs_the_it_login(url):
    r = app_module.app.test_client().get(url)
    assert r.status_code == 302 and "/admin/login" in r.headers["Location"]


def test_tile_menu_and_empty_page(it):
    ws = it.get("/it").data.decode()
    assert 'class="home-tile" href="/it/apps"' in ws and '<a href="/it/apps">Apps Version Control</a>' in ws
    page = it.get("/it/apps").data.decode()
    assert "No apps yet" in page and "<details class=\"card add-card\" open" in page


def test_add_app_with_current_version(it):
    r = add_app(it, first_version="24.10.1", first_status="Deployed")
    i = app_id()
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/it/apps/{i}")
    assert versions(i) == {"24.10.1": "Deployed"}
    page = it.get(f"/it/apps/{i}").data.decode()
    assert "Microsoft Teams" in page and "com.microsoft.teams2" in page and "<b>24.10.1</b>" in page
    assert "App added" in page and "Version 24.10.1 added as Deployed" in page


def test_validation(it):
    assert "name is required" in add_app(it, name=" ").data.decode()
    add_app(it)
    r = add_app(it, name="microsoft teams")
    assert r.status_code == 400 and "already an app called" in r.data.decode()
    assert add_app(it, name="X", deployment="Carrier pigeon").status_code == 400
    i = app_id()
    it.post(f"/it/apps/{i}/versions", data={"version": "1.0", "status": "Testing"})
    r = it.post(f"/it/apps/{i}/versions", data={"version": "1.0", "status": "Testing"})
    assert r.status_code == 400 and "already listed" in r.data.decode()
    assert it.post(f"/it/apps/{i}/versions", data={"version": "2", "status": "Nope"}).status_code == 400
    assert it.post(f"/it/apps/{i}/versions", data={"version": "2", "status": "Testing",
                                                   "release_date": "31/12/2026"}).status_code == 400


def test_deploying_retires_the_previous_version(it):
    add_app(it, first_version="1.0", first_status="Deployed")
    i = app_id()
    it.post(f"/it/apps/{i}/versions", data={"version": "1.1", "status": "Testing", "notes": "SSO ok"})
    assert versions(i) == {"1.0": "Deployed", "1.1": "Testing"}
    rows = mac_apps.catalog()
    assert rows[0]["deployed"]["version"] == "1.0" and rows[0]["pending"]["version"] == "1.1"

    with db.get_conn() as conn:
        v11 = conn.execute("SELECT id FROM mac_app_versions WHERE version = '1.1'").fetchone()[0]
    it.post(f"/it/apps/{i}/versions/{v11}", data={"status": "Deployed"})
    assert versions(i) == {"1.0": "Deprecated", "1.1": "Deployed"}
    with db.get_conn() as conn:
        assert conn.execute("SELECT deployed_date, notes FROM mac_app_versions WHERE id = ?", (v11,)).fetchone()[0]
    entries = log(i)
    assert any(e.startswith("Version 1.1: Testing → Deployed, deployed date 20") for e in entries) and any(e.startswith("Version 1.0: Deployed → Deprecated (replaced on 20") for e in entries)
    assert mac_apps.catalog()[0]["pending"] is None


def test_edit_and_delete(it):
    add_app(it)
    i = app_id()
    it.post(f"/it/apps/{i}/edit", data={"name": "Teams", "vendor": "Microsoft", "category": "Chat",
                                        "bundle_id": "com.microsoft.teams2", "deployment": "Self Service",
                                        "notes": "Policy: Teams-Latest"})
    page = it.get(f"/it/apps/{i}").data.decode()
    assert "Category: “Communication” → “Chat”" in page and "Notes updated" in page and "Policy: Teams-Latest" in page

    it.post(f"/it/apps/{i}/versions", data={"version": "2.0", "status": "Testing"})
    with db.get_conn() as conn:
        v = conn.execute("SELECT id FROM mac_app_versions").fetchone()[0]
    it.post(f"/it/apps/{i}/versions/{v}", data={"version": "2.0.1", "release_date": "2026-12-01",
                                                "deployed_date": "", "notes": "hotfix"})
    assert versions(i) == {"2.0.1": "Testing"}
    it.post(f"/it/apps/{i}/versions/{v}/delete")
    assert versions(i) == {}

    it.post(f"/it/apps/{i}/delete")
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mac_apps").fetchone()[0] == 0
    logpage = it.get("/it/apps/log").data.decode()
    assert "App deleted (with its versions)" in logpage and "renamed from 2.0" in logpage


def test_version_sorting_and_csv(it):
    assert sorted(["1.0.9", "1.0.10", "9.10", "10.2", "2"], key=mac_apps.version_key) == ["1.0.9", "1.0.10", "2", "9.10", "10.2"]
    add_app(it, first_version="9.10")
    add_app(it, name="Google Chrome", vendor="Google", bundle_id="com.google.Chrome")
    i = app_id()
    it.post(f"/it/apps/{i}/versions", data={"version": "10.2", "status": "On hold", "deployed_by": "Smith, J."})
    cat = it.get("/it/apps/export/catalog.csv")
    text = cat.data.decode("utf-8-sig")
    assert "attachment" in cat.headers["Content-Disposition"]
    assert text.splitlines()[1].startswith("Google Chrome") and "Microsoft Teams,Microsoft" in text
    assert ",9.10," in text and ",10.2,On hold," in text
    ver = it.get("/it/apps/export/versions.csv").data.decode("utf-8-sig").splitlines()
    assert ver[1].startswith("Microsoft Teams,10.2,On hold") and ver[2].startswith("Microsoft Teams,9.10,Deployed")
    assert '"Smith, J."' in ver[1]
    assert "Version 10.2 added as On hold" in it.get("/it/apps/export/log.csv").data.decode("utf-8-sig")


def test_wrong_ids_404(it):
    assert it.get("/it/apps/999").status_code == 404
    add_app(it)
    assert it.post(f"/it/apps/{app_id()}/versions/999", data={"status": "Deployed"}).status_code == 404


def vid(version):
    with db.get_conn() as conn:
        return conn.execute("SELECT id FROM mac_app_versions WHERE version = ?", (version,)).fetchone()[0]


def test_update_history_timeline(it):
    add_app(it)
    i = app_id()
    for version, deployed in (("24.8", "2026-08-14"), ("24.10", "2026-10-01")):
        it.post(f"/it/apps/{i}/versions", data={"version": version, "status": "Deployed", "deployed_date": deployed})
    it.post(f"/it/apps/{i}/versions", data={"version": "24.11", "status": "Testing"})
    it.post(f"/it/apps/{i}/versions/{vid('24.11')}", data={"version": "24.11", "deployed_date": "2026-12-02",
                                                           "release_date": "", "notes": ""})
    it.post(f"/it/apps/{i}/versions/{vid('24.11')}", data={"status": "Deployed"})

    with db.get_conn() as conn:
        vs = conn.execute("SELECT * FROM mac_app_versions WHERE app_id = ?", (i,)).fetchall()
    h = mac_apps.update_history(vs, today="2026-12-07")
    assert [(r["version"]["version"], r["version"]["retired_date"], r["days"], r["current"]) for r in h] == [
        ("24.11", "", 5, True),
        ("24.10", "2026-12-02", 62, False),
        ("24.8", "2026-10-01", 48, False),
    ]
    page = it.get(f"/it/apps/{i}").data.decode()
    assert "Update history" in page and "<td>2026-10-01</td>" in page and "48 days" in page
    assert 'name="retired_date" value="2026-12-02"' in page  # editable on retired versions
    ver = it.get("/it/apps/export/versions.csv").data.decode("utf-8-sig").splitlines()
    assert "Replaced on" in ver[0] and "Microsoft Teams,24.10,Deprecated,,2026-10-01,2026-12-02," in ver[2]


def test_replaced_date_rules(it):
    add_app(it, first_version="1.0")
    i = app_id()
    v = vid("1.0")
    # taken out of use by hand: replaced today; back to Deployed: date cleared
    it.post(f"/it/apps/{i}/versions/{v}", data={"status": "On hold"})
    with db.get_conn() as conn:
        assert conn.execute("SELECT retired_date FROM mac_app_versions WHERE id = ?", (v,)).fetchone()[0] == mac_apps._today()
    it.post(f"/it/apps/{i}/versions/{v}", data={"status": "Deployed"})
    with db.get_conn() as conn:
        assert conn.execute("SELECT retired_date FROM mac_app_versions WHERE id = ?", (v,)).fetchone()[0] == ""
    # a replaced date before the deployed date is refused
    it.post(f"/it/apps/{i}/versions/{v}", data={"status": "Deprecated"})
    r = it.post(f"/it/apps/{i}/versions/{v}", data={"version": "1.0", "deployed_date": "2026-12-01",
                                                    "retired_date": "2026-11-01", "release_date": "", "notes": ""})
    assert r.status_code == 400 and "be before the deployed date" in r.data.decode()
    # never deployed: not in the timeline
    it.post(f"/it/apps/{i}/versions", data={"version": "2.0", "status": "On hold"})
    with db.get_conn() as conn:
        vs = conn.execute("SELECT * FROM mac_app_versions WHERE app_id = ?", (i,)).fetchall()
    assert [r["version"]["version"] for r in mac_apps.update_history(vs)] == ["1.0"]


def test_release_history_by_year(it):
    add_app(it)
    i = app_id()
    for version, deployed in (("24.1", "2025-11-20"), ("24.8", "2026-03-14"), ("24.10", "2026-10-01")):
        it.post(f"/it/apps/{i}/versions", data={"version": version, "status": "Deployed", "deployed_date": deployed})
    add_app(it, name="Zoom", vendor="Zoom", bundle_id="us.zoom.xos")
    it.post(f"/it/apps/{app_id('Zoom')}/versions", data={"version": "6.2", "status": "Deployed",
                                                         "deployed_date": "2026-03-02"})
    it.post(f"/it/apps/{i}/versions", data={"version": "25.1", "status": "Testing"})  # never deployed

    recs = mac_apps.deployment_records(today="2026-12-07")
    assert [(r["app"]["name"], r["version"], r["previous"]) for r in recs] == [
        ("Microsoft Teams", "24.10", "24.8"), ("Microsoft Teams", "24.8", "24.1"),
        ("Zoom", "6.2", ""), ("Microsoft Teams", "24.1", "")]

    rep = mac_apps.year_report(recs, 2026, today="2026-12-07")
    assert [(e["app"]["name"], e["version"]) for e in rep["entries"]] == [
        ("Zoom", "6.2"), ("Microsoft Teams", "24.8"), ("Microsoft Teams", "24.10")]
    assert rep["months"][2] == 2 and rep["months"][9] == 1 and rep["busiest"] == "Mar"
    teams = next(l for l in rep["lanes"] if l["app"]["name"] == "Microsoft Teams")
    assert [(s["r"]["version"], s["carried"]) for s in teams["segs"]] == [("24.1", True), ("24.8", False), ("24.10", False)]
    assert teams["segs"][0]["left"] == 0 and rep["today_pct"] is not None
    assert teams["segs"][0]["short"] == "from 2025" and teams["segs"][0]["align"] == "start"
    assert all({"side", "level"} <= s.keys() for s in teams["segs"]) and teams["up"] >= 1
    assert mac_apps.year_report(recs, 2025, today="2026-12-07")["today_pct"] is None

    page = it.get("/it/apps/releases?year=2026").data.decode()
    assert "Release history" in page and "Mar 2026" in page and "first recorded" in page
    assert 'href="/it/apps/releases?year=2025"' in page and 'data-tip="Microsoft Teams 24.10' in page
    assert page.count('class="vt-event ') == 4 and page.count('class="vt vt-compact"') == 2 and "rel-seg" not in page
    assert "No version was deployed in 2019" in it.get("/it/apps/releases?year=2019").data.decode()

    csv_2026 = it.get("/it/apps/export/releases.csv?year=2026").data.decode("utf-8-sig").splitlines()
    assert csv_2026[0].startswith("Year,Deployed on,App") and len(csv_2026) == 4
    assert csv_2026[1].startswith("2026,2026-03-02,Zoom,Zoom,")
    assert "2026,2026-03-14,Microsoft Teams,Microsoft,Communication,24.8,24.1,2026-10-01,201," in csv_2026[2]
    assert len(it.get("/it/apps/export/releases.csv").data.decode("utf-8-sig").splitlines()) == 5


def test_empty_release_history_and_catalog_tools(it):
    assert "No version has been deployed yet" in it.get("/it/apps/releases").data.decode()
    page = it.get("/it/apps").data.decode()
    for label in ("History", "Import", "Export to CSV", "/it/apps/releases", "/it/apps/import/template.xlsx",
                  "/it/apps/export/releases.csv", "/it/apps/export/log.csv"):
        assert label in page


def dates(i):
    with db.get_conn() as conn:
        return {r["version"]: (r["status"], r["deployed_date"], r["retired_date"]) for r in conn.execute(
            "SELECT version, status, deployed_date, retired_date FROM mac_app_versions WHERE app_id = ?", (i,))}


def test_deploying_an_older_version_keeps_the_current_one(it):
    add_app(it)
    i = app_id()
    for version, deployed in (("24.1", "2026-01-10"), ("24.10", "2026-10-01")):
        it.post(f"/it/apps/{i}/versions", data={"version": version, "status": "Deployed", "deployed_date": deployed})
    # an old version added for the record: it goes into the history, 24.10 stays deployed
    r = it.post(f"/it/apps/{i}/versions", data={"version": "24.8", "status": "Deployed",
                                                "deployed_date": "2026-03-14"}, follow_redirects=True)
    assert "kept in the history as Deprecated (replaced on 2026-10-01)" in r.data.decode()
    assert dates(i) == {"24.1": ("Deprecated", "2026-01-10", "2026-03-14"),
                        "24.8": ("Deprecated", "2026-03-14", "2026-10-01"),
                        "24.10": ("Deployed", "2026-10-01", "")}
    # same when an existing version with an older deployed date is switched to Deployed
    it.post(f"/it/apps/{i}/versions", data={"version": "24.5", "status": "Testing"})
    it.post(f"/it/apps/{i}/versions/{vid('24.5')}", data={"version": "24.5", "deployed_date": "2026-02-01",
                                                          "release_date": "", "notes": ""})
    it.post(f"/it/apps/{i}/versions/{vid('24.5')}", data={"status": "Deployed"})
    d = dates(i)
    assert d["24.10"] == ("Deployed", "2026-10-01", "")
    assert d["24.5"] == ("Deprecated", "2026-02-01", "2026-03-14") and d["24.1"][2] == "2026-02-01"
    assert any("before the current version 24.10" in m for m in log(i))
    # a genuinely newer deployment still replaces the current one
    it.post(f"/it/apps/{i}/versions", data={"version": "24.11", "status": "Deployed", "deployed_date": "2026-12-01"})
    assert dates(i)["24.10"] == ("Deprecated", "2026-10-01", "2026-12-01")
    assert dates(i)["24.11"][0] == "Deployed"


def test_old_retired_status_becomes_deprecated(it):
    add_app(it, first_version="1.0")
    with db.get_conn() as conn:
        conn.execute("UPDATE mac_app_versions SET status = 'Retired'")
    db.init_db()
    assert versions(app_id()) == {"1.0": "Deprecated"}
    assert "Retired" not in it.get(f"/it/apps/{app_id()}").data.decode()


def test_deployed_by(it):
    add_app(it)
    i = app_id()
    it.post(f"/it/apps/{i}/versions", data={"version": "24.8", "status": "Deployed", "deployed_date": "2026-03-14",
                                            "deployed_by": "Renzzo"})
    page = it.get(f"/it/apps/{i}").data.decode()
    assert "<th>Deployed by</th>" in page and "<td>Renzzo</td>" in page and "<th>Notes</th>" not in page
    it.post(f"/it/apps/{i}/versions/{vid('24.8')}", data={"version": "24.8", "deployed_date": "2026-03-14",
                                                          "release_date": "", "deployed_by": "O'Neil"})
    assert any(m.endswith("deployed by O'Neil") for m in log(i))
    rel = it.get("/it/apps/releases?year=2026").data.decode()
    assert "<td>O&#39;Neil</td>" in rel and "by O&#39;Neil" in rel
    assert it.get("/it/apps/export/releases.csv").data.decode("utf-8-sig").splitlines()[1].endswith(",O'Neil")


def test_version_notes_move_to_deployed_by(it):
    """Databases from before the Deployed by column: the version notes held the names."""
    add_app(it, first_version="1.0")
    with db.get_conn() as conn:
        conn.execute("ALTER TABLE mac_app_versions DROP COLUMN deployed_by")
        conn.execute("UPDATE mac_app_versions SET notes = ' Renzzo '")
    db.init_db()
    db.init_db()  # runs once only
    with db.get_conn() as conn:
        assert tuple(conn.execute("SELECT deployed_by, notes FROM mac_app_versions").fetchone()) == ("Renzzo", "")


def test_deployed_by_is_required_once_deployed(it):
    r = add_app(it, first_version="1.0", first_deployed_by="")
    assert r.status_code == 400 and mac_apps.DEPLOYED_BY_REQUIRED in r.data.decode()
    assert 'name="first_version" value="1.0"' in r.data.decode()  # the form keeps what was typed
    add_app(it, first_version="1.0", first_status="Testing", first_deployed_by="")  # not deployed: optional
    i = app_id()
    assert versions(i) == {"1.0": "Testing"}
    # add form: needed for Deployed, or any status with a Deployed on date
    for data in ({"version": "2.0", "status": "Deployed"},
                 {"version": "2.0", "status": "Deprecated", "deployed_date": "2026-01-02"}):
        r = it.post(f"/it/apps/{i}/versions", data={**data, "deployed_by": " "})
        assert r.status_code == 400 and mac_apps.DEPLOYED_BY_REQUIRED in r.data.decode()
    assert it.post(f"/it/apps/{i}/versions", data={"version": "2.0", "status": "Approved",
                                                   "deployed_by": ""}).status_code == 302
    # status drop-down: Deployed without a name is refused, with one (the page asks for it) it works
    r = it.post(f"/it/apps/{i}/versions/{vid('1.0')}", data={"status": "Deployed"})
    assert r.status_code == 400 and versions(i)["1.0"] == "Testing"
    it.post(f"/it/apps/{i}/versions/{vid('1.0')}", data={"status": "Deployed", "deployed_by": "Renzzo"})
    assert versions(i)["1.0"] == "Deployed"
    # other status changes never ask for it, even on old versions without a name
    with db.get_conn() as conn:
        conn.execute("UPDATE mac_app_versions SET deployed_by = ''")
    it.post(f"/it/apps/{i}/versions/{vid('1.0')}", data={"status": "Deprecated"})
    assert versions(i)["1.0"] == "Deprecated"
    page = it.get(f"/it/apps/{i}").data.decode()
    assert "data-deployed-by" in page and "js/mac_apps.js" in page


def _deploy_three(it):
    add_app(it)
    i = app_id()
    for version, deployed in (("24.8", "2026-08-14"), ("24.10", "2026-10-01"), ("24.11", "2026-12-02")):
        it.post(f"/it/apps/{i}/versions", data={"version": version, "status": "Deployed", "deployed_date": deployed,
                                                "deployed_by": "Ana"})
    it.post(f"/it/apps/{i}/versions", data={"version": "25.1", "status": "Testing"})
    return i


def test_app_timeline_data(it):
    i = _deploy_three(it)
    with db.get_conn() as conn:
        vs = conn.execute("SELECT * FROM mac_app_versions WHERE app_id = ?", (i,)).fetchall()
    t = mac_apps.app_timeline(vs, today="2026-12-07")
    assert [l["v"]["version"] for l in t["lanes"]] == ["24.8", "24.10", "24.11"]  # oldest first
    assert [l["after"] for l in t["lanes"]] == [None, 48, 62] and t["avg_gap"] == 55
    assert t["current"]["v"]["version"] == "24.11" and t["longest"]["v"]["version"] == "24.10"
    assert t["first"] == "2026-08-14" and t["updates"] == 3
    # Axis Aug 1 2026 → Jan 1 2027: monthly ticks, bars inside it, in order, today inside the last month.
    assert [k["name"] for k in t["ticks"]] == ["Aug 2026", "Sep", "Oct", "Nov", "Dec"]
    lefts = [l["left"] for l in t["lanes"]]
    assert lefts == sorted(lefts) and lefts[0] > 0 and all(l["left"] + l["width"] <= 100.001 for l in t["lanes"])
    assert t["lanes"][0]["left"] + t["lanes"][0]["width"] == pytest.approx(t["lanes"][1]["left"], abs=0.01)
    assert t["ticks"][-1]["left"] < t["today_pct"] < 100
    assert mac_apps.app_timeline([], today="2026-12-07") is None


def test_app_timeline_labels_never_overlap():
    def row(version, deployed, retired="", status="Deprecated"):
        return {"version": version, "deployed_date": deployed, "retired_date": retired, "status": status,
                "deployed_by": ""}
    # Five updates in two weeks, then one months later: crowded labels spread over sides and levels.
    days = ["2026-03-01", "2026-03-03", "2026-03-06", "2026-03-09", "2026-03-12", "2026-09-01"]
    rows = [row(str(i), d, days[i + 1] if i + 1 < len(days) else "", "Deprecated" if i + 1 < len(days) else "Deployed")
            for i, d in enumerate(days)]
    t = mac_apps.app_timeline(rows, today="2026-12-07")
    w = mac_apps.TIMELINE_LABEL_W
    def extent(l):
        x = l["left"]
        lo = x - 2 if l["align"] == "start" else x - w + 2 if l["align"] == "end" else x - w / 2
        return lo, lo + w
    placed = [(l["side"], l["level"], *extent(l)) for l in t["lanes"]]
    for i, a in enumerate(placed):
        for b in placed[i + 1:]:
            assert (a[0], a[1]) != (b[0], b[1]) or a[3] <= b[2] or b[3] <= a[2]
    assert t["lanes"][0]["level"] == 0 and t["lanes"][-1]["level"] == 0  # the lone last one sits next to the axis
    assert t["up"] + t["down"] >= 3 and t["lanes"][0]["align"] == "start"


def test_app_timeline_ticks_for_long_histories():
    def row(version, deployed, retired="", status="Deprecated"):
        return {"version": version, "deployed_date": deployed, "retired_date": retired, "status": status,
                "deployed_by": ""}
    quarterly = mac_apps.app_timeline([row("1", "2025-02-10", "2026-01-05"), row("2", "2026-01-05", status="Deployed")],
                                      today="2026-12-07")
    assert [k["name"] for k in quarterly["ticks"]][:4] == ["Apr 2025", "Jul", "Oct", "Jan 2026"]
    yearly = mac_apps.app_timeline([row("1", "2021-06-01", "2026-01-05"), row("2", "2026-01-05", status="Deployed")],
                                   today="2026-12-07")
    assert [k["name"] for k in yearly["ticks"]] == ["2022", "2023", "2024", "2025", "2026"]


def test_app_timeline_page_and_buttons(it):
    i = _deploy_three(it)
    page = it.get(f"/it/apps/{i}/timeline").data.decode()
    assert "Microsoft Teams: update timeline" in page
    assert page.count('class="vt-event ') == 3 and page.count('class="vt-span current"') == 1
    assert page.count('<span class="vt-now">In use</span>') == 1
    assert "Replaced 24.10, 62 days after it" in page and "by Ana" in page
    assert "<b>Next:</b> 25.1" in page and "55 days" in page
    assert f'href="/it/apps/{i}/timeline">View timeline</a>' in it.get(f"/it/apps/{i}").data.decode()
    assert f'href="/it/apps/{i}/timeline">Timeline</a>' in it.get("/it/apps").data.decode()
    # An app never deployed: the page explains, and the catalog shows no Timeline link.
    add_app(it, name="Zoom", first_version="")
    z = app_id("Zoom")
    assert "nothing to draw" in it.get(f"/it/apps/{z}/timeline").data.decode()
    assert f"/it/apps/{z}/timeline" not in it.get("/it/apps").data.decode()
    assert it.get("/it/apps/99999/timeline").status_code == 404
    assert app_module.app.test_client().get(f"/it/apps/{i}/timeline").status_code == 302  # IT login needed


def test_category_is_a_dropdown_with_other(it):
    add_app(it)  # category Communication
    i = app_id()
    page = it.get(f"/it/apps/{i}").data.decode()
    assert '<select name="category" data-category>' in page and "<option selected>Communication</option>" in page
    assert "<option>Security</option>" in page and 'value="__other__"' in page and "datalist" not in page

    def edit(**fields):
        data = {"name": "Microsoft Teams", "vendor": "Microsoft", "deployment": "Jamf App Installers", **fields}
        return it.post(f"/it/apps/{i}/edit", data=data)

    edit(category="Security")  # picking another option replaces the old one directly
    assert mac_apps.get_app(i)["category"] == "Security"
    edit(category="__other__", category_other="  Video   conferencing ")
    assert mac_apps.get_app(i)["category"] == "Video conferencing"
    # A category typed once becomes a choice for every app.
    assert "<option>Video conferencing</option>" in it.get("/it/apps").data.decode()
    edit(category="")
    assert mac_apps.get_app(i)["category"] == ""
