# iter435: fix retest over the public URL — fractional stock, weighed totals,
# 0-weight refusal, price log tally, shipment/staff PDFs (timed).
import os
import time
import uuid

import pytest
import requests
from dotenv import load_dotenv

load_dotenv("/app/frontend/.env")
BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
SHIP = "sh_485669b943"
TAG = uuid.uuid4().hex[:6]
STATE = {"sales": []}


@pytest.fixture(scope="module")
def s():
    sess = requests.Session()
    r = sess.post(f"{BASE_URL}/api/auth/login",
                  json={"identifier": "admin@5812uganda.org", "password": "Admin@5812"}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"login failed {r.status_code}")
    tok = r.json().get("token") or r.json().get("access_token")
    if tok:
        sess.headers["Authorization"] = f"Bearer {tok}"
    yield sess
    for sid in STATE["sales"]:
        sess.delete(f"{BASE_URL}/api/sales/{sid}", timeout=30)
    if STATE.get("pid"):
        sess.delete(f"{BASE_URL}/api/products/{STATE['pid']}", timeout=30)


def _product(s):
    rows = s.get(f"{BASE_URL}/api/products", timeout=30).json()
    return next(p for p in rows if p["id"] == STATE["pid"])


def _sell(s, qty, unit_price=12000, total=None):
    item = {"product_id": STATE["pid"], "name": STATE["name"], "qty": qty, "unit_price": unit_price,
            "price": unit_price, "weighed": True, "unit_of_measure": "kg", "line_uid": uuid.uuid4().hex[:6],
            "line_total": round(qty * unit_price, 2), "subtotal": round(qty * unit_price, 2)}
    body = {"items": [item], "payment_method": "cash", "total": total if total is not None else round(qty * unit_price, 2),
            "subtotal": total if total is not None else round(qty * unit_price, 2),
            "location_id": STATE["loc"]}
    return s.post(f"{BASE_URL}/api/sales", json=body, timeout=30)


# fractional stock survives sale + edit
def test_01_create_weighed_product(s):
    STATE["name"] = f"TEST_Goat_{TAG}"
    r = s.post(f"{BASE_URL}/api/products", json={"name": STATE["name"], "price": 12000, "stock": 50,
                                                 "sold_by_weight": True, "unit_of_measure": "kg"}, timeout=30)
    assert r.status_code == 200, r.text
    d = r.json()
    STATE["pid"] = d["id"]
    STATE["loc"] = d.get("location_id") or ""
    assert d["sold_by_weight"] is True and float(d["stock"]) == 50


def test_02_sell_2_4_gives_47_6(s):
    r = _sell(s, 2.4)
    assert r.status_code == 200, r.text
    STATE["sales"].append(r.json()["id"])
    assert abs(float(r.json()["total"]) - 28800) < 0.01
    assert _product(s)["stock"] == 47.6


def test_03_edit_price_keeps_fraction(s):
    p = _product(s)
    body = {k: p[k] for k in ("name", "price", "stock", "sold_by_weight", "unit_of_measure") if k in p}
    body["price"] = 12500
    r = s.put(f"{BASE_URL}/api/products/{STATE['pid']}", json=body, timeout=30)
    assert r.status_code == 200, r.text
    assert float(r.json()["stock"]) == 47.6
    # restore price for the remaining checks
    body["price"] = 12000
    body["stock"] = 47.6
    s.put(f"{BASE_URL}/api/products/{STATE['pid']}", json=body, timeout=30)


def test_04_sell_1_1_ends_46_5(s):
    r = _sell(s, 1.1)
    assert r.status_code == 200, r.text
    STATE["sales"].append(r.json()["id"])
    assert _product(s)["stock"] == 46.5


# zero weight refused
def test_05_zero_weight_refused(s):
    r = _sell(s, 0)
    assert r.status_code == 400
    assert "weight" in r.json()["detail"].lower()
    assert _product(s)["stock"] == 46.5


# tampered till price → server reprices and totals follow
def test_06_tampered_total_recomputed(s):
    r = _sell(s, 1.5, unit_price=100, total=150)
    assert r.status_code == 200, r.text
    d = r.json()
    STATE["sales"].append(d["id"])
    assert abs(float(d["total"]) - 18000) < 0.01, d["total"]
    assert abs(float(d["items"][0]["line_total"]) - 18000) < 0.01


# price log: weighed rows + catalogue edits counted separately
def test_07_price_log(s):
    r = s.get(f"{BASE_URL}/api/price-changes", timeout=30)
    assert r.status_code == 200, r.text
    d = r.json()
    mine = [c for c in d["changes"] if c.get("product_id") == STATE["pid"]]
    kinds = {c["kind"] for c in mine}
    assert "weighed" in kinds and "catalogue" in kinds, kinds
    w = next(c for c in mine if c["kind"] == "weighed" and abs(float(c["qty"]) - 2.4) < 1e-6)
    assert float(w["new_price"]) == 12000
    assert all("catalogue_edits" in p for p in d["by_person"])


# PDFs (read only) — timed
@pytest.mark.parametrize("path", ["manifest.pdf", "commercial-invoice.pdf", "schematic.pdf", "labels.pdf"])
def test_08_shipment_pdfs(s, path):
    t = time.time()
    r = s.get(f"{BASE_URL}/api/shipments/{SHIP}/{path}", timeout=120)
    print(f"TIMING {path}: {time.time() - t:.1f}s status={r.status_code} bytes={len(r.content)}")
    assert r.status_code == 200, r.text[:300]
    assert r.content[:4] == b"%PDF"


def test_09_staff_pdf(s):
    t = time.time()
    r = s.get(f"{BASE_URL}/api/staff/directory.pdf", timeout=120)
    print(f"TIMING staff: {time.time() - t:.1f}s status={r.status_code}")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
