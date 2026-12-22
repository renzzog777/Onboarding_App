"""
ready_answers.py
Ready-made answers of the Advisor Assistant: common questions whose answer
was written and checked by IT. They are shown as buttons under the question
box and answered at once, without the AI model and without the waiting line.

  /admin/ready-answers            list, add
  /admin/ready-answers/<id>       edit
  /admin/ready-answers/<id>/delete

A typed question only gets a ready-made answer when its meaningful words are
the same as the saved question's, or as one of the "other ways to ask" IT
wrote. Similarity by embeddings was measured and rejected: "How do I
disconnect from the VPN?" scores closer to "How do I connect to the VPN?"
than real rewordings do.

Each answer can name the guide it comes from. When that guide's PDF is
replaced or deleted, the answer is hidden until IT reviews and saves it.

Import from a JSON file (list of {question, answer, aliases, guide}):
  python -m ready_answers import <file.json>
"""
import json
import re
import sys

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

import database as db
from auth import admin_required

MAX_QUESTION = 200
MAX_ANSWER = 4000
MAX_ALIASES = 20

# Words that don't change what is being asked. "not", "can", "where" and the
# like stay: they do.
FILLER = set("a an the to of in on for and i my me is it do does did how please with "
             "you we our this that am be".split())

bp = Blueprint("ready_answers", __name__, url_prefix="/admin/ready-answers")


def key(text):
    """The question's meaningful words, in any order: "How do I set up
    Passcode?" and "set up passcode" are the same question."""
    text = text.lower().replace("’", "'").replace("wi-fi", "wifi")
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text)
    return frozenset(w for w in words if w not in FILLER)


def aliases_of(row):
    return [line.strip() for line in row["aliases"].splitlines() if line.strip()]


def keys_of(question, aliases):
    return {k for k in (key(t) for t in (question, *aliases)) if k}


def status(row):
    """'shown', 'off', 'changed' (guide replaced since the last review) or
    'deleted' (guide removed)."""
    if not row["enabled"]:
        return "off"
    if row["resource_id"] is not None:
        if row["guide_title"] is None:
            return "deleted"
        if row["guide_sha"] != row["guide_sha_now"]:
            return "changed"
    return "shown"


def shown():
    return [r for r in db.list_ready_answers() if status(r) == "shown"]


def find(question):
    """The ready-made answer for a typed or clicked question, or None."""
    wanted = key(question)
    if not wanted:
        return None
    for row in shown():
        if wanted in keys_of(row["question"], aliases_of(row)):
            return row
    return None


# -------------------------------------------------------------- IT Workspace


def _clean(form):
    data = {
        "question": " ".join(form.get("question", "").split()),
        "answer": form.get("answer", "").replace("\r\n", "\n").strip(),
        "aliases": "\n".join(" ".join(a.split()) for a in form.get("aliases", "").splitlines() if a.strip()),
        "resource_id": int(form["resource_id"]) if form.get("resource_id", "").isdigit() else None,
        "enabled": 1 if form.get("enabled") else 0,
    }
    return data


def problem(data, answer_id=None):
    """Why this can't be saved, or None."""
    aliases = data["aliases"].splitlines()
    if not data["question"] or not data["answer"]:
        return "Write both the question and its answer."
    if len(data["question"]) > MAX_QUESTION or any(len(a) > MAX_QUESTION for a in aliases):
        return f"Questions can have at most {MAX_QUESTION} characters."
    if len(data["answer"]) > MAX_ANSWER:
        return f"The answer can have at most {MAX_ANSWER} characters."
    if len(aliases) > MAX_ALIASES:
        return f"Add at most {MAX_ALIASES} other ways to ask."
    if not key(data["question"]):
        return "The question needs at least one specific word."
    if data["resource_id"] is not None and not db.get_resource(data["resource_id"]):
        return "That guide no longer exists. Choose another one."
    mine = keys_of(data["question"], aliases)
    for row in db.list_ready_answers():
        if row["id"] != answer_id and mine & keys_of(row["question"], aliases_of(row)):
            return f"“{row['question']}” already answers one of these questions."
    return None


def _save(data, answer_id=None, by=""):
    guide = db.get_resource(data["resource_id"]) if data["resource_id"] is not None else None
    db.save_ready_answer(answer_id, **data, guide_sha=guide["sha256"] if guide else None, updated_by=by)


def _guides():
    return sorted((r for r in db.list_resources() if r["resource_type"] == "pdf"), key=lambda r: r["title"].lower())


def _actor():
    import users
    return users.actor()


@bp.route("", methods=["GET", "POST"])
@admin_required
def index():
    error, form = None, None
    if request.method == "POST":
        form = _clean(request.form)
        error = problem(form)
        if not error:
            _save(form, by=_actor())
            flash(f"Added “{form['question']}”.")
            return redirect(url_for("ready_answers.index"))
    rows = [(r, status(r)) for r in db.list_ready_answers()]
    return render_template("ready_answers.html", rows=rows, guides=_guides(), form=form, error=error,
                           max_question=MAX_QUESTION, max_answer=MAX_ANSWER), (400 if error else 200)


@bp.route("/<int:answer_id>", methods=["GET", "POST"])
@admin_required
def edit(answer_id):
    row = next((r for r in db.list_ready_answers() if r["id"] == answer_id), None)
    if not row:
        abort(404, description="Ready-made answer not found.")
    form, error = dict(row), None
    if request.method == "POST":
        form = _clean(request.form)
        error = problem(form, answer_id)
        if not error:
            _save(form, answer_id, by=_actor())
            flash(f"Saved “{form['question']}”.")
            return redirect(url_for("ready_answers.index"))
    return render_template("ready_answer_edit.html", row=row, state=status(row), guides=_guides(), form=form,
                           error=error, max_question=MAX_QUESTION, max_answer=MAX_ANSWER), (400 if error else 200)


@bp.post("/<int:answer_id>/delete")
@admin_required
def delete(answer_id):
    db.delete_ready_answer(answer_id)
    flash("Ready-made answer deleted.")
    return redirect(url_for("ready_answers.index"))


# ------------------------------------------------------------------- import


def import_file(path):
    """All or nothing: every entry is checked before any is saved."""
    with open(path, encoding="utf-8") as f:
        items = json.load(f)
    by_title = {r["title"]: r["id"] for r in db.list_resources()}
    ready, seen = [], {}
    for item in items:
        title = item.get("guide")
        if title and title not in by_title:
            raise SystemExit(f"No guide titled {title!r} (question: {item['question']!r}). Nothing imported.")
        data = {"question": item["question"].strip(), "answer": item["answer"].strip(),
                "aliases": "\n".join(item.get("aliases", [])), "resource_id": by_title.get(title), "enabled": 1}
        error = problem(data)
        for k in keys_of(data["question"], data["aliases"].splitlines()):
            if seen.setdefault(k, data["question"]) != data["question"]:
                error = error or f"“{seen[k]}” in the same file answers the same question."
        if error:
            raise SystemExit(f"{data['question']!r}: {error} Nothing imported.")
        ready.append(data)
    for data in ready:
        _save(data, by="import")
    print(f"Imported {len(ready)} ready-made answers.")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "import":
        raise SystemExit("Usage: python -m ready_answers import <file.json>")
    db.init_db()
    import_file(sys.argv[2])
