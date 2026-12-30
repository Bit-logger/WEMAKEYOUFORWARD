"""The applicants of an employer as an Excel file."""
import io
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

COLUMNS = (("Name", 24), ("Email", 30), ("Job", 28), ("Stage", 14), ("Applied on", 13), ("Headline", 28), ("Location", 28),
           ("Experience", 40), ("Education", 40), ("Skills", 34), ("Match %", 10), ("Interview (UTC)", 18),
           ("Interview details", 34), ("Answers", 44), ("Cover note", 50), ("Feedback to applicant", 34), ("Private note", 34),
           ("CV uploaded", 12))
_NOT_ALLOWED = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")        # Excel files cannot hold these signs
MAX_CELL = 32000


def _values(c):
    span = lambda r: " - ".join(x for x in (r["start"], r["end"]) if x)       # noqa: E731
    history = "\n".join(f"{r['title']}, {r['company']}" + (f" ({span(r)})" if span(r) else "") for r in c["history"])
    education = "\n".join(", ".join(x for x in (r["qualification"], r["institution"], r["year"]) if x) for r in c["education"])
    return (c["name"], c["email"], c["job_title"], "Not selected" if c["stage"] == "Rejected" else c["stage"], c["applied_date"],
            c["title"], c["location"], history or c["experience"], education, ", ".join(map(str, c["skills"])), c["match"],
            c["interview_at"][:16].replace("T", " "), c["interview_details"],
            "\n".join(f"{a['q']} {a['a']}" for a in c["answers"]), c["cover_note"], c["feedback"], c["note"],
            "Yes" if c["has_cv"] else "No")


def workbook(candidates):
    """An .xlsx file in memory. Texts typed by applicants are stored as text, so "=..." never runs as a formula."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Applicants"
    sheet.append([name for name, _width in COLUMNS])
    for c in candidates:
        row = sheet.max_row + 1
        for column, value in enumerate(_values(c), start=1):
            cell = sheet.cell(row, column)
            if isinstance(value, str):
                cell.value = _NOT_ALLOWED.sub("", value)[:MAX_CELL]
                cell.data_type = "s"
            else:
                cell.value = value
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    for number, (_name, width) in enumerate(COLUMNS, start=1):
        sheet.column_dimensions[get_column_letter(number)].width = width
        head = sheet.cell(1, number)
        head.font, head.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F2A54")
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{sheet.max_row}"
    out = io.BytesIO()
    book.save(out)
    out.seek(0)
    return out
