"""
password_reset.py
"Forgot your password?" for IT Workspace accounts (users.py), no login needed:

  /it/forgot-password          type your username or email
  /it/forgot-password/code     type the 6-digit code emailed to the account
  /it/forgot-password/new      choose the new password (then you're logged in)

- The code goes only to the address saved in the account, works for
  CODE_MINUTES, once, for MAX_TRIES guesses, and only in the browser that
  asked for it. Only a keyed hash of it is stored.
- The pages answer the same whether or not the account exists, is disabled or
  has no email, so nobody can use them to find out who has an account. For
  that reason a request without a matching account still gets a row (with no
  user_id), and emails go out in the background.
- Requests are limited per visitor IP and per account.
"""
import hashlib
import hmac
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for

import chatbot
import database as db
import mailer
import users

CODE_MINUTES = 10
NEW_PASSWORD_MINUTES = 15        # time to choose the password after the code
MAX_TRIES = 5                    # wrong codes before a new one is needed
IP_LIMIT = (20, 3600)            # requests per visitor IP per hour
ACCOUNT_LIMITS = ((5, 3600), (10, 86400))  # codes per account: hour, day
SESSION_KEY = "reset_token"

bp = Blueprint("password_reset", __name__)


# ------------------------------------------------------------------ storage

def _in(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _code_hash(token, code):
    key = current_app.secret_key
    key = key.encode() if isinstance(key, str) else key
    return hmac.new(key, f"password-reset:{token}:{code}".encode(), hashlib.sha256).hexdigest()


def _execute(sql, args=()):
    """Run one write; returns how many rows it changed."""
    conn = db.get_conn()
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _create(user, code):
    token = secrets.token_urlsafe(32)
    _execute("DELETE FROM it_password_resets WHERE expires_at <= ?", (users._now(),))
    _execute("INSERT INTO it_password_resets (token, user_id, session_version, code_hash, expires_at)"
             " VALUES (?, ?, ?, ?, ?)",
             (token, user["id"] if user else None, user["session_version"] if user else None,
              _code_hash(token, code), _in(CODE_MINUTES)))
    return token


def _current():
    """This browser's unexpired request, or None."""
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM it_password_resets WHERE token = ? AND expires_at > ?",
                       (session.get(SESSION_KEY) or "", users._now())).fetchone()
    conn.close()
    return row


def _user_of(row):
    """The account a request is for, unless it was removed, disabled or got
    another password since."""
    user = users.get_user(row["user_id"])
    if not user or not user["active"] or user["session_version"] != row["session_version"]:
        return None
    return user


def _find_account(typed):
    """By username, or by email when exactly one account has it."""
    user = users.find_user(typed)
    if not user:
        conn = db.get_conn()
        rows = conn.execute("SELECT * FROM it_users WHERE email = ? COLLATE NOCASE AND email != '' LIMIT 2",
                            (typed,)).fetchall()
        conn.close()
        user = rows[0] if len(rows) == 1 else None
    return user if user and user["active"] and user["email"] else None


# ------------------------------------------------------------------ emails

def _run_in_background(func, *args):
    threading.Thread(target=func, args=args, daemon=True).start()


def _email(user, subject, body, done):
    try:
        mailer.send(user["email"], subject, body)
    except mailer.MailError as e:
        users.log("system", user["username"], f"Could not send \"{subject}\": {e}")
    else:
        if done:
            users.log("system", user["username"], done)


def _email_code(user, code):
    body = (
        f"Hello {user['full_name'] or user['username']},\n\n"
        f"Your code to reset your SDS IT Tools password is:\n\n"
        f"    {code}\n\n"
        f"Username: {user['username']}\n\n"
        f"Type it in the page where you asked for it. It works once, for {CODE_MINUTES} minutes.\n\n"
        "Don't share this code with anyone; the IT team will never ask for it. "
        "If you didn't ask for it, ignore this email: your password has not changed.\n"
    )
    _run_in_background(_email, user, "SDS IT Tools: your password reset code", body,
                       "Password reset code emailed (Forgot your password)")


