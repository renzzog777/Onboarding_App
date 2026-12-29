"""
automations/lock_codes.py
Mac Lock Code: a new random 6-digit code every Monday, emailed to the IT
users picked on the page. IT types it as the passcode when locking a Mac in
Jamf; nothing here talks to Jamf.

Codes are kept as plain text in the app's database (IT has to read them) and
never deleted: a Mac stays locked with the code it was locked with, so the
earlier ones are needed to unlock it.

The Monday run comes from automations/lock_code_job.py (systemd timer, every
10 minutes): run_due() does nothing until a code is due, makes at most one
per week, and catches up if the server was off. It also retries emails that
failed.
"""
import re
import secrets
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import database as db
import mailer

TIMEZONES = (
    ("America/New_York", "Eastern"),
    ("America/Chicago", "Central"),
    ("America/Denver", "Mountain"),
    ("America/Los_Angeles", "Pacific"),
    ("America/Bogota", "Colombia"),
    ("UTC", "UTC"),
)
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_TRIES = 6          # per person and code; the job runs every 10 minutes
STUCK_MINUTES = 10     # a send cut short (restart) may be tried again after this
SUBJECT = "New Mac lock code for this week"


class LockCodeError(Exception):
    """Shown to the user as is."""


def _utc(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _now():
    return datetime.now(timezone.utc)


# ----------------------------------------------------------------- settings


def settings():
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM lock_code_settings WHERE id = 1").fetchone()
    conn.close()
    return dict(row) if row else {"enabled": 0, "send_time": "08:00", "timezone": TIMEZONES[0][0],
                                  "enabled_at": "", "updated_by": ""}


def people():
    """Every IT user, with whether they are picked and can get the email."""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT u.id, u.username, u.full_name, u.email, u.active, r.user_id IS NOT NULL AS picked "
        "FROM it_users u LEFT JOIN lock_code_recipients r ON r.user_id = u.id "
        "ORDER BY u.full_name COLLATE NOCASE, u.username COLLATE NOCASE").fetchall()
    conn.close()
    return [{**dict(r), "can_receive": bool(r["active"] and r["email"])} for r in rows]


def recipients():
    return [p for p in people() if p["picked"] and p["can_receive"]]


def save_settings(user_ids, enabled, send_time, tz, actor, now=None):
    if not TIME_RE.match(send_time or ""):
        raise LockCodeError("Choose a valid time.")
    if tz not in dict(TIMEZONES):
        raise LockCodeError("Choose a time zone from the list.")
    allowed = {p["id"] for p in people() if p["can_receive"]}
    picked = {int(i) for i in user_ids if str(i).isdigit()} & allowed
    if enabled and not picked:
        raise LockCodeError("Select at least one person before turning on the Monday email.")
    before = settings()
    # Turning it on never sends for a Monday that has already passed.
    enabled_at = (before["enabled_at"] if before["enabled"] else _utc(now or _now())) if enabled else ""
    conn = db.get_conn()
    with conn:
        conn.execute("DELETE FROM lock_code_recipients")
        conn.executemany("INSERT INTO lock_code_recipients (user_id) VALUES (?)", [(i,) for i in sorted(picked)])
        conn.execute(
            "INSERT OR REPLACE INTO lock_code_settings (id, enabled, send_time, timezone, enabled_at, updated_by) "
            "VALUES (1, ?, ?, ?, ?, ?)", (int(bool(enabled)), send_time, tz, enabled_at, actor))
    conn.close()


def _monday(conf, now):
    """This week's sending moment, in the chosen time zone."""
    local = now.astimezone(ZoneInfo(conf["timezone"]))
    day = local.date() - timedelta(days=local.weekday())
    return datetime.combine(day, time.fromisoformat(conf["send_time"]), ZoneInfo(conf["timezone"]))


def _week_done(week):
    conn = db.get_conn()
    row = conn.execute("SELECT 1 FROM lock_codes WHERE week = ?", (week,)).fetchone()
    conn.close()
    return row is not None


def due_week(now=None):
    """The Monday (YYYY-MM-DD) whose code still has to be made, or None."""
    conf, now = settings(), now or _now()
    if not conf["enabled"]:
        return None
    moment = _monday(conf, now)
    week = moment.date().isoformat()
    if now < moment or _utc(moment) < conf["enabled_at"] or _week_done(week):
        return None
    return week


def next_send(now=None):
    conf, now = settings(), now or _now()
    if not conf["enabled"]:
        return None
    moment = _monday(conf, now)
    if now >= moment and not due_week(now):
        moment = datetime.combine(moment.date() + timedelta(days=7), moment.time(), moment.tzinfo)
    return moment


# -------------------------------------------------------------------- codes


