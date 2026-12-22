"""
users.py
IT Workspace user accounts. Only people with an account can open the IT
Workspace; the advisors' pages (Home, Onboarding Tests, Advisor Assistant) stay open
to everyone and never ask for a login.

  /it/users                    list, add an account, recent account activity
  /it/users/<id>/edit          change username, full name, email, enabled/disabled
  /it/users/<id>/reset         new temporary password, emailed to the person
  /it/users/<id>/delete        remove the account
  /it/account/password         change your own password (also the forced
                               step after a reset or a new account)
  /it/forgot-password          reset it yourself with an emailed code
                               (password_reset.py)

Every account has an email address: a generated temporary password (password
reset, or a new account without a typed password) is emailed there through
mailer.py, never shown on screen. If the email can't be sent, the page says
so and shows the password once instead, so IT can pass it on another way.

Every IT user can manage accounts (there are no roles). Nobody can disable
or delete their own account, and the last enabled account can't be disabled
or deleted, so the team can't lock itself out.

First start: while no account exists, the old ADMIN_PASSWORD still opens
the IT Workspace so the first account can be created; it stops working as
soon as one exists. Locked out anyway? On the server:

  venv/bin/flask --app app users reset-password <username>
  venv/bin/flask --app app users create <username> "<Full Name>" --email <address>
"""
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

import click
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import database as db
import mailer
from auth import admin_required

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
EMAIL_RE = re.compile(r"^[^@\s<>\"',;]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
MAX_EMAIL = 254
MIN_PASSWORD = 10
MAX_PASSWORD = 200
MAX_NAME = 100
MAX_FAILED = 10                  # failed logins in a row before a lock
LOCK_MINUTES = 15
PENDING_MINUTES = 15             # time to choose a new password after logging in
SESSION_KEYS = ("is_admin", "user_id", "username", "user_full_name", "sv", "bootstrap",
                "pending_user_id", "pending_sv", "pending_since")
# Compared against when the username doesn't exist, so a wrong username takes
# as long as a wrong password.
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))

bp = Blueprint("users", __name__)


# ------------------------------------------------------------------ storage

def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash(password):
    return generate_password_hash(password)


def list_users():
    conn = db.get_conn()
    rows = conn.execute("SELECT * FROM it_users ORDER BY username COLLATE NOCASE").fetchall()
    conn.close()
    return rows


def count_users():
    conn = db.get_conn()
    n = conn.execute("SELECT COUNT(*) FROM it_users").fetchone()[0]
    conn.close()
    return n


def count_active():
    conn = db.get_conn()
    n = conn.execute("SELECT COUNT(*) FROM it_users WHERE active = 1").fetchone()[0]
    conn.close()
    return n


def get_user(user_id):
    if user_id is None:
        return None
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM it_users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return row


def find_user(username):
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM it_users WHERE username = ? COLLATE NOCASE",
                       ((username or "").strip(),)).fetchone()
    conn.close()
    return row


def log(actor, username, message):
    conn = db.get_conn()
    conn.execute("INSERT INTO it_user_log (ts, actor, username, message) VALUES (?, ?, ?, ?)",
                 (_now(), actor, username, message))
    conn.commit()
    conn.close()


