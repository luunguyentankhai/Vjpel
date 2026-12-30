"""Runs INSIDE the task container: print an Excel file with cell addresses. argv: path sheet start_row limit"""

import sys

import openpyxl

path, only, start, limit = sys.argv[1], sys.argv[2].strip(), int(sys.argv[3] or 1), int(sys.argv[4])
formulas = openpyxl.load_workbook(path)
values = openpyxl.load_workbook(path, data_only=True)
if only and only not in formulas.sheetnames:
    sys.exit(f"không có sheet {only!r}; các sheet: {formulas.sheetnames}")

print("Các sheet:", " | ".join(f"{s.title} ({s.dimensions}, {s.sheet_state})" for s in formulas.worksheets))
used = 0
for sheet in [formulas[only]] if only else formulas.worksheets:
    print(f"\n## {sheet.title}")
    if sheet.merged_cells.ranges:
        print("Ô gộp:", ", ".join(sorted(map(str, sheet.merged_cells.ranges))))
    if hidden := [k for k, d in sheet.column_dimensions.items() if d.hidden]:
        print("Cột ẩn từ:", ", ".join(hidden))
    for row in sheet.iter_rows(min_row=start):
        cells = []
        for cell in row:
            if cell.value is None and not cell.comment:
                continue
            value = values[sheet.title][cell.coordinate].value
            if cell.data_type == "f":
                text = f"{getattr(cell.value, 'text', cell.value)} → {value!r}"
            elif hasattr(value, "isoformat"):
                text = value.isoformat()
            else:
                text = repr(value)
            if cell.comment:
                text += f" [ghi chú: {cell.comment.text}]"
            cells.append(f"{cell.coordinate}={text}")
        if not cells:
            continue
        number = row[0].row
        line = ("(ẩn) " if sheet.row_dimensions[number].hidden else "") + " | ".join(cells)
        used += len(line) + 1
        if used > limit and used > len(line) + 1:  # always print one row, so paging moves on
            print(f'...CÒN NỮA: gọi lại read_excel với sheet="{sheet.title}", start_row="{number}"')
            sys.exit()
        print(line)
