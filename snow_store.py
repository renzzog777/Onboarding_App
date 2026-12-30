"""
snow_store.py
Storage behind SNOW DB (snow_db.py): reads the CSV exports of the retired
ticketing system and keeps the tickets in their own SQLite file,
data/snow.db (SNOW_DB_PATH overrides it), so a big import never slows down
the app's main database.

Every column of the CSV is kept (tickets.data, JSON) and searchable. The ones
recognized by their name (ROLES) are also stored on their own to search and
list by. An export without the advisor's name gets it from who created the
ticket (fill_missing_advisors).
Text search uses SQLite FTS5: whole words or the start of a word, any
order, ignoring case and accents.
"""
import codecs
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import unicodedata
import zipfile
from contextlib import closing
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("SNOW_DB_PATH") or os.path.join(BASE_DIR, "data", "snow.db")

MAX_UNPACKED_BYTES = 2 * 1024 ** 3  # all the CSVs of one upload, unzipped
csv.field_size_limit(64 * 1024 * 1024)  # work notes can be far over the 128 KB default

# role -> (label, exact header names, words that also identify the column).
# Headers are compared in lower case with punctuation as spaces, so both
# "Short description" and "short_description" match.
ROLES = {
    "number": ("Ticket number", ["number", "ticket number", "ticket", "ticket id", "incident number", "incident",
                                 "incident id", "case number", "task number", "request number"], []),
    "cim": ("CIM number", ["cim", "cim number", "cim id", "u cim", "employee number", "employee id"],
            ["cim", "employee number", "employee id"]),
    "advisor": ("Advisor's name", ["advisor", "advisor name", "advisor s name", "advisors name", "agent name",
                                   "caller", "caller id", "caller name", "caller id name", "requested for",
                                   "opened for", "affected user", "employee name", "employee", "full name", "name",
                                   "user name", "user", "customer", "contact", "requester", "first name"],
                ["advisor", "caller", "requested for"]),
    "advisor_last": ("Advisor's last name", ["last name", "surname", "advisor last name", "caller id last name"], []),
    "issue": ("Issue", ["short description", "issue", "subject", "title", "summary", "problem", "description",
                        "issue description"], ["short description", "issue"]),
    "status": ("Status", ["state", "status", "incident state", "ticket status"], []),
    "opened": ("Opened on", ["opened", "opened at", "opened on", "created", "created on", "created at",
                             "sys created on", "date opened", "open date", "date"], []),
}
SEARCHABLE = ("number", "advisor", "cim", "issue")
CREATED_BY, ASSIGNED_TO = "sys_created_by", "assigned_to"  # see fill_missing_advisors()
TECHNICIAN = ("assigned to", "assigned to name", "technician", "assignee")  # header names, compared like ROLES


class CsvProblem(Exception):
    """Why a file can't be used, in words for the person uploading it."""


