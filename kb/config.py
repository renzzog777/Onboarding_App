"""Knowledge base paths. Read through the module (config.KB_DB) at call
time so tests can monkeypatch them; env vars carry them to the worker
subprocess (see worker.spawn)."""
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DATA_DIR = os.environ.get("KB_DATA_DIR") or os.path.join(BASE_DIR, "data")
TUTORIALS_DIR = os.environ.get("KB_TUTORIALS_DIR") or os.path.join(BASE_DIR, "uploads", "tutorials")
IT_DOCS_DIR = os.environ.get("KB_IT_DOCS_DIR") or os.path.join(BASE_DIR, "uploads", "it_docs")

KB_DB = os.path.join(DATA_DIR, "kb.db")
KB_IT_DB = os.path.join(DATA_DIR, "kb_it.db")
KB_DIR = os.path.join(DATA_DIR, "kb")
MD_DIR = os.path.join(KB_DIR, "md")
MD_IT_DIR = os.path.join(KB_DIR, "md_it")
LOCK_FILE = os.path.join(KB_DIR, "worker.lock")
LOG_FILE = os.path.join(KB_DIR, "worker.log")

# Below this many extracted characters per page a PDF is treated as
# scanned/image-only (real guides: 329-857 chars/page).
MIN_CHARS_PER_PAGE = 50
MAX_MARKDOWN_BYTES = 1_000_000  # editor limit


# Two separate knowledge bases, each with its own database, Markdown folder
# and uploaded files - nothing is shared, so neither chat bot can ever
# answer from the other one's documents:
#   tutorials  the advisors' assistant (Tutorials and Chat Bot page)
#   it         the IT department's chat bot (IT Workspace)
TUTORIALS, IT = "tutorials", "it"
COLLECTIONS = (TUTORIALS, IT)


def _check(col):
    if col not in COLLECTIONS:
        raise ValueError(f"Unknown knowledge base: {col!r}")
    return col


def db_path(col=TUTORIALS):
    return KB_DB if _check(col) == TUTORIALS else KB_IT_DB


def md_dir(col=TUTORIALS):
    return MD_DIR if _check(col) == TUTORIALS else MD_IT_DIR


def source_dir(col=TUTORIALS):
    """Where the uploaded originals (PDF, or MD for IT) are kept."""
    return TUTORIALS_DIR if _check(col) == TUTORIALS else IT_DOCS_DIR


def md_path(resource_id, col=TUTORIALS):
    return os.path.join(md_dir(col), f"{int(resource_id)}.md")
