# iter434: weighed goods at the till, the price change log, the staff list, and
# the standby that only shouts.
import asyncio
import io
import sys
import uuid
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers import backup_pairs as bp  # noqa: E402
from routers import price_log  # noqa: E402
from routers import products as products_router  # noqa: E402
from routers import sales as sales_router  # noqa: E402
from routers import staff_directory  # noqa: E402

GLOBAL_ORG = "c1f75976-4d8c-4958-8703-ff2ff0b3f7cf"
TAG = uuid.uuid4().hex[:6]
CAMPUS = f"loc_w_{TAG}"
MEAT = f"prod_meat_{TAG}"
SODA = f"prod_soda_{TAG}"
CASHIER = {"id": f"usr_c_{TAG}", "role": "Staff", "name": "Esther", "email": f"es{TAG}@t.org",
           "organization_id": GLOBAL_ORG, "location_id": CAMPUS}
MANAGER = {"id": f"usr_m_{TAG}", "role": "Manager", "name": "Grace", "email": f"gr{TAG}@t.org",
           "organization_id": GLOBAL_ORG, "location_id": CAMPUS}
ADMIN = {"id": f"usr_a_{TAG}", "role": "system_admin", "name": "Root", "email": f"ro{TAG}@t.org",
         "organization_id": GLOBAL_ORG, "location_id": CAMPUS}


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


@pytest.fixture
def shop():
    async def _mk():
        with org_bypass():
            await raw_db.locations.insert_one({"id": CAMPUS, "name": "Farm Shop", "organization_id": GLOBAL_ORG})
            await raw_db.products.insert_many([
                {"id": MEAT, "name": "ZT Goat meat", "price": 12000, "currency": "UGX", "stock": 500,
                 "sold_by_weight": True, "unit_of_measure": "kg", "price_editable": True,
                 "location_id": CAMPUS, "organization_id": GLOBAL_ORG},
                {"id": SODA, "name": "ZT Soda", "price": 2000, "currency": "UGX", "stock": 50,
                 "location_id": CAMPUS, "organization_id": GLOBAL_ORG},
            ])
            await raw_db.users.insert_many([
                {**MANAGER, "title": "Shop Manager", "department": "Retail", "status": "active",
                 "responsibilities": "Runs the farm shop and the till floats"},
                {**CASHIER, "title": "Cashier", "status": "active", "responsibilities": ""},
            ])
    _run(_mk())
    set_current_org(GLOBAL_ORG)
    yield

    async def _rm():
        with org_bypass():
            await raw_db.products.delete_many({"id": {"$in": [MEAT, SODA]}})
            await raw_db.locations.delete_many({"id": CAMPUS})
            sale_ids = [s["id"] for s in await raw_db.sales.find(
                {"location_id": CAMPUS}, {"_id": 0, "id": 1}).to_list(500)]
            await raw_db.sales.delete_many({"location_id": CAMPUS})
            await raw_db.finance_journal_entries.delete_many(
                {"source": "sale", "reference": {"$in": sale_ids}})
            await raw_db.users.delete_many({"id": {"$in": [MANAGER["id"], CASHIER["id"]]}})
            await raw_db.price_changes.delete_many({"location_id": CAMPUS})
            await raw_db.backup_pairs.delete_many({"label": {"$regex": f"^zt{TAG}"}})
    _run(_rm())


def _sale(items, total):
    return sales_router.SaleCreate(items=items, total=total, payment_method="cash", location_id=CAMPUS)


# ---- weighed goods -------------------------------------------------------

def test_a_weight_typed_in_prices_the_line_off_the_catalogue(shop):
    sale = _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2.4, "unit_price": 12000,
         "weighed": True, "unit_of_measure": "kg", "line_total": 28800},
    ], 28800), CASHIER))
    line = sale["items"][0]
    assert line["unit_price"] == 12000
    assert line["line_total"] == 28800, "2.4kg at 12,000 should come to 28,800"
    assert line["unit_of_measure"] == "kg"


def test_a_till_price_on_a_weighed_line_is_still_the_price_charged(shop):
    sale = _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2.0, "unit_price": 10000,
         "weighed": True, "unit_of_measure": "kg", "price_edited": True, "line_total": 20000},
    ], 20000), CASHIER))
    line = sale["items"][0]
    assert line["unit_price"] == 10000, "the counter price must survive"
    assert line["price_adjust_pct"] == -16.7