def _too_simple(code):
    steps = {(int(b) - int(a)) % 10 for a, b in zip(code, code[1:])}
    return steps in ({0}, {1}, {9})  # 000000, 123456, 987654


def new_code(actor, week=None):
    """Store a new code, never used before, for the people picked now.
    Returns its id, or None if that week's code already exists."""
    to = recipients()
    if not to:
        raise LockCodeError("Nobody is selected to receive the code.")
    conn = db.get_conn()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        if week and conn.execute("SELECT 1 FROM lock_codes WHERE week = ?", (week,)).fetchone():
            conn.execute("ROLLBACK")
            return None
        while True:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            if not _too_simple(code) and not conn.execute(
                    "SELECT 1 FROM lock_codes WHERE code = ?", (code,)).fetchone():
                break
        code_id = conn.execute("INSERT INTO lock_codes (code, week, created_at, created_by) VALUES (?, ?, ?, ?)",
                               (code, week, _utc(_now()), actor)).lastrowid
        conn.executemany("INSERT INTO lock_code_emails (code_id, user_id, name, email) VALUES (?, ?, ?, ?)",
                         [(code_id, p["id"], p["full_name"] or p["username"], p["email"]) for p in to])
        conn.execute("COMMIT")
        return code_id
    finally:
        conn.close()


def codes():
    """Newest first, each with its emails."""
    conn = db.get_conn()
    out = [dict(r) for r in conn.execute("SELECT * FROM lock_codes ORDER BY id DESC")]
    emails = {}
    for r in conn.execute("SELECT * FROM lock_code_emails ORDER BY name COLLATE NOCASE"):
        emails.setdefault(r["code_id"], []).append(dict(r))
    conn.close()
    for c in out:
        c["emails"] = emails.get(c["id"], [])
    return out


# ------------------------------------------------------------------- emails


def _body(name, code, created_at):
    return (
        f"Hello {name},\n\n"
        f"The new code to lock Macs in Jamf is: {code}\n\n"
        "Use it as the passcode when you send the lock command from Jamf. "
        "It replaces the previous code for any Mac you lock from now on.\n\n"
        "A Mac that is already locked still needs the code it was locked with. "
        "Earlier codes are in SDS IT Tools: IT Workspace > Automations > Mac Lock Code.\n\n"
        f"Created {created_at[:10]}. Please do not forward this email.\n"
    )


def send_waiting():
    """Email the newest code to everyone still waiting for it. Returns
    (sent, failed). An older code is never sent once a newer one exists."""
    stuck = _utc(_now() - timedelta(minutes=STUCK_MINUTES))
    conn = db.get_conn()
    sent = failed = in_a_row = 0
    try:
        rows = conn.execute(
            "SELECT e.*, c.code, c.created_at, u.active FROM lock_code_emails e "
            "JOIN lock_codes c ON c.id = e.code_id LEFT JOIN it_users u ON u.id = e.user_id "
            "WHERE e.code_id = (SELECT MAX(id) FROM lock_codes) AND e.status != 'sent' "
            "ORDER BY e.id").fetchall()
        for r in rows:
            if not r["active"]:  # disabled or removed since: they must not get it
                with conn:
                    conn.execute("UPDATE lock_code_emails SET status = 'cancelled' WHERE id = ?", (r["id"],))
                continue
            with conn:  # claim it, so the page and the job never both send it
                claimed = conn.execute(
                    "UPDATE lock_code_emails SET status = 'sending', tries = tries + 1, tried_at = ? "
                    "WHERE id = ? AND tries < ? AND (status IN ('waiting', 'failed') "
                    "OR (status = 'sending' AND tried_at < ?))",
                    (_utc(_now()), r["id"], MAX_TRIES, stuck)).rowcount
            if not claimed:
                continue
            try:
                mailer.send(r["email"], SUBJECT, _body(r["name"], r["code"], r["created_at"]))
                status, error, in_a_row = "sent", "", 0
                sent += 1
            except mailer.MailError as e:
                status, error, in_a_row = "failed", str(e), in_a_row + 1
                failed += 1
            with conn:
                conn.execute("UPDATE lock_code_emails SET status = ?, error = ? WHERE id = ?",
                             (status, error, r["id"]))
            if in_a_row == 2:  # the mail server is down: leave the rest to the next run
                break
    finally:
        conn.close()
    return sent, failed


def run_due(now=None):
    """One run of the timer. Returns a line for the log, without the code."""
    week = due_week(now)
    made = ""
    if week:
        try:
            if new_code("Monday schedule", week):
                made = f"New code for the week of {week}. "
        except LockCodeError as e:
            return f"Code for the week of {week} NOT created: {e}"
    sent, failed = send_waiting()
    return f"{made}Emails sent: {sent}, failed: {failed}." if made or sent or failed else ""
