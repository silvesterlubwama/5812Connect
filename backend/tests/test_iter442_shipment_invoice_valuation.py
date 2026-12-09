# iter442: shipment invoices valued at the lowest price a used thing went out at.
import asyncio
import sys
import uuid

import pytest

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers.shipments_pkg import invoices  # noqa: E402

GLOBAL_ORG = "c1f75976-4d8c-4958-8703-ff2ff0b3f7cf"
TAG = uuid.uuid4().hex[:6]
OLD_SHIP = f"sh_old_{TAG}"
NEW_SHIP = f"sh_new_{TAG}"
ADMIN = {"id": f"usr_sh_{TAG}", "role": "system_admin", "name": "Root",
         "email": f"sh{TAG}@t.org", "organization_id": GLOBAL_ORG}


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


@pytest.fixture
def shipments():
    with org_bypass():
        _run(raw_db.shipments.insert_many([
            # What these things went out at before — the lowest of each is the guide.
            {"id": OLD_SHIP, "name": f"ZT 2024 container {TAG}", "organization_id": GLOBAL_ORG,
             "items": [
                 {"id": "a1", "name": "Office chair", "condition": "used", "qty_acquired": 4, "value_usd": 25},
                 {"id": "a2", "name": "office  CHAIR", "condition": "used", "qty_acquired": 2, "value_usd": 12},
                 {"id": "a3", "name": "Mattress", "condition": "used", "qty_acquired": 1, "value_usd": 30},
                 {"id": "a4", "name": "Printer", "condition": "new", "qty_acquired": 1, "value_usd": 200},
             ]},
            {"id": NEW_SHIP, "name": f"ZT 2026 container {TAG}", "organization_id": GLOBAL_ORG,
             "packing_units": [],
             "items": [
                 {"id": "b1", "name": "Office chair", "condition": "used", "qty_acquired": 6, "value_usd": 60},
                 {"id": "b2", "name": "Mattress", "condition": "used", "qty_acquired": 2, "value_usd": 20},
                 {"id": "b3", "name": "Laptop", "condition": "new", "qty_acquired": 1, "value_usd": 900},
                 {"id": "b4", "name": "Garden hose", "condition": "used", "qty_acquired": 1, "value_usd": 15},
             ]},
        ]))
    set_current_org(GLOBAL_ORG)
    yield
    with org_bypass():
        _run(raw_db.shipments.delete_many({"id": {"$in": [OLD_SHIP, NEW_SHIP]}}))
        _run(raw_db.shipment_invoices.delete_many({"shipment_id": {"$in": [OLD_SHIP, NEW_SHIP]}}))


def test_a_check_only_run_changes_nothing_but_shows_the_lowest_price(shipments):
    out = _run(invoices.value_used_items(NEW_SHIP, apply=False, current_user=ADMIN))
    assert out["applied"] is False
    chairs = next(c for c in out["changed"] if c["name"] == "Office chair")
    assert chairs["was"] == 60 and chairs["now"] == 12, "the lowest chair ever declared was 12"
    assert chairs["based_on"] == f"ZT 2024 container {TAG}"
    with org_bypass():
        untouched = _run(raw_db.shipments.find_one({"id": NEW_SHIP}, {"_id": 0, "items": 1}))
    assert untouched["items"][0]["value_usd"] == 60, "a check must not write anything"


def test_new_goods_and_lines_already_at_the_bottom_are_left_alone(shipments):
    out = _run(invoices.value_used_items(NEW_SHIP, apply=False, current_user=ADMIN))
    touched = {c["name"] for c in out["changed"]}
    assert "Laptop" not in touched, "new goods keep their price"
    assert "Mattress" not in touched, "20 is already under the 30 it went out at"
    assert "Garden hose" in out["no_previous_price"], "nothing to go on for a first-time item"


def test_applying_the_valuation_writes_it_and_says_where_it_came_from(shipments):
    _run(invoices.value_used_items(NEW_SHIP, apply=True, current_user=ADMIN))
    with org_bypass():
        doc = _run(raw_db.shipments.find_one({"id": NEW_SHIP}, {"_id": 0, "items": 1}))
    chair = next(i for i in doc["items"] if i["id"] == "b1")
    assert chair["value_usd"] == 12
    assert chair["valued_from"] == f"ZT 2024 container {TAG}" and chair["valued_at"]
    # Running it twice must not keep dropping the price.
    again = _run(invoices.value_used_items(NEW_SHIP, apply=True, current_user=ADMIN))
    assert again["changed"] == []


def test_the_invoice_is_built_from_what_is_packed_and_adds_up(shipments):
    inv = _run(invoices.build_invoice(NEW_SHIP, current_user=ADMIN))
    assert inv["currency"] == "USD" and inv["status"] == "draft"
    assert inv["number"].startswith("CI-")
    assert len(inv["lines"]) == 4
    chair = next(ln for ln in inv["lines"] if ln["description"] == "Office chair")
    assert chair["qty"] == 6 and chair["line_total_usd"] == round(chair["unit_value_usd"] * 6, 2)
    assert inv["total_usd"] == round(sum(ln["line_total_usd"] for ln in inv["lines"]), 2)
    assert inv["total_qty"] == 10

    # Rebuilding keeps the same invoice number rather than issuing a new one.
    again = _run(invoices.build_invoice(NEW_SHIP, current_user=ADMIN))
    assert again["number"] == inv["number"]


def test_an_edited_line_is_re_totalled_on_the_server(shipments):
    inv = _run(invoices.build_invoice(NEW_SHIP, current_user=ADMIN))
    lines = inv["lines"]
    lines[0]["unit_value_usd"] = 5
    lines[0]["line_total_usd"] = 999999      # a client figure must not be trusted
    saved = _run(invoices.update_invoice(NEW_SHIP, {"lines": lines}, current_user=ADMIN))
    assert saved["lines"][0]["line_total_usd"] == round(5 * saved["lines"][0]["qty"], 2)
    assert saved["total_usd"] == round(sum(ln["line_total_usd"] for ln in saved["lines"]), 2)


def test_an_invoice_cannot_be_emptied_or_fetched_before_it_exists(shipments):
    with pytest.raises(Exception) as err:
        _run(invoices.get_invoice(OLD_SHIP, current_user=ADMIN))
    assert "No invoice built" in str(err.value)

    _run(invoices.build_invoice(NEW_SHIP, current_user=ADMIN))
    with pytest.raises(Exception) as err2:
        _run(invoices.update_invoice(NEW_SHIP, {"lines": []}, current_user=ADMIN))
    assert "at least one line" in str(err2.value)


def test_the_invoice_prints(shipments):
    _run(invoices.build_invoice(NEW_SHIP, current_user=ADMIN))
    res = _run(invoices.invoice_pdf(NEW_SHIP, current_user=ADMIN))
    chunks = []

    async def _drain():
        async for c in res.body_iterator:
            chunks.append(c)

    _run(_drain())
    body = b"".join(chunks)
    assert body[:5] == b"%PDF-"
    assert len(body) > 1000