def test_an_item_not_sold_by_weight_cannot_be_weighed(shop):
    with pytest.raises(Exception) as err:
        _run(sales_router.create_sale(_sale([
            {"product_id": SODA, "name": "ZT Soda", "qty": 1.5, "unit_price": 2000,
             "weighed": True, "unit_of_measure": "kg", "line_total": 3000},
        ], 3000), CASHIER))
    assert "isn't sold by weight" in str(err.value)


def test_a_weighed_line_needs_an_actual_weight(shop):
    with pytest.raises(Exception) as err:
        _run(sales_router.create_sale(_sale([
            {"product_id": MEAT, "name": "ZT Goat meat", "qty": 0, "unit_price": 12000,
             "weighed": True, "unit_of_measure": "kg", "line_total": 0},
        ], 0), CASHIER))
    assert "weight" in str(err.value)


# ---- the price log -------------------------------------------------------

def test_the_log_shows_what_the_till_set_and_what_was_weighed(shop):
    _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 3, "unit_price": 9000,
         "weighed": True, "unit_of_measure": "kg", "price_edited": True, "line_total": 27000},
    ], 27000), CASHIER))
    _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 1, "unit_price": 12000,
         "weighed": True, "unit_of_measure": "kg", "line_total": 12000},
    ], 12000), CASHIER))
    out = _run(price_log.list_price_changes(location_id=CAMPUS, current_user=MANAGER))
    kinds = [c["kind"] for c in out["changes"]]
    assert "till_price" in kinds and "weighed" in kinds
    till = next(c for c in out["changes"] if c["kind"] == "till_price")
    assert till["old_price"] == 12000 and till["new_price"] == 9000
    assert till["changed_by_name"] == "Esther"
    assert out["by_person"][0]["person"] == "Esther"
    assert out["by_person"][0]["given_away"] == 9000, "3kg at 3,000 less than list"


def test_a_catalogue_price_edit_is_logged_too(shop):
    _run(products_router.update_product(MEAT, products_router.ProductUpdate(price=15000), MANAGER))
    out = _run(price_log.list_price_changes(location_id=CAMPUS, kind="catalogue", current_user=MANAGER))
    assert out["count"] == 1
    row = out["changes"][0]
    assert row["old_price"] == 12000 and row["new_price"] == 15000
    assert row["change_pct"] == 25.0
    assert row["changed_by_name"] == "Grace"


# ---- the staff list ------------------------------------------------------

def test_the_staff_list_carries_titles_and_responsibilities(shop):
    out = _run(staff_directory.staff_directory(location_id=CAMPUS, current_user=MANAGER))
    names = {s["name"]: s for s in out["staff"]}
    assert "Grace" in names and "Esther" in names
    assert names["Grace"]["title"] == "Shop Manager"
    assert names["Grace"]["responsibilities"].startswith("Runs the farm shop")


def test_the_staff_list_prints(shop):
    res = _run(staff_directory.staff_directory_pdf(location_id=CAMPUS, current_user=MANAGER))
    chunks = []

    async def _drain():
        async for c in res.body_iterator:
            chunks.append(c)

    _run(_drain())
    body = b"".join(chunks)
    assert body[:5] == b"%PDF-", "that is not a PDF"
    assert len(body) > 1000


# ---- the standby that only shouts ---------------------------------------

def test_two_silent_checks_email_the_admins_and_nothing_switches_over(shop):
    pair = _run(bp.create_pair({"partner_url": "https://standby.invalid", "label": f"zt{TAG}-s"}, ADMIN))

    class Boom:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, *a, **k): raise RuntimeError("connection refused")

    sent = AsyncMock()
    with patch("httpx.AsyncClient", lambda *a, **k: Boom()), \
         patch("email_helpers.send_notification_email", sent):
        first = _run(bp.check_partners())
        assert first["alerted"] == 0, "one blip must stay quiet"
        second = _run(bp.check_partners())
    assert second["alerted"] >= 1, "the second miss should shout"
    body = sent.call_args[0][2]
    assert "Nothing has" in body and "switched over by itself" in body
    with org_bypass():
        after = _run(raw_db.backup_pairs.find_one({"id": pair["id"]}, {"_id": 0}))
    assert after["missed_checks"] == 2
    assert after["enabled"] is True, "the pairing itself must not be disabled"


