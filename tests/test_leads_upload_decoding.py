import csv
import io


def _parse(content: bytes):
    # Mirrors the decoding in app/api/leads_upload.py.
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))


def test_excel_bom_does_not_corrupt_first_column():
    rows = _parse("\ufeffcustomer_id,phone_number\nc1,9999999991\n".encode("utf-8"))
    assert list(rows[0]) == ["customer_id", "phone_number"]


def test_quoted_multiline_cell_stays_one_row():
    rows = _parse(b'customer_id,name\nc1,"line one\nline two"\nc2,Bela\n')
    assert len(rows) == 2
    assert rows[0]["name"] == "line one\nline two"
