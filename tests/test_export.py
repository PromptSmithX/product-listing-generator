import csv
import json
from io import BytesIO, StringIO

import pytest
from openpyxl import load_workbook

from app.services.export import COLUMNS, render_csv, render_json, render_xlsx, sanitize_cell


@pytest.mark.parametrize("value", ["=1+1", "+cmd", "-2", "@sum", "   =1", "\tplain", "\rplain", "\nplain", " \t=1", "\u2003+1"])
def test_formula_cells(value):
    assert sanitize_cell(value) == "'" + value


@pytest.mark.parametrize("value", ["0001", "ordinary text", "  ordinary", "", "a\nparagraph"])
def test_ordinary_cells_unchanged(value):
    assert sanitize_cell(value) == value


def row():
    return dict(sku="00001", image_filename="=bad.png", title='A "quote", title',
                description="First paragraph\nSecond paragraph, café", tags=["tag one", "tag two"],
                marketplace="general-en", language="en-US", status="approved", created_by="+name",
                updated_at="2026-12-04", warnings=["@warning"])


def test_csv_bom_rfc_quotes_multiline_and_all_fields():
    source = row()
    encoded = render_csv([source], tag_delimiter=" | ")
    assert encoded.startswith(b"\xef\xbb\xbf")
    parsed = list(csv.DictReader(StringIO(encoded.decode("utf-8-sig"), newline="")))
    assert parsed[0]["description"] == source["description"]
    assert parsed[0]["title"] == source["title"]
    assert parsed[0]["sku"] == "00001"
    assert parsed[0]["image_filename"] == "'=bad.png"
    assert parsed[0]["created_by"] == "'+name"
    assert parsed[0]["warnings"] == "'@warning"
    assert parsed[0]["tags"] == "tag one | tag two"
    assert source["image_filename"] == "=bad.png"
    assert b'"A ""quote"", title"' in encoded


def test_xlsx_explicit_text_and_zero_sku():
    book = load_workbook(BytesIO(render_xlsx([row()])))
    cells = list(book.active.rows)
    assert cells[1][0].value == "00001"
    assert cells[1][1].value == "'=bad.png"
    assert all(c.data_type == "s" for c in cells[1])
    book.close()


def test_json_tags_warnings_arrays_and_no_extra_keys():
    source = row()
    source["secret"] = "private"
    decoded = json.loads(render_json([source]))[0]
    assert set(decoded) == set(COLUMNS)
    assert decoded["tags"] == ["tag one", "tag two"]
    assert decoded["warnings"] == ["@warning"]
    assert decoded["image_filename"] == "=bad.png"
