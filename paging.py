"""Long lists are shown in pages of 25."""
from flask import request

PER_PAGE = 25


def number(name="page"):
    """The page asked for in the address; 1 when it is not a sensible number."""
    raw = request.args.get(name, "")
    return max(1, int(raw)) if raw.isascii() and raw.isdigit() and len(raw) < 6 else 1


def page_of(rows, find=None, size=PER_PAGE):
    """(rows of the page asked for, its number, number of pages). With find(row): the page that has this row."""
    pages = max(1, -(-len(rows) // size))
    at = next((i for i, row in enumerate(rows) if find(row)), None) if find else None
    page = min(number(), pages) if at is None else at // size + 1
    return rows[(page - 1) * size:page * size], page, pages