def test_the_partner_coming_back_clears_the_alarm(shop):
    pair = _run(bp.create_pair({"partner_url": "https://standby.invalid", "label": f"zt{TAG}-s2"}, ADMIN))
    with org_bypass():
        _run(raw_db.backup_pairs.update_one({"id": pair["id"]}, {"$set": {"missed_checks": 3}}))

    class Fine:
        status_code = 200

    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, *a, **k): return Fine()

    with patch("httpx.AsyncClient", lambda *a, **k: Client()), \
         patch("email_helpers.send_notification_email", AsyncMock()):
        out = _run(bp.check_partners())
    assert out["recovered"] >= 1
    with org_bypass():
        after = _run(raw_db.backup_pairs.find_one({"id": pair["id"]}, {"_id": 0}))
    assert after["missed_checks"] == 0 and not after["last_check_error"]


# ---- fractional stock and honest totals ---------------------------------

def test_weighed_stock_keeps_its_fractions_through_an_edit(shop):
    _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2.4, "unit_price": 12000,
         "weighed": True, "unit_of_measure": "kg", "line_total": 28800},
    ], 28800), CASHIER))
    after_sale = _run(products_router.list_products(location_id=CAMPUS, current_user=MANAGER))
    meat = next(p for p in after_sale if p["id"] == MEAT)
    assert meat["stock"] == 497.6, "the half kilos must survive the API"
    # A catalogue edit used to write the rounded number back and lose them.
    _run(products_router.update_product(MEAT, products_router.ProductUpdate(price=12500), MANAGER))
    _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 1.1, "unit_price": 12500,
         "weighed": True, "unit_of_measure": "kg", "line_total": 13750},
    ], 13750), CASHIER))
    with org_bypass():
        doc = _run(raw_db.products.find_one({"id": MEAT}, {"_id": 0, "stock": 1}))
    assert round(float(doc["stock"]), 2) == 496.5


def test_a_faked_weighed_price_cannot_leave_the_total_lying(shop):
    sale = _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2, "unit_price": 1,
         "weighed": True, "unit_of_measure": "kg", "line_total": 2},
    ], 2), CASHIER))
    assert sale["items"][0]["unit_price"] == 12000
    assert sale["total"] == 24000, "the receipt total has to follow the catalogue price"


def test_voiding_a_sale_takes_its_price_changes_out_of_the_log(shop):
    sale = _run(sales_router.create_sale(_sale([
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2, "unit_price": 9000,
         "weighed": True, "unit_of_measure": "kg", "price_edited": True, "line_total": 18000},
    ], 18000), CASHIER))
    before = _run(price_log.list_price_changes(location_id=CAMPUS, current_user=MANAGER))
    assert before["count"] == 1
    _run(sales_router.undo_sale(sale["id"], CASHIER))
    after = _run(price_log.list_price_changes(location_id=CAMPUS, current_user=MANAGER))
    assert after["count"] == 0, "a voided receipt must not keep counting against the cashier"


def test_a_weighed_write_off_can_be_half_a_kilo(shop):
    out = _run(products_router.record_stock_movement(
        MEAT, {"delta": -0.5, "reason": "loss", "notes": "trimmings", "location_id": CAMPUS}, MANAGER))
    assert out["after"] == 499.5
    with pytest.raises(Exception) as err:
        _run(products_router.record_stock_movement(
            SODA, {"delta": -0.5, "reason": "loss", "location_id": CAMPUS}, MANAGER))
    assert "whole number" in str(err.value)


# ---- the payslip prints twice -------------------------------------------

def test_a_payslip_prints_an_employee_copy_and_a_signable_office_copy():
    import io

    from pypdf import PdfReader

    from routers import hr as hr_router

    slip = {
        "id": f"ps_zt_{TAG}", "staff_name": "Esther Nakato", "period": "2026-11",
        "status": "paid", "currency": "UGX", "gross_salary": 900000, "allowances": 100000,
        "deductions": 75000, "net_salary": 925000, "organization_id": GLOBAL_ORG,
        "line_items": [{"description": "Basic pay", "amount": 900000}],
    }
    with org_bypass():
        _run(raw_db.hr_payslips.insert_one(dict(slip)))
    try:
        pdf = _run(hr_router._generate_payslip_pdf_bytes(slip["id"]))
        reader = PdfReader(io.BytesIO(pdf))
        assert len(reader.pages) == 2, "a payslip has to come out as two pages"
        first = reader.pages[0].extract_text()
        second = reader.pages[1].extract_text()
        assert "EMPLOYEE COPY" in first.upper()
        assert "OFFICE COPY" in second.upper()
        assert "Received by" in second and "Paid by" in second, "the office copy must be signable"
        assert "Received by" not in first, "the employee's own copy needs no signature lines"
        for page in (first, second):
            assert "925,000" in page.replace("\u00a0", " "), "both copies must carry the same net pay"
    finally:
        with org_bypass():
            _run(raw_db.hr_payslips.delete_many({"id": slip["id"]}))


