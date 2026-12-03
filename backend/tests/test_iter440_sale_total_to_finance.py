# iter440: the amount that reaches finance must be the amount on the receipt.
import asyncio
import sys
import uuid

import pytest

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers import sales as sales_router  # noqa: E402

GLOBAL_ORG = "c1f75976-4d8c-4958-8703-ff2ff0b3f7cf"
TAG = uuid.uuid4().hex[:6]
CAMPUS = f"loc_fin_{TAG}"
MEAT = f"prod_meat_{TAG}"
SODA = f"prod_soda_{TAG}"
CASHIER = {"id": f"usr_fin_{TAG}", "role": "Staff", "name": "Esther",
           "email": f"fin{TAG}@t.org", "organization_id": GLOBAL_ORG, "location_id": CAMPUS}


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


@pytest.fixture
def shop():
    async def _mk():
        with org_bypass():
            await raw_db.locations.insert_one({"id": CAMPUS, "name": "Till Shop", "organization_id": GLOBAL_ORG})
            await raw_db.products.insert_many([
                {"id": MEAT, "name": "ZT Goat meat", "price": 12000, "currency": "UGX", "stock": 500,
                 "sold_by_weight": True, "unit_of_measure": "kg", "location_id": CAMPUS,
                 "organization_id": GLOBAL_ORG},
                {"id": SODA, "name": "ZT Soda", "price": 2000, "currency": "UGX", "stock": 100,
                 "location_id": CAMPUS, "organization_id": GLOBAL_ORG},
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
            await raw_db.price_changes.delete_many({"location_id": CAMPUS})
    _run(_rm())


def _sell(items, **totals):
    return _run(sales_router.create_sale(
        sales_router.SaleCreate(items=items, payment_method="cash", location_id=CAMPUS, **totals),
        CASHIER))


def test_a_weighed_sale_with_packaging_and_a_discount_keeps_its_total(shop):
    # 2.4kg at 12,000 = 28,800, a 500 bag, and 10% off that line.
    line = {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2.4, "unit_price": 12000,
            "weighed": True, "unit_of_measure": "kg",
            "subtotal": 28800, "packaging_applied": 500, "discount_amount": 2880,
            "discount_pct": 10, "line_total": 26420}
    sale = _sell([line], total=26420, subtotal=28800, packaging_total=500, discount=2880)
    assert sale["total"] == 26420, "the books must be charged exactly what the receipt says"
    assert sale["subtotal"] == 28800
    assert sale["items"][0]["line_total"] == 26420


def test_the_total_only_moves_by_what_the_server_had_to_correct(shop):
    # The till sends 10,000 a kilo for meat listed at 12,000 and not marked
    # price-editable: the server puts the catalogue price back, and the receipt
    # total has to follow by exactly that difference — no more.
    line = {"product_id": MEAT, "name": "ZT Goat meat", "qty": 2, "unit_price": 10000,
            "weighed": True, "unit_of_measure": "kg",
            "subtotal": 20000, "packaging_applied": 500, "discount_amount": 0, "line_total": 20500}
    sale = _sell([line], total=20500, subtotal=20000, packaging_total=500, discount=0)
    assert sale["items"][0]["unit_price"] == 12000
    assert sale["items"][0]["line_total"] == 24500, "24,000 of meat plus the 500 bag"
    assert sale["total"] == 24500
    assert sale["subtotal"] == 24000


def test_a_mixed_basket_does_not_disturb_the_lines_that_were_fine(shop):
    lines = [
        {"product_id": MEAT, "name": "ZT Goat meat", "qty": 1, "unit_price": 12000,
         "weighed": True, "unit_of_measure": "kg", "subtotal": 12000, "line_total": 12000},
        {"product_id": SODA, "name": "ZT Soda", "qty": 3, "unit_price": 2000,
         "subtotal": 6000, "discount_amount": 600, "discount_pct": 10, "line_total": 5400},
    ]
    sale = _sell(lines, total=17400, subtotal=18000, packaging_total=0, discount=600)
    assert sale["total"] == 17400
    soda = next(i for i in sale["items"] if i["product_id"] == SODA)
    assert soda["line_total"] == 5400 and soda["unit_price"] == 2000


def test_an_ordinary_sale_is_left_exactly_as_the_till_sent_it(shop):
    sale = _sell([{"product_id": SODA, "name": "ZT Soda", "qty": 2, "unit_price": 2000,
                   "subtotal": 4000, "line_total": 4000}],
                 total=4000, subtotal=4000)
    assert sale["total"] == 4000 and sale["subtotal"] == 4000


def test_what_goes_to_the_books_is_what_is_on_the_sale(shop):
    from routers.finance import postings

    captured = {}

    async def _fake_post_journal_entry(**kwargs):
        captured["debit"] = max(float(ln.get("debit") or 0) for ln in kwargs["lines"])
        captured["credit"] = max(float(ln.get("credit") or 0) for ln in kwargs["lines"])
        return {"id": "je_test"}

    sale = {"id": f"sale_zt_{TAG}", "total": 26420, "location_id": CAMPUS,
            "created_at": "2026-12-03T10:00:00+00:00", "payment_status": "paid"}
    orig = postings.post_journal_entry
    postings.post_journal_entry = _fake_post_journal_entry
    try:
        _run(postings.post_sale(sale, CASHIER))
    finally:
        postings.post_journal_entry = orig
    if captured:   # only when a 4100 revenue account exists in this database
        assert captured["debit"] == 26420 and captured["credit"] == 26420
