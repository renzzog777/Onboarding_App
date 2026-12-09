"""
csrf.py
Protection against cross-site request forgery: another website making a
logged-in IT person's browser send one of our forms (create an account,
delete an app...).

Every POST, PUT, PATCH or DELETE must carry the token kept in the user's
session: forms with a hidden field ({{ csrf_field() }} right after the
<form> tag), JavaScript fetch() calls with an X-CSRF-Token header (added by
static/js/common.js from the <meta name="csrf-token"> in base.html).
A request without the right token gets a 400 page asking to reload.

The session cookie is also SameSite=Lax (other sites' forms never send it)
and Secure (HTTPS only; set SESSION_COOKIE_SECURE=0 in .env to test over
plain http://).
"""
import hmac
import os
import secrets

from flask import render_template, request, session
from markupsafe import Markup, escape

SESSION_KEY = "_csrf"
FIELD = "csrf_token"
HEADER = "X-CSRF-Token"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def token():
    value = session.get(SESSION_KEY)
    if not value:
        value = session[SESSION_KEY] = secrets.token_urlsafe(32)
    return value


def field():
    return Markup(f'<input type="hidden" name="{FIELD}" value="{escape(token())}">')


def _check():
    if request.method not in UNSAFE or request.endpoint == "static":
        return None
    from flask import current_app
    if current_app.config.get("CSRF_DISABLED"):
        return None
    expected = session.get(SESSION_KEY)
    sent = request.headers.get(HEADER) or request.form.get(FIELD) or ""
    if expected and hmac.compare_digest(sent, expected):
        return None
    message = ("This page had expired or the request didn't come from this site. "
               "Go back, reload the page and try again.")
    if request.is_json or request.headers.get(HEADER) is not None or "application/json" in request.headers.get("Accept", ""):
        return {"error": message}, 400
    return render_template("csrf_error.html", message=message), 400


def init_app(app):
    app.config.update(
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1") != "0",
    )
    app.jinja_env.globals.update(csrf_token=token, csrf_field=field)
    app.before_request(_check)
