"""
Shared xlsx report writer for the catalogue_data scripts.

Extracted per CLAUDE.md's ">3 files duplicated -> extract" rule: several
scripts had each hand-rolled the same "write a few sheets of tabular data to
an .xlsx, with a leading summary sheet" pattern
(``images_documents/scripts/run_full_oem_scout_to_excel.py``,
``build_excel_from_checkpoint.py``, ``build_sterngold_excel.py``,
``tier2_batch_scan.py``, ``run_tierc_document_sample.py``). New report
scripts use this; the existing ones migrate opportunistically.

Writes via ``openpyxl`` directly -- **no pandas** -- so this helper is
importable from every module's venv (``oem_families`` has openpyxl but not
pandas). No DB access, no network -- pure formatting.
"""
from pathlib import Path


def write_report(out_path, sheets, summary_rows=None, summary_sheet_name="summary"):
    """Write one .xlsx workbook.

    :param out_path: destination path (str or Path). Parent dirs are created.
    :param sheets: mapping ``{sheet_name: rows}`` where ``rows`` is a list of
        dicts. The column order is the union of keys in first-seen order
        across the sheet's rows; missing keys render blank. Sheets are written
        in insertion order.
    :param summary_rows: optional list of dicts written as a leading sheet
        (named ``summary_sheet_name``). Skipped when falsy.
    :param summary_sheet_name: name for the summary sheet.
    :returns: the ``Path`` written.
    :side effects: creates/overwrites the file at ``out_path``.
    """
    from openpyxl import Workbook

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    wb.remove(wb.active)  # drop the default empty sheet

    ordered = {}
    if summary_rows:
        ordered[summary_sheet_name] = list(summary_rows)
    for name, rows in sheets.items():
        ordered[name] = list(rows)

    for name, rows in ordered.items():
        ws = wb.create_sheet(title=str(name)[:31])  # openpyxl caps at 31 chars
        cols = []
        for r in rows:
            for k in r:
                if k not in cols:
                    cols.append(k)
        ws.append(cols)
        for r in rows:
            ws.append([_cell(r.get(c)) for c in cols])

    if not ordered:  # never leave a workbook with zero sheets
        wb.create_sheet(title="empty")

    wb.save(out_path)
    return out_path


def _cell(value):
    """Coerce a value to something openpyxl can store (str/int/float/bool/None)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def count_rows_by(rows, key, total_label="TOTAL"):
    """Return summary-sheet rows: one ``{key: value, "count": n}`` per distinct
    value of ``row[key]``, most common first, then a ``total_label`` row.
    Convenience for the common "counts by verdict / confidence / action"
    summary sheet.
    """
    from collections import Counter

    rows = list(rows)
    counts = Counter(r.get(key) for r in rows)
    out = [{key: v, "count": n} for v, n in counts.most_common()]
    out.append({key: total_label, "count": len(rows)})
    return out