# ---- the month's slips in one print run, and the signed copies back ------

def _slip_doc(name: str, period: str = "2026-11") -> dict:
    return {
        "id": f"ps_zt_{TAG}_{name[:3].lower()}", "staff_name": name, "period": period,
        "status": "paid", "currency": "UGX", "gross_salary": 500000, "allowances": 0,
        "deductions": 0, "net_salary": 500000, "organization_id": GLOBAL_ORG,
        "location_id": CAMPUS, "line_items": [{"description": "Basic pay", "amount": 500000}],
    }


@pytest.fixture
def two_slips():
    from routers import hr as hr_router
    docs = [_slip_doc("Esther Nakato"), _slip_doc("Grace Akello")]
    with org_bypass():
        _run(raw_db.hr_payslips.insert_many([dict(d) for d in docs]))
    yield hr_router, docs
    with org_bypass():
        _run(raw_db.hr_payslips.delete_many({"id": {"$in": [d["id"] for d in docs]}}))


def test_one_button_prints_the_whole_month_two_pages_a_person(two_slips):
    import io

    from pypdf import PdfReader

    hr_router, docs = two_slips
    res = _run(hr_router.print_payslips_pdf(period="2026-11", location_id=CAMPUS, current_user=ADMIN))
    reader = PdfReader(io.BytesIO(res.body))
    assert len(reader.pages) == 4, "two people, two pages each"
    assert res.headers["X-Slips-Printed"] == "2"
    # Alphabetical, so one person's pair is never split across another's.
    assert "Esther" in reader.pages[0].extract_text()
    assert "Esther" in reader.pages[1].extract_text()
    assert "Grace" in reader.pages[2].extract_text()
    assert "OFFICE COPY" in reader.pages[3].extract_text().upper()


def test_printing_a_month_with_nothing_in_it_says_so(two_slips):
    hr_router, _ = two_slips
    with pytest.raises(Exception) as err:
        _run(hr_router.print_payslips_pdf(period="1999-01", location_id=CAMPUS, current_user=ADMIN))
    assert "No payslips" in str(err.value)


def test_a_signed_copy_goes_back_on_the_slip_and_can_come_off_again(two_slips):
    from fastapi import UploadFile

    hr_router, docs = two_slips
    slip_id = docs[0]["id"]
    from starlette.datastructures import Headers
    scan = UploadFile(filename="signed.pdf", file=io.BytesIO(b"%PDF-1.4 signed by hand"),
                      headers=Headers({"content-type": "application/pdf"}))
    out = _run(hr_router.upload_signed_payslip(slip_id, file=scan, current_user=MANAGER))
    entry = out["signed_copy"]
    assert entry["url"] and entry["bytes"] > 0
    assert entry["uploaded_by_name"] == "Grace"
    with org_bypass():
        after = _run(raw_db.hr_payslips.find_one({"id": slip_id}, {"_id": 0, "signed_copy": 1, "signed_at": 1}))
    assert len(after["signed_copy"]) == 1 and after["signed_at"]

    _run(hr_router.remove_signed_payslip(slip_id, entry["id"], MANAGER))
    with org_bypass():
        cleared = _run(raw_db.hr_payslips.find_one({"id": slip_id}, {"_id": 0, "signed_copy": 1, "signed_at": 1}))
    assert cleared.get("signed_copy") == [] and not cleared.get("signed_at")


def test_only_a_pdf_or_a_photo_can_be_filed_as_the_signed_copy(two_slips):
    from fastapi import UploadFile

    hr_router, docs = two_slips
    from starlette.datastructures import Headers
    bad = UploadFile(filename="notes.txt", file=io.BytesIO(b"not a scan"),
                     headers=Headers({"content-type": "text/plain"}))
    with pytest.raises(Exception) as err:
        _run(hr_router.upload_signed_payslip(docs[0]["id"], file=bad, current_user=MANAGER))
    assert "PDF or a photo" in str(err.value)
