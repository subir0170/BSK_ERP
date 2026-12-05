import io
from django.http import HttpResponse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment


def export_queryset_to_excel_csv(filename_prefix, headers, rows):
    """
    Exports any ERP table directly to a styled native Microsoft Excel (.xlsx) file.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"

    # Styled Header Row
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center")

    # Data Rows
    for row in rows:
        ws.append([str(val) if val is not None else "" for val in row])

    # Auto-adjust column widths
    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val_len = len(str(cell.value or ""))
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[col_letter].width = min(max_len + 4, 45)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename_prefix}.xlsx"'
    return response


def parse_uploaded_excel_csv(uploaded_file):
    """
    Reads an uploaded native Excel (.xlsx) file and returns a list of dictionaries with lowercase stripped keys.
    """
    if not uploaded_file:
        return []

    try:
        wb = load_workbook(filename=io.BytesIO(uploaded_file.read()), data_only=True)
    except Exception:
        return []

    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)

    try:
        raw_headers = next(rows_iter)
    except StopIteration:
        return []

    headers = [str(h or "").strip().lower() for h in raw_headers]
    parsed_rows = []

    for row_vals in rows_iter:
        clean_row = {}
        for idx, header in enumerate(headers):
            if not header:
                continue
            val = row_vals[idx] if idx < len(row_vals) else ""
            clean_row[header] = str(val).strip() if val is not None else ""
        if any(clean_row.values()):
            parsed_rows.append(clean_row)

    return parsed_rows