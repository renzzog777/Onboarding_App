"""Reading spreadsheets (.xlsx/.xlsm with openpyxl, .xls with xlrd if
installed, .csv) into plain rows."""
import csv
import os

ALLOWED_EXTENSIONS = {"xlsx", "xlsm", "xls", "csv"}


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
