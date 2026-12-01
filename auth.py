"""IT Workspace login check, shared by the blueprints (app.py keeps its own
copy of the same rule for its routes)."""
from functools import wraps

from flask import jsonify, redirect, request, session, url_for


def admin_required(view):
    """Pages redirect to the IT Workspace login; JSON calls get a 401."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("is_admin"):
            if request.is_json or request.accept_mimetypes.best == "application/json":
                return jsonify(error="Log in to the IT Workspace again."), 401
            return redirect(url_for("admin_login", next=request.path))
        return view(*args, **kwargs)

    return wrapped
