# iter433: prices set at the till, and two deployments holding each other's backups.
import asyncio
import io
import os
import sys
import uuid

import pytest
from starlette.datastructures import Headers, UploadFile

sys.path.insert(0, "/app/backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv("/app/backend/.env")

from deps import raw_db  # noqa: E402
from org_context import org_bypass, set_current_org  # noqa: E402
from routers import sales as sales_router  # noqa: E402
from routers import backup_pairs as bp  # noqa: E402

GLOBAL_ORG = "c1f75976-4d8c-4958-8703-ff2ff0b3f7cf"
TAG = uuid.uuid4().hex[:6]
CAMPUS = f"loc_t_{TAG}"
OPEN_ITEM = f"prod_open_{TAG}"
FIXED_ITEM = f"prod_fixed_{TAG}"
CASHIER = {"id": f"usr_c_{TAG}", "role": "Staff", "name": "Esther", "email": f"es{TAG}@t.org",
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
                {"id": OPEN_ITEM, "name": "ZT Goat meat (kg)", "price": 20000, "currency": "UGX",
                 "stock": 50, "price_editable": True, "location_id": CAMPUS, "organization_id": GLOBAL_ORG},
                {"id": FIXED_ITEM, "name": "ZT Bottled water", "price": 1500, "currency": "UGX",
                 "stock": 50, "price_editable": False, "location_id": CAMPUS, "organization_id": GLOBAL_ORG},
            ])
    _run(_mk())
    set_current_org(GLOBAL_ORG)
    yield

    async def _rm():
        with org_bypass():
            await raw_db.products.delete_many({"id": {"$in": [OPEN_ITEM, FIXED_ITEM]}})
            await raw_db.locations.delete_many({"id": CAMPUS})
            sale_ids = [s["id"] for s in await raw_db.sales.find(
                {"location_id": CAMPUS}, {"_id": 0, "id": 1}).to_list(500)]
            await raw_db.sales.delete_many({"location_id": CAMPUS})
            await raw_db.finance_journal_entries.delete_many(
                {"source": "sale", "reference": {"$in": sale_ids}})
            await raw_db.backup_pairs.delete_many({"label": {"$regex": f"^zt{TAG}"}})
            await raw_db.backup_pair_snapshots.delete_many({"label": {"$regex": f"^zt{TAG}"}})
    _run(_rm())


def _sell(items):
    from routers.sales import SaleCreate
    payload = SaleCreate(items=items, payment_method="cash", total=sum(i["line_total"] for i in items),
                         subtotal=sum(i["line_total"] for i in items), location_id=CAMPUS)
    set_current_org(GLOBAL_ORG)
    return _run(sales_router.create_sale(payload, CASHIER))


def _line(pid, name, unit, listed, qty=1, edited=True):
    return {"product_id": pid, "name": name, "qty": qty, "unit_price": unit, "price": unit,
            "list_price": listed, "price_edited": edited, "line_total": unit * qty}


# ------------------------------------------------- prices set at the counter
def test_the_same_item_sells_twice_at_two_prices_on_one_receipt(shop):
    sale = _sell([
        _line(OPEN_ITEM, "ZT Goat meat (kg)", 18000, 20000, qty=2),
        _line(OPEN_ITEM, "ZT Goat meat (kg)", 20000, 20000, qty=1, edited=False),
    ])
    with org_bypass():
        stored = _run(raw_db.sales.find_one({"id": sale["id"]}, {"_id": 0}))
    assert len(stored["items"]) == 2, "the two prices were folded into one line"
    cut, full = stored["items"]
    assert cut["price_adjust_pct"] == -10.0        # 18,000 off a 20,000 list price
    assert full.get("price_adjust_pct", 0) == 0
    assert stored["total"] == 56000


def test_a_price_above_the_list_prints_as_a_mark_up(shop):
    sale = _sell([_line(OPEN_ITEM, "ZT Goat meat (kg)", 23000, 20000)])
    with org_bypass():
        stored = _run(raw_db.sales.find_one({"id": sale["id"]}, {"_id": 0}))
    assert stored["items"][0]["price_adjust_pct"] == 15.0
    assert stored["items"][0]["price_set_by"] == "Esther"


def test_a_fixed_price_item_cannot_be_discounted_at_the_till(shop):
    with pytest.raises(Exception) as err:
        _sell([_line(FIXED_ITEM, "ZT Bottled water", 500, 1500)])
    assert "can't be changed at the till" in str(err.value)


def test_an_untouched_sale_is_left_exactly_as_it_was(shop):
    sale = _sell([_line(FIXED_ITEM, "ZT Bottled water", 1500, 1500, qty=3, edited=False)])
    with org_bypass():
        stored = _run(raw_db.sales.find_one({"id": sale["id"]}, {"_id": 0}))
    assert "price_adjust_pct" not in stored["items"][0]
    assert stored["total"] == 4500