# -------------------------------------------------------------- database


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with closing(connect()) as conn:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass  # another worker is switching it at the same moment
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS imports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                files TEXT NOT NULL,
                imported_at TEXT NOT NULL,
                imported_by TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                import_id INTEGER NOT NULL,
                key TEXT NOT NULL UNIQUE,         -- see import_files()
                number TEXT NOT NULL,
                advisor TEXT NOT NULL,
                cim TEXT NOT NULL,
                cim_key TEXT NOT NULL,            -- cim_key(cim)
                issue TEXT NOT NULL,
                status TEXT NOT NULL,
                opened TEXT NOT NULL,             -- as written in the CSV
                opened_iso TEXT NOT NULL,         -- to sort by, '' if unreadable
                other TEXT NOT NULL,              -- the remaining columns, to search in
                data TEXT NOT NULL                -- JSON {column: value}, empty ones left out
            );
            CREATE INDEX IF NOT EXISTS idx_tickets_cim ON tickets (cim_key);
            CREATE INDEX IF NOT EXISTS idx_tickets_opened ON tickets (opened_iso DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_tickets_import ON tickets (import_id);
            CREATE VIRTUAL TABLE IF NOT EXISTS tickets_fts USING fts5 (
                advisor, issue, other, content='tickets', content_rowid='id',
                tokenize='unicode61 remove_diacritics 2'
            );
            CREATE TRIGGER IF NOT EXISTS tickets_ai AFTER INSERT ON tickets BEGIN
                INSERT INTO tickets_fts (rowid, advisor, issue, other)
                VALUES (new.id, new.advisor, new.issue, new.other);
            END;
            CREATE TRIGGER IF NOT EXISTS tickets_ad AFTER DELETE ON tickets BEGIN
                INSERT INTO tickets_fts (tickets_fts, rowid, advisor, issue, other)
                VALUES ('delete', old.id, old.advisor, old.issue, old.other);
            END;
            CREATE TRIGGER IF NOT EXISTS tickets_au AFTER UPDATE ON tickets BEGIN
                INSERT INTO tickets_fts (tickets_fts, rowid, advisor, issue, other)
                VALUES ('delete', old.id, old.advisor, old.issue, old.other);
                INSERT INTO tickets_fts (rowid, advisor, issue, other)
                VALUES (new.id, new.advisor, new.issue, new.other);
            END;
            """
        )
        conn.commit()


def ticket_count():
    with closing(connect()) as conn:
        return conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]


def list_imports():
    with closing(connect()) as conn:
        return conn.execute(
            """SELECT i.*, (SELECT COUNT(*) FROM tickets t WHERE t.import_id = i.id) AS tickets
               FROM imports i ORDER BY i.id DESC"""
        ).fetchall()


def delete_import(import_id):
    """Remove an upload's tickets. Returns how many, None if there's no such upload."""
    with closing(connect()) as conn, conn:
        if not conn.execute("SELECT 1 FROM imports WHERE id = ?", (import_id,)).fetchone():
            return None
        n = conn.execute("DELETE FROM tickets WHERE import_id = ?", (import_id,)).rowcount
        conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))
        return n


def get_ticket(ticket_id):
    with closing(connect()) as conn:
        return conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()


# ---------------------------------------------------------------- search


def cim_key(text):
    """One spelling per CIM: Excel turns 0123 into 123 or 123.0."""
    text = re.sub(r"\.0+$", "", "".join((text or "").split())).upper()
    return text.lstrip("0") or text


def _words(text):
    # The same split FTS5's unicode61 tokenizer makes: letters and digits.
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text or ""))


def _match(columns, text):
    return "{%s} : (%s)" % (columns, " AND ".join(f'"{w}"*' for w in _words(text)))


def technician(data):
    """Who a ticket was assigned to, from its columns ({column: value})."""
    plain = {" ".join(_words(h.lower())): v for h, v in data.items()}
    return next((plain[n] for n in TECHNICIAN if n in plain), "")


def search(number="", advisor="", cim="", issue="", page=1, per_page=50):
    """(total, rows). The criteria given are combined; none = every ticket.
    Any part of a ticket number is enough; an exact match comes first.
    A CIM is also found when it's only mentioned in a ticket's text; tickets
    with it in the CIM column come first."""
    where, args, order, order_args = [], [], "", []
    fts = "t.id IN (SELECT rowid FROM tickets_fts WHERE tickets_fts MATCH ?)"
    if number.strip():
        if not _words(number):
            return 0, []
        wanted = "".join(number.split()).upper()
        # A ticket from a file without a number column is found by its text.
        where.append(f"(instr(UPPER(t.number), ?) > 0 OR (t.number = '' AND {fts}))")
        args += [wanted, _match("issue other", number)]
        order, order_args = "(UPPER(t.number) = ?) DESC, ", [wanted]
    if advisor.strip():
        if not _words(advisor):
            return 0, []
        # A ticket whose advisor isn't known is found by its text instead.
        where.append(f"({fts} OR (t.advisor = '' AND {fts}))")
        args += [_match("advisor", advisor), _match("issue other", advisor)]
    if issue.strip():
        if not _words(issue):
            return 0, []
        where.append(fts)
        args.append(_match("issue other", issue))
    if cim.strip():
        if not _words(cim):
            return 0, []
        where.append(f"(t.cim_key = ? OR {fts})")
        args += [cim_key(cim), '"%s"' % " ".join(_words(cim))]
        order += "(t.cim_key = ?) DESC, "
        order_args.append(cim_key(cim))
    clause = " WHERE " + " AND ".join(where) if where else ""
    with closing(connect()) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM tickets t{clause}", args).fetchone()[0]
        rows = conn.execute(
            f"""SELECT t.id, t.number, t.advisor, t.cim, t.issue, t.status, t.opened, t.data
                FROM tickets t{clause} ORDER BY {order}t.opened_iso DESC, t.id DESC LIMIT ? OFFSET ?""",
            args + order_args + [per_page, (page - 1) * per_page],
        ).fetchall()
    tickets = []
    for row in rows:
        t = dict(row)
        t["technician"] = technician(json.loads(t.pop("data")))
        tickets.append(t)
    return total, tickets


# ----------------------------------------------------------- reading CSVs


class Source:
    """One CSV: a file on disk, or a member of a .zip on disk."""

    def __init__(self, path, name, member=None):
        self.path, self.name, self.member = path, name, member
        self.encoding = self._find_encoding()
        self.headers, self.delimiter = self._read_header()

    def _open(self):
        if self.member is None:
            return open(self.path, "rb")
        archive = zipfile.ZipFile(self.path)
        try:
            return archive.open(self.member)  # keeps the archive's file open by itself
        finally:
            archive.close()

    def _find_encoding(self):
        try:
            with self._open() as f:
                start = f.read(4)
                if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                    return "utf-16"
                if start.startswith(b"PK\x03\x04"):
                    raise CsvProblem(f"{self.name} is an Excel file. Save it as CSV first.")
                decoder = codecs.getincrementaldecoder("utf-8")()
                decoder.decode(start)
                while block := f.read(1 << 20):
                    decoder.decode(block)
                decoder.decode(b"", final=True)
                return "utf-8-sig"
        except UnicodeDecodeError:
            return "cp1252"  # what Excel and older exports write on Windows
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
            raise CsvProblem(f"{self.name} can't be read from the .zip (damaged or password-protected).")

    def _text(self):
        # newline="": line breaks inside quoted cells belong to the csv module.
        return io.TextIOWrapper(self._open(), encoding=self.encoding, errors="replace", newline="")

    def _reader(self, text, delimiter):
        return csv.reader((line.replace("\0", "") for line in text), delimiter=delimiter)

    def _read_header(self):
        with self._text() as f:
            first = next((line for line in f if line.strip()), "")
        delimiter = max(",;\t|", key=first.count)
        try:
            with self._text() as f:
                row = next((r for r in self._reader(f, delimiter) if any(c.strip() for c in r)), None)
        except csv.Error as e:
            raise CsvProblem(f"{self.name} isn't a readable CSV file ({e}).")
        if not row:
            raise CsvProblem(f"{self.name} is empty.")
        if len(row) < 2:
            raise CsvProblem(f"{self.name} has only one column, so it doesn't look like a CSV of tickets.")
        headers = []
        for i, cell in enumerate(row, 1):
            base = name = " ".join(cell.split()) or f"Column {i}"
            n = 1
            while name in headers:
                n += 1
                name = f"{base} ({n})"
            headers.append(name)
        return headers, delimiter

    def rows(self):
        """(row as {column: value}, had more cells than the header)."""
        width = len(self.headers)
        with self._text() as f:
            started = False
            try:
                for row in self._reader(f, self.delimiter):
                    if not any(c.strip() for c in row):
                        continue
                    if not started:
                        started = True  # the header
                        continue
                    record = {h: c.strip() for h, c in zip(self.headers, row) if c.strip()}
                    extra = [c.strip() for c in row[width:] if c.strip()]
                    if extra:
                        record["(no column name)"] = "\n".join(extra)
                    yield record, bool(extra)
            except csv.Error as e:
                raise CsvProblem(f"{self.name} isn't a readable CSV file ({e}).")


def open_sources(files):
    """[(path, original name)] -> [Source], with .zip files opened up."""
    sources, size = [], 0
    for path, name in files:
        if not name.lower().endswith(".zip"):
            size += os.path.getsize(path)
            sources.append((path, name, None))
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                members = [m for m in archive.infolist()
                           if m.filename.lower().endswith(".csv") and not m.filename.startswith("__MACOSX/")]
        except zipfile.BadZipFile:
            raise CsvProblem(f"{name} isn't a readable .zip file.")
        if not members:
            raise CsvProblem(f"{name} has no .csv file inside.")
        for m in members:
            size += m.file_size
            sources.append((path, f"{name}: {m.filename}", m.filename))
    if size > MAX_UNPACKED_BYTES:  # before reading anything: a .zip can unpack to far more than its size
        raise CsvProblem("The CSV files add up to more than 2 GB. Upload them in parts.")
    return [Source(*s) for s in sources]


def all_headers(sources):
    return list(dict.fromkeys(h for s in sources for h in s.headers))


def guess_columns(headers):
    """{role: header or ''}: the likeliest column for each role."""
    plain = {h: " ".join(_words(h.lower())) for h in headers}
    found = {}
    for exact in (True, False):
        for role, (_, names, words) in ROLES.items():
            if found.get(role):
                continue
            free = [h for h in headers if h not in found.values()]
            if exact:
                hits = [h for n in names for h in free if plain[h] == n]
            else:
                hits = [h for w in words for h in free if f" {w} " in f" {plain[h]} "]
            found[role] = hits[0] if hits else ""
    if found["advisor_last"] and "first" not in plain.get(found["advisor"], ""):
        found["advisor_last"] = ""  # the name column already has the full name
    return found


# ---------------------------------------------------------------- import

_YEAR_FIRST = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
_YEAR_LAST = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?!\d)")
_TIME = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?")


def to_iso(text, day_first=False):
    """A sortable date and time, or '' if it isn't a date we can read."""
    if m := _YEAR_FIRST.match(text):
        y, mo, d = map(int, m.groups())
    elif m := _YEAR_LAST.match(text):
        a, b, y = map(int, m.groups())
        d, mo = (a, b) if day_first else (b, a)
        y += 2000 if y < 100 else 0
    else:
        return ""
    h = mi = s = 0
    if t := _TIME.search(text, m.end()):
        h, mi, s = int(t[1]), int(t[2]), int(t[3] or 0)
        if t[4]:
            h = h % 12 + (12 if t[4].lower() == "pm" else 0)
    try:
        return datetime(y, mo, d, h, mi, s).isoformat(" ")
    except ValueError:
        return ""


def name_from_login(login):
    """'anna.smith2' -> 'Anna Smith'; '' for logins that aren't a name."""
    parts = [re.sub(r"\d+$", "", p) for p in login.split("@")[0].split(".")]
    if len(parts) < 2 or not all(re.fullmatch(r"[^\W\d_][^\W\d_'-]*", p) for p in parts):
        return ""
    return " ".join(p[:1].upper() + p[1:] for p in parts)


def _plain(text):
    text = unicodedata.normalize("NFKD", text.lower())
    return set(_words("".join(c for c in text if not unicodedata.combining(c))))


def fill_missing_advisors(conn, import_id):
    """Name the advisor of an upload's tickets that have none. Advisors opened
    most tickets themselves, so it's whoever created the ticket, unless that's
    the IT person it is assigned to: then the name other tickets have for the
    same CIM, if they all agree. Returns how many were filled in."""
    filled = 0
    rows = conn.execute("SELECT id, data FROM tickets WHERE import_id = ? AND advisor = ''", (import_id,)).fetchall()
    for row in rows:
        data = json.loads(row["data"])
        name = name_from_login(data.get(CREATED_BY, ""))
        if name and not _plain(name) <= _plain(data.get(ASSIGNED_TO, "")):
            filled += conn.execute("UPDATE tickets SET advisor = ? WHERE id = ?", (name, row["id"])).rowcount
    names = conn.execute(
        """SELECT cim_key, MIN(advisor) AS name FROM tickets WHERE advisor != '' AND cim_key IN
               (SELECT cim_key FROM tickets WHERE import_id = ? AND advisor = '' AND cim_key != '')
           GROUP BY cim_key HAVING COUNT(DISTINCT advisor) = 1""", (import_id,)).fetchall()
    for n in names:
        filled += conn.execute("UPDATE tickets SET advisor = ? WHERE import_id = ? AND cim_key = ? AND advisor = ''",
                               (n["name"], import_id, n["cim_key"])).rowcount
    return filled


def import_files(sources, columns, imported_by, progress=lambda done, total: None):
    """Save every row, in one transaction: all of it or nothing.

    A ticket that's already saved (same number) is updated. Rows of this
    upload that share a number but differ are all kept (NUMBER, NUMBER#2...),
    so nothing is lost when an export has several rows per ticket; exact
    repeats are skipped. Rows without a number are told apart by content.
    """
    total, day_first = 0, False
    for source in sources:  # first pass: how many rows, and is 05/04 April or May?
        for record, _ in source.rows():
            total += 1
            m = _YEAR_LAST.match(record.get(columns.get("opened"), ""))
            if m and int(m[1]) > 12:
                day_first = True
    if not total:
        raise CsvProblem("There are no tickets in the upload, only column names.")
    progress(0, total)

    used = {c for c in columns.values() if c}
    counts = {"rows": total, "added": 0, "updated": 0, "repeated": 0, "extra_cells": 0}
    seen_rows, per_number = set(), {}
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        import_id = conn.execute(
            "INSERT INTO imports (files, imported_at, imported_by) VALUES (?, ?, ?)",
            (", ".join(s.name for s in sources), datetime.now(timezone.utc).isoformat(timespec="seconds"), imported_by),
        ).lastrowid
        done = 0
        for source in sources:
            for record, extra_cells in source.rows():
                done += 1
                if done % 2000 == 0:
                    progress(done, total)
                counts["extra_cells"] += extra_cells
                data = json.dumps(record, ensure_ascii=False)
                digest = hashlib.sha256(data.encode("utf-8", "replace")).digest()[:16]
                if digest in seen_rows:
                    counts["repeated"] += 1
                    continue
                seen_rows.add(digest)

                value = {role: record.get(columns.get(role), "") for role in ROLES}
                key = value["number"].upper()
                if key:
                    n = per_number[key] = per_number.get(key, 0) + 1
                    key += f"#{n}" if n > 1 else ""
                else:
                    key = "row:" + digest.hex()
                exists = conn.execute("SELECT 1 FROM tickets WHERE key = ?", (key,)).fetchone()
                counts["updated" if exists else "added"] += 1
                other = [value["number"]] + [v for h, v in record.items() if h not in used]
                conn.execute(
                    """INSERT INTO tickets (import_id, key, number, advisor, cim, cim_key, issue, status,
                                            opened, opened_iso, other, data)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (key) DO UPDATE SET import_id = excluded.import_id, number = excluded.number,
                           advisor = excluded.advisor, cim = excluded.cim, cim_key = excluded.cim_key,
                           issue = excluded.issue, status = excluded.status, opened = excluded.opened,
                           opened_iso = excluded.opened_iso, other = excluded.other, data = excluded.data""",
                    (import_id, key, value["number"], f"{value['advisor']} {value['advisor_last']}".strip(),
                     value["cim"], cim_key(value["cim"]), value["issue"], value["status"], value["opened"],
                     to_iso(value["opened"], day_first), "\n".join(other), data),
                )
        if not columns.get("advisor"):
            counts["names_filled"] = fill_missing_advisors(conn, import_id)
    return counts
