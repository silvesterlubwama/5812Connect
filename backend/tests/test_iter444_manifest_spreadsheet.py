"""iter444 — manifest spreadsheet export + photo manifest."""
import os
import io
import pytest
import requests
import openpyxl

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL") or os.environ.get("BASE_URL") or "http://localhost:8001"
ADMIN = {"identifier": "admin@5812uganda.org", "password": "Admin@5812"}


@pytest.fixture(scope="module")
def token():
    r = requests.post(f"{BASE_URL}/api/auth/login", json=ADMIN, timeout=30)
    assert r.status_code == 200, r.text[:200]
    return r.json()["token"]


@pytest.fixture(scope="module")
def headers(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def shipment(headers):
    r = requests.post(
        f"{BASE_URL}/api/shipments",
        json={"name": "TEST_iter444_xlsx", "dest_country": "Uganda", "target_ship_date": "2027-01-31"},
        headers=headers, timeout=30,
    )
    assert r.status_code in (200, 201), r.text[:200]
    sid = r.json()["id"]
    items = [
        {"name": "Nissan Hardbody pickup", "qty_needed": 1, "qty_acquired": 1, "weight_kg": 1500,
         "value_usd": 3200, "hs_code": "8704.21", "condition": "used",
         "description": "1998 Nissan Hardbody double cab, 2.7 diesel",
         "notes": "Engine no. TD27-445566, chassis D21-778899"},
        {"name": "Office chairs", "qty_needed": 6, "qty_acquired": 6, "weight_kg": 9.5,
         "value_usd": 25, "hs_code": "9401.30", "condition": "used", "description": "Mesh-back swivel chairs"},
    ]
    for it in items:
        rr = requests.post(f"{BASE_URL}/api/shipments/{sid}/items", json=it, headers=headers, timeout=30)
        assert rr.status_code in (200, 201), rr.text[:200]
    yield sid
    requests.delete(f"{BASE_URL}/api/shipments/{sid}", headers=headers, timeout=30)


def _sheet(headers, sid, qs=""):
    r = requests.get(f"{BASE_URL}/api/shipments/{sid}/manifest.xlsx{qs}", headers=headers, timeout=120)
    assert r.status_code == 200, r.text[:300]
    assert "spreadsheetml" in r.headers.get("content-type", "")
    return openpyxl.load_workbook(io.BytesIO(r.content))["Manifest"]


def test_xlsx_headers_and_rows(headers, shipment):
    ws = _sheet(headers, shipment)
    head = [c.value for c in ws[5]]
    for col in ("#", "Photo", "Item", "Description", "HS Code", "Condition", "Location", "Qty",
                "Unit kg", "Est. weight kg", "Unit USD", "Line value USD",
                "Engine / motor no.", "Chassis no.", "VIN", "PVoC", "Photo link"):
        assert col in head, f"{col} missing from {head}"
    names = [ws.cell(row=r, column=3).value for r in range(6, ws.max_row + 1)]
    assert "Nissan Hardbody pickup" in names
    assert "Office chairs" in names


def test_xlsx_numbers_are_numbers_and_totals_are_formulas(headers, shipment):
    ws = _sheet(headers, shipment)
    row = next(r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=3).value == "Office chairs")
    assert ws.cell(row=row, column=8).value == 6              # qty
    assert abs(float(ws.cell(row=row, column=9).value) - 9.5) < 0.01   # unit kg
    assert abs(float(ws.cell(row=row, column=11).value) - 25) < 0.01   # unit USD
    # line weight / value recalculate from the editable cells
    assert ws.cell(row=row, column=10).value == f"=H{row}*I{row}"
    assert ws.cell(row=row, column=12).value == f"=H{row}*K{row}"
    totals = next(r for r in range(6, ws.max_row + 1)
                  if str(ws.cell(row=r, column=3).value or "").startswith("TOTALS"))
    assert str(ws.cell(row=totals, column=8).value).startswith("=SUM(")
    assert str(ws.cell(row=totals, column=12).value).startswith("=SUM(")


def test_xlsx_carries_description_and_vehicle_numbers(headers, shipment):
    ws = _sheet(headers, shipment)
    row = next(r for r in range(6, ws.max_row + 1) if ws.cell(row=r, column=3).value == "Nissan Hardbody pickup")
    assert "double cab" in (ws.cell(row=row, column=4).value or "")
    assert ws.cell(row=row, column=13).value == "TD27-445566"
    assert ws.cell(row=row, column=14).value == "D21-778899"


def test_xlsx_photos_param_still_returns_a_sheet(headers, shipment):
    ws = _sheet(headers, shipment, "?photos=1")
    assert ws.max_row > 5


def test_xlsx_404_for_unknown_shipment(headers):
    r = requests.get(f"{BASE_URL}/api/shipments/sh_doesnotexist/manifest.xlsx", headers=headers, timeout=30)
    assert r.status_code == 404


def test_xlsx_requires_auth(shipment):
    r = requests.get(f"{BASE_URL}/api/shipments/{shipment}/manifest.xlsx", timeout=30)
    assert r.status_code in (401, 403)


def test_manifest_pdf_with_photos(headers, shipment):
    r = requests.get(f"{BASE_URL}/api/shipments/{shipment}/manifest.pdf?photos=1", headers=headers, timeout=120)
    assert r.status_code == 200, r.text[:300]
    assert r.content[:5] == b"%PDF-"