# ------------------------------------------------- two deployments, one arrangement
def test_pairing_hands_back_a_token_once_and_never_again(shop):
    pair = _run(bp.create_pair({"partner_url": "https://standby.example.org/", "label": f"zt{TAG}-standby"}, ADMIN))
    assert pair["token"] and len(pair["token"]) >= 20
    assert pair["partner_url"] == "https://standby.example.org"
    listed = _run(bp.list_pairs(ADMIN))
    mine = next(p for p in listed if p["id"] == pair["id"])
    assert "token" not in mine, "the shared secret came back out of the list"


def test_a_partner_address_must_be_a_real_address(shop):
    with pytest.raises(Exception) as err:
        _run(bp.create_pair({"partner_url": "standby.example.org"}, ADMIN))
    assert "starting with https" in str(err.value)


def test_the_second_side_can_be_set_up_with_the_same_token(shop):
    first = _run(bp.create_pair({"partner_url": "https://a.example.org", "label": f"zt{TAG}-a"}, ADMIN))
    second = _run(bp.create_pair({"partner_url": "https://b.example.org", "label": f"zt{TAG}-b",
                                  "token": first["token"]}, ADMIN))
    assert second["id"] != first["id"]
    with org_bypass():
        both = _run(raw_db.backup_pairs.find({"id": {"$in": [first["id"], second["id"]]}}, {"_id": 0}).to_list(2))
    assert len({p["token"] for p in both}) == 1, "the two sides ended up with different secrets"


def _archive_bytes() -> bytes:
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b'{"id": "x"}'
        info = tarfile.TarInfo("collections/products.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _upload(data: bytes):
    return UploadFile(filename="copy.tar.gz", file=io.BytesIO(data),
                      headers=Headers({"content-type": "application/gzip"}))


def test_a_partners_copy_is_accepted_and_held(shop):
    pair = _run(bp.create_pair({"partner_url": "https://a.example.org", "label": f"zt{TAG}-a"}, ADMIN))
    out = _run(bp.receive_backup(file=_upload(_archive_bytes()), label=f"zt{TAG}-a",
                                 organization_id=GLOBAL_ORG, backup_version="2",
                                 x_pair_token=pair["token"]))
    assert out["held"] is True and out["bytes"] > 0
    held = [s for s in _run(bp.list_snapshots(ADMIN)) if s["label"] == f"zt{TAG}-a"]
    assert held and held[0]["on_disk"] is True
    # The copy lives in the database's own file store, not on the pod's disk, so
    # it is still there after the container it landed in is gone.
    from bson import ObjectId
    with org_bypass():
        stored = _run(raw_db[f"{bp.GRIDFS_BUCKET}.files"].find_one({"_id": ObjectId(held[0]["gridfs_id"])}))
        assert stored and stored["length"] == out["bytes"]
        after = _run(raw_db.backup_pairs.find_one({"id": pair["id"]}, {"_id": 0}))
    assert after["last_receive_at"]
    _run(bp._bucket().delete(ObjectId(held[0]["gridfs_id"])))


def test_a_stranger_cannot_dump_files_on_the_standby(shop):
    _run(bp.create_pair({"partner_url": "https://a.example.org", "label": f"zt{TAG}-a"}, ADMIN))
    with pytest.raises(Exception) as err:
        _run(bp.receive_backup(file=_upload(_archive_bytes()), label=f"zt{TAG}-a",
                               organization_id=GLOBAL_ORG, backup_version="2",
                               x_pair_token="not-the-token-at-all-xxxxxxxx"))
    assert "isn't recognised" in str(err.value)
    with pytest.raises(Exception) as err:
        _run(bp.receive_backup(file=_upload(_archive_bytes()), label=f"zt{TAG}-a",
                               organization_id=GLOBAL_ORG, backup_version="2", x_pair_token=None))
    assert "Missing pairing token" in str(err.value)


def test_something_that_is_not_a_backup_is_refused(shop):
    pair = _run(bp.create_pair({"partner_url": "https://a.example.org", "label": f"zt{TAG}-a"}, ADMIN))
    with pytest.raises(Exception) as err:
        _run(bp.receive_backup(file=_upload(b"this is not an archive"), label=f"zt{TAG}-a",
                               organization_id=GLOBAL_ORG, backup_version="2",
                               x_pair_token=pair["token"]))
    assert "isn't a backup archive" in str(err.value)


def test_unpairing_leaves_nothing_behind(shop):
    pair = _run(bp.create_pair({"partner_url": "https://a.example.org", "label": f"zt{TAG}-a"}, ADMIN))
    assert _run(bp.remove_pair(pair["id"], ADMIN))["unpaired"] is True
    with pytest.raises(Exception):
        _run(bp.remove_pair(pair["id"], ADMIN))