def recent_log(limit=30):
    conn = db.get_conn()
    rows = conn.execute("SELECT * FROM it_user_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return rows


def _update(user_id, **fields):
    fields["updated_at"] = _now()
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn = db.get_conn()
    conn.execute(f"UPDATE it_users SET {cols} WHERE id = ?", (*fields.values(), user_id))
    conn.commit()
    conn.close()


def create_user(username, full_name, password, created_by, must_change=True, email=""):
    now = _now()
    conn = db.get_conn()
    cur = conn.execute(
        "INSERT INTO it_users (username, full_name, email, password_hash, must_change_password,"
        " created_at, created_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (username, full_name, email, _hash(password), 1 if must_change else 0, now, created_by, now))
    conn.commit()
    conn.close()
    return cur.lastrowid


def set_password(user, password, must_change):
    """New password; logs the account out everywhere and clears any lock."""
    _update(user["id"], password_hash=_hash(password), must_change_password=1 if must_change else 0,
            session_version=user["session_version"] + 1, failed_logins=0, locked_until="")


def cancel_resets(user_id):
    """Forget any reset code already emailed (password_reset.py)."""
    conn = db.get_conn()
    conn.execute("DELETE FROM it_password_resets WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def delete_user(user_id):
    conn = db.get_conn()
    conn.execute("DELETE FROM it_users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()


# ------------------------------------------------------------------ validation

def clean_username(value):
    return (value or "").strip().lower()


def check_username(username, user_id=None):
    if not USERNAME_RE.match(username):
        return ("Username: 2 to 40 characters, lowercase letters, numbers, dots, "
                "dashes or underscores, starting with a letter or number.")
    other = find_user(username)
    if other and other["id"] != user_id:
        return f"There is already an account named {username}."
    return None


def clean_email(value):
    return (value or "").strip()


def check_email(email):
    if not email:
        return "Enter the person's email address: temporary passwords are sent there."
    if len(email) > MAX_EMAIL or not EMAIL_RE.match(email):
        return f"{email} doesn't look like an email address."
    return None


def email_password(user, password, new_account):
    """Email a temporary password to the account's address. None when sent,
    otherwise the reason it wasn't."""
    if not user["email"]:
        return "this account has no email address"
    what = "An SDS IT Tools account was created for you" if new_account else "Your SDS IT Tools password was reset"
    body = (
        f"Hello {user['full_name'] or user['username']},\n\n"
        f"{what} by {session.get('user_full_name') or actor()}.\n\n"
        f"Username: {user['username']}\n"
        f"Temporary password: {password}\n\n"
        f"Log in here: {url_for('admin_login', _external=True)}\n\n"
        "You will be asked to choose your own password when you log in. "
        "The temporary password stops working once you do.\n\n"
        "If you didn't expect this email, tell the IT team.\n"
    )
    try:
        mailer.send(user["email"], "SDS IT Tools: your temporary password", body)
    except mailer.MailError as e:
        log("system", user["username"], f"Could not email the temporary password: {e}")
        return str(e)
    return None


def check_password(password, confirm, username=""):
    if len(password) < MIN_PASSWORD:
        return f"The password needs at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"The password can have at most {MAX_PASSWORD} characters."
    if username and password.lower() == username.lower():
        return "The password can't be the username."
    if password != confirm:
        return "The two passwords don't match."
    return None


def temporary_password():
    # 12 characters without look-alikes (0/O, 1/l/I), easy to read out or type.
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


# ------------------------------------------------------------------ login

def authenticate(username, password):
    """(user, error). Locks the account for a while after MAX_FAILED misses."""
    user = find_user(clean_username(username))
    if not user:
        check_password_hash(_DUMMY_HASH, password)
        return None, "Incorrect username or password."
    if user["locked_until"] and user["locked_until"] > _now():
        return None, "Too many failed attempts. Try again in a few minutes, or use Forgot your password."
    if not check_password_hash(user["password_hash"], password):
        failed = user["failed_logins"] + 1
        locked = ""
        if failed >= MAX_FAILED:
            locked = (datetime.now(timezone.utc) + timedelta(minutes=LOCK_MINUTES)).isoformat(timespec="seconds")
            failed = 0
            log("system", user["username"], f"Locked for {LOCK_MINUTES} minutes after {MAX_FAILED} failed logins")
        _update(user["id"], failed_logins=failed, locked_until=locked)
        return None, "Incorrect username or password."
    if not user["active"]:
        return None, "This account is disabled. Ask IT to enable it."
    _update(user["id"], failed_logins=0, locked_until="")
    return user, None


def log_out():
    for key in SESSION_KEYS:
        session.pop(key, None)


def start_session(user):
    log_out()
    session["is_admin"] = True
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["user_full_name"] = user["full_name"] or user["username"]
    session["sv"] = user["session_version"]
    _update(user["id"], last_login=_now())


def start_pending(user):
    """Password is right but must be changed first: no IT Workspace yet."""
    log_out()
    session["pending_user_id"] = user["id"]
    session["pending_sv"] = user["session_version"]
    session["pending_since"] = int(time.time())


def start_bootstrap():
    log_out()
    session["is_admin"] = True
    session["bootstrap"] = True
    session["username"] = "setup"
    session["user_full_name"] = "First-time setup"


def check_session():
    """Run before every request: drop a login whose account was removed,
    disabled or reset since, and the setup login once an account exists."""
    if session.get("is_admin"):
        if session.get("bootstrap"):
            if count_users():
                log_out()
            return
        user = get_user(session.get("user_id"))
        if (not user or not user["active"] or user["must_change_password"]
                or user["session_version"] != session.get("sv")):
            log_out()
        elif user["username"] != session.get("username") or user["full_name"] != session.get("user_full_name"):
            session["username"] = user["username"]
            session["user_full_name"] = user["full_name"] or user["username"]


def pending_user():
    user = get_user(session.get("pending_user_id"))
    if (not user or not user["active"] or user["session_version"] != session.get("pending_sv")
            or time.time() - session.get("pending_since", 0) > PENDING_MINUTES * 60):
        return None
    return user


def current_user():
    if session.get("is_admin") and not session.get("bootstrap"):
        return get_user(session.get("user_id"))
    return None


def actor():
    return session.get("username") or "?"


# ------------------------------------------------------------------ pages

def _render_list(error=None, form=None, temp=None, status=200):
    return render_template(
        "users/index.html",
        users=list_users(), log=recent_log(), error=error, form=form or {},
        temp=temp, me=session.get("user_id"), bootstrap=session.get("bootstrap"),
        min_password=MIN_PASSWORD, now_iso=_now(),
    ), status


def _get_or_404(user_id):
    user = get_user(user_id)
    if not user:
        abort(404, description="Account not found.")
    return user


@bp.route("/it/users")
@admin_required
def index():
    return _render_list()


@bp.route("/it/users", methods=["POST"])
@admin_required
def create():
    form = request.form
    username = clean_username(form.get("username"))
    full_name = " ".join((form.get("full_name") or "").split())[:MAX_NAME]
    email = clean_email(form.get("email"))
    password = form.get("password") or ""
    error = (check_username(username) or (None if full_name else "Enter the person's full name.")
             or check_email(email))
    generated = not password
    if generated:
        password = temporary_password()
    elif not error:
        error = check_password(password, form.get("confirm") or "", username)
    if error:
        return _render_list(error=error, form=form, status=400)
    must_change = generated or bool(form.get("must_change"))
    user_id = create_user(username, full_name, password, actor(), must_change=must_change, email=email)
    log(actor(), username, f"Account created for {full_name} ({email})")
    if generated:
        failed = email_password(get_user(user_id), password, new_account=True)
        if failed:
            return _render_list(temp={"username": username, "password": password, "new": True,
                                      "email": email, "failed": failed})
        log(actor(), username, f"Temporary password emailed to {email}")
        flash(f"Account {username} created. The temporary password was emailed to {email}.")
        return redirect(url_for("users.index"))
    flash(f"Account {username} created." + (" They choose a new password when they first log in." if must_change else ""))
    return redirect(url_for("users.index"))


@bp.route("/it/users/<int:user_id>/edit", methods=["GET", "POST"])
@admin_required
def edit(user_id):
    user = _get_or_404(user_id)
    error = None
    if request.method == "POST":
        username = clean_username(request.form.get("username"))
        full_name = " ".join((request.form.get("full_name") or "").split())[:MAX_NAME]
        email = clean_email(request.form.get("email"))
        active = bool(request.form.get("active"))
        error = (check_username(username, user_id) or (None if full_name else "Enter the person's full name.")
                 or check_email(email))
        if not error and not active and user["active"]:
            if user_id == session.get("user_id"):
                error = "You can't disable your own account."
            elif count_active() <= 1:
                error = "This is the last enabled account; enable another one first."
        if not error:
            changes = []
            fields = {"username": username, "full_name": full_name, "email": email, "active": 1 if active else 0}
            if username != user["username"]:
                changes.append(f"username {user['username']} → {username}")
            if full_name != user["full_name"]:
                changes.append(f"name → {full_name}")
            if email != user["email"]:
                changes.append(f"email → {email}")
            if active != bool(user["active"]):
                changes.append("enabled" if active else "disabled")
                if not active:
                    fields["session_version"] = user["session_version"] + 1  # log them out now
            if changes:
                _update(user_id, **fields)
                if email != user["email"]:
                    cancel_resets(user_id)  # a code sent to the old address
                log(actor(), username, "Edited: " + "; ".join(changes))
                flash(f"Account {username} saved.")
            return redirect(url_for("users.index"))
        user = dict(user, **{k: request.form.get(k, "") for k in ("username", "full_name", "email")},
                    active=1 if request.form.get("active") else 0)
    return render_template("users/edit.html", user=user, error=error, me=session.get("user_id")), (400 if error else 200)


@bp.route("/it/users/<int:user_id>/reset", methods=["POST"])
@admin_required
def reset(user_id):
    user = _get_or_404(user_id)
    if user_id == session.get("user_id"):
        flash("To change your own password use Change my password.")
        return redirect(url_for("users.change_password"))
    if not user["email"]:
        return _render_list(error=f"{user['username']} has no email address yet. Add one with Edit, "
                                  "then reset the password: the temporary password is emailed there.",
                            status=400)
    password = temporary_password()
    set_password(user, password, must_change=True)
    log(actor(), user["username"], "Password reset (temporary password; must change at next login)")
    failed = email_password(user, password, new_account=False)
    if failed:
        return _render_list(temp={"username": user["username"], "password": password,
                                  "email": user["email"], "failed": failed})
    log(actor(), user["username"], f"Temporary password emailed to {user['email']}")
    flash(f"Password for {user['username']} reset. The temporary password was emailed to {user['email']}; "
          "they choose a new one when they log in.")
    return redirect(url_for("users.index"))


@bp.route("/it/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def delete(user_id):
    user = _get_or_404(user_id)
    if user_id == session.get("user_id"):
        flash("You can't remove your own account.")
    elif user["active"] and count_active() <= 1:
        flash("This is the last enabled account, so it can't be removed.")
    else:
        delete_user(user_id)
        log(actor(), user["username"], f"Account removed ({user['full_name']})")
        flash(f"Account {user['username']} removed.")
    return redirect(url_for("users.index"))


@bp.route("/it/account/password", methods=["GET", "POST"])
def change_password():
    """Your own password. Reached logged in, or right after logging in with
    a temporary password (then the current password isn't asked again)."""
    forced = False
    user = current_user()
    if not user:
        user = pending_user()
        forced = user is not None
    if not user:
        if session.get("is_admin"):  # the first-time setup login has no password of its own
            return redirect(url_for("users.index"))
        return redirect(url_for("admin_login", next=request.path))
    error = None
    if request.method == "POST":
        new = request.form.get("new_password") or ""
        if not forced and not check_password_hash(user["password_hash"], request.form.get("current_password") or ""):
            error = "Your current password is not correct."
        elif check_password_hash(user["password_hash"], new):
            error = "Choose a password different from the current one."
        else:
            error = check_password(new, request.form.get("confirm") or "", user["username"])
        if not error:
            set_password(user, new, must_change=False)
            log(user["username"], user["username"], "Changed own password")
            start_session(get_user(user["id"]))
            flash("Your password was changed.")
            return redirect(url_for("it_workspace"))
    return render_template("users/password.html", user=user, forced=forced, error=error,
                           min_password=MIN_PASSWORD), (400 if error else 200)


# ------------------------------------------------------------------ server commands

@bp.cli.command("reset-password")
@click.argument("username")
def cli_reset_password(username):
    """Give USERNAME a temporary password (printed once) and enable the account."""
    user = find_user(clean_username(username))
    if not user:
        raise click.ClickException(f"No account named {username}.")
    password = temporary_password()
    set_password(user, password, must_change=True)
    _update(user["id"], active=1)
    log("server", user["username"], "Password reset and account enabled from the server")
    click.echo(f"Temporary password for {user['username']}: {password}")
    click.echo("They choose a new password when they log in.")


@bp.cli.command("create")
@click.argument("username")
@click.argument("full_name")
@click.option("--email", required=True, help="Where password resets are emailed.")
def cli_create(username, full_name, email):
    """Create an IT Workspace account with a temporary password (printed once)."""
    username = clean_username(username)
    email = clean_email(email)
    error = check_username(username) or check_email(email)
    if error:
        raise click.ClickException(error)
    password = temporary_password()
    create_user(username, " ".join(full_name.split())[:MAX_NAME], password, "server", email=email)
    log("server", username, f"Account created for {full_name} from the server")
    click.echo(f"Temporary password for {username}: {password}")
    click.echo("They choose a new password when they log in.")


@bp.cli.command("list")
def cli_list():
    """List the IT Workspace accounts."""
    for u in list_users():
        click.echo(f"{u['username']:<24} {'enabled ' if u['active'] else 'disabled'}  {u['full_name']}"
                   f"  <{u['email'] or 'no email'}>")