def _email_changed(user):
    body = (
        f"Hello {user['full_name'] or user['username']},\n\n"
        f"The password of your SDS IT Tools account ({user['username']}) was just changed "
        "with a code sent to this address.\n\n"
        "If it wasn't you, tell the IT team right away.\n"
    )
    _run_in_background(_email, user, "SDS IT Tools: your password was changed", body, None)


# ------------------------------------------------------------------ pages

@bp.route("/it/forgot-password", methods=["GET", "POST"])
def start():
    if users.count_users() == 0:  # first-time setup: no accounts to reset
        return redirect(url_for("admin_login"))
    error, status, typed = None, 200, ""
    if request.method == "POST":
        typed = (request.form.get("account") or "").strip()[:users.MAX_EMAIL]
        if not typed:
            error, status = "Enter your username or email address.", 400
        elif chatbot.rate_limited(f"pwreset-ip:{request.remote_addr}", *IP_LIMIT):
            error, status = "Too many requests from your network. Try again later, or ask someone on the IT team.", 429
        else:
            user = _find_account(typed)
            who = user["id"] if user else "?" + typed.lower()
            if any(chatbot.rate_limited(f"pwreset-{window}:{who}", limit, window)
                   for limit, window in ACCOUNT_LIMITS):
                user = None  # no email, and the page doesn't tell
            code = f"{secrets.randbelow(10 ** 6):06d}"
            session[SESSION_KEY] = _create(user, code)
            if user:
                _email_code(user, code)
            return redirect(url_for("password_reset.enter_code"))
    return render_template("users/forgot.html", step="start", error=error, typed=typed), status


@bp.route("/it/forgot-password/code", methods=["GET", "POST"])
def enter_code():
    if not session.get(SESSION_KEY):
        return redirect(url_for("password_reset.start"))
    error = None
    if request.method == "POST":
        code = re.sub(r"[\s-]", "", request.form.get("code") or "")
        # Counted before checking, in one statement, so parallel guesses
        # can't get past MAX_TRIES.
        counted = _execute("UPDATE it_password_resets SET tries = tries + 1"
                           " WHERE token = ? AND expires_at > ? AND tries < ? AND verified = 0",
                           (session[SESSION_KEY], users._now(), MAX_TRIES))
        row = _current() if counted else None
        if not row:
            error = "This code has expired or was tried too many times. Ask for a new one."
        elif hmac.compare_digest(row["code_hash"], _code_hash(row["token"], code)) and _user_of(row):
            _execute("UPDATE it_password_resets SET verified = 1, expires_at = ? WHERE token = ?",
                     (_in(NEW_PASSWORD_MINUTES), row["token"]))
            return redirect(url_for("password_reset.new_password"))
        else:
            error = "That code is not correct. Use the one in the most recent email."
    return render_template("users/forgot.html", step="code", error=error,
                           minutes=CODE_MINUTES), (400 if error else 200)


@bp.route("/it/forgot-password/new", methods=["GET", "POST"])
def new_password():
    row = _current()
    user = _user_of(row) if row and row["verified"] else None
    if not user:
        session.pop(SESSION_KEY, None)
        flash("The password reset expired. Ask for a new code.")
        return redirect(url_for("password_reset.start"))
    error = None
    if request.method == "POST":
        new = request.form.get("new_password") or ""
        error = users.check_password(new, request.form.get("confirm") or "", user["username"])
        # Deleting the request is what claims it: it can only be used once.
        if not error and _execute("DELETE FROM it_password_resets WHERE token = ?", (row["token"],)):
            users.set_password(user, new, must_change=False)
            _execute("DELETE FROM it_password_resets WHERE user_id = ?", (user["id"],))
            users.log(user["username"], user["username"], "Reset own password with an emailed code")
            _email_changed(user)
            session.pop(SESSION_KEY, None)
            users.start_session(users.get_user(user["id"]))
            flash("Your password was changed and you are logged in.")
            return redirect(url_for("it_workspace"))
    return render_template("users/forgot.html", step="new", user=user, error=error,
                           min_password=users.MIN_PASSWORD), (400 if error else 200)
