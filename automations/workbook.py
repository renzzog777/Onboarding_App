"""Reading spreadsheets (.xlsx/.xlsm with openpyxl, .xls with xlrd if
installed, .csv) into plain rows, plus a short summary for the Maestro page."""
import csv
import os

ALLOWED_EXTENSIONS = {"xlsx", "xlsm", "xls", "csv"}
PREVIEW_ROWS = 5


class WorkbookError(Exception):
    pass


def read_sheets(path):
    """Return {sheet name: list of rows (lists of cell values)}."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    try:
        if ext in ("xlsx", "xlsm"):
            import openpyxl

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)]
                        for ws in wb.worksheets}
            finally:
                wb.close()
        if ext == "xls":
            try:
                import xlrd
            except ImportError:
                raise WorkbookError("Old .xls files are not supported yet; save it as .xlsx.")
            book = xlrd.open_workbook(path)
            return {s.name: [s.row_values(i) for i in range(s.nrows)] for s in book.sheets()}
        if ext == "csv":
            with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
                return {"CSV": [row for row in csv.reader(f)]}
    except WorkbookError:
        raise
    except Exception as e:  # corrupt or password-protected files
        raise WorkbookError(f"Could not read the file ({e.__class__.__name__}).") from e
    raise WorkbookError("Unsupported file type.")


def _blank(row):
    return all(v is None or str(v).strip() == "" for v in row)


def _cell(v):
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v)


def summarize(path):
    """Per sheet: header row (first non-blank row), data row count and a
    few sample rows, for the page to show what was read."""
    out = []
    for name, rows in read_sheets(path).items():
        rows = [r for r in rows if not _blank(r)]
        if not rows:
            out.append({"name": name, "headers": [], "rows": 0, "preview": []})
            continue
        width = max(len(r) for r in rows)
        rows = [list(r) + [None] * (width - len(r)) for r in rows]
        header, data = rows[0], rows[1:]
        out.append({
            "name": name,
            "headers": [_cell(h) for h in header],
            "rows": len(data),
            "preview": [[_cell(v) for v in r] for r in data[:PREVIEW_ROWS]],
        })
    return out
