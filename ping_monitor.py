"""
ping_monitor.py
IT Workspace: the Ping Monitor dashboard, shown inside SDS IT Tools.

  /it/ping          SDS IT Tools page with the dashboard embedded
  /it/ping/view/    the real Ping Monitor dashboard, passed through

Ping Monitor is a separate app (~/apps/Ping_Monitor, port 5000) and is
never changed from here. This module only reads its config.json to learn
the address and dashboard login, then forwards a short list of read-only
GET requests to it, signing in on the IT user's behalf. IT staff only need
the IT Workspace login.

The dashboard asks for its data with relative URLs (api/status, ...), so
under /it/ping/view/ they come back here. Only its icon/logo links are
absolute (/static/img/...), and those are rewritten to stay under
/it/ping/view/ instead of hitting SDS IT Tools' own /static.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from flask import Blueprint, Response, abort, render_template, request, stream_with_context

from auth import admin_required

CONFIG_FILE = os.environ.get("PING_MONITOR_CONFIG", "/home/ubuntu/apps/Ping_Monitor/config.json")
# Only these Ping Monitor paths are reachable through SDS IT Tools.
ALLOWED = re.compile(r"^(|api/(status|summary|history|export)|favicon\.ico|static/img/[\w.-]+\.(svg|png|ico))$")
PASS_HEADERS = ("Content-Type", "Content-Disposition", "Cache-Control", "Last-Modified", "ETag")
TIMEOUT = 20          # seconds, for the page and the live JSON
EXPORT_TIMEOUT = 300  # CSV exports of long periods can take a while

bp = Blueprint("ping_monitor", __name__, url_prefix="/it/ping")


class PingMonitorUnavailable(Exception):
    pass


def settings():
    """(base URL, username, password) from Ping Monitor's config.json, read fresh
    each time so a changed password applies without restarting SDS IT Tools."""
    try:
        with open(CONFIG_FILE) as f:
            c = json.load(f)
    except (OSError, ValueError) as e:
        raise PingMonitorUnavailable("Ping Monitor's settings could not be read.") from e
    host = c.get("web_host") or "127.0.0.1"
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{int(c.get('web_port') or 5000)}/", c.get("web_username", ""), c.get("web_password", "")


def fetch(path, query, timeout):
    base, user, password = settings()
    url = base + path + (("?" + query) if query else "")
    req = urllib.request.Request(url, method="GET")
    if password:
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        req.add_header("Authorization", "Basic " + token)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        return e  # Ping Monitor's own 4xx/5xx is passed through
    except (urllib.error.URLError, OSError) as e:
        raise PingMonitorUnavailable("Ping Monitor is not responding.") from e


def rewrite_page(html):
    # Absolute icon/logo links would load SDS IT Tools' files: keep them relative.
    return (html.replace('"/static/img/', '"static/img/')
                .replace('"/favicon.ico"', '"favicon.ico"'))


@bp.route("")
@admin_required
def index():
    return render_template("ping_monitor.html")


@bp.route("/view/", defaults={"path": ""})
@bp.route("/view/<path:path>")
@admin_required
def view(path):
    if not ALLOWED.match(path):
        abort(404)
    query = request.query_string.decode()
    try:
        upstream = fetch(path, query, EXPORT_TIMEOUT if path == "api/export" else TIMEOUT)
    except PingMonitorUnavailable as e:
        if path.startswith("api/"):
            return {"error": str(e)}, 502
        return Response(render_template("ping_monitor_down.html", reason=str(e)), 502)

    headers = {h: upstream.headers[h] for h in PASS_HEADERS if upstream.headers.get(h)}
    status = upstream.status if hasattr(upstream, "status") else upstream.code
    if status == 401:  # wrong password in config.json: don't show a browser login box
        upstream.close()
        reason = "Ping Monitor refused the login saved in its config.json."
        if path.startswith("api/"):
            return {"error": reason}, 502
        return Response(render_template("ping_monitor_down.html", reason=reason), 502)

    if path == "":
        with upstream:
            html = upstream.read().decode("utf-8", "replace")
        return Response(rewrite_page(html), status, headers)

    def body():
        with upstream:
            for block in iter(lambda: upstream.read(64 * 1024), b""):
                yield block

    return Response(stream_with_context(body()), status, headers)
