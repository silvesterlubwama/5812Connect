"""Every price that moved — who moved it, where, and by how much.

Three things write here: a price typed in at the till, a weighed item priced off
the scale reading, and a catalogue price edited in Products. Managers read the
week back out of `GET /api/price-changes`.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends

from deps import db, get_campus_filter, require_manager

router = APIRouter(prefix="/api", tags=["prices"])


async def log_price_event(kind: str, *, user: dict, product_id: str = "", product_name: str = "",
                          old_price: float = 0, new_price: float = 0, location_id: str = "",
                          variant_id: Optional[str] = None, sale_id: str = "",
                          qty: Optional[float] = None, unit: str = "", note: str = "") -> None:
    """kind: till_price | weighed | catalogue."""
    old_price = float(old_price or 0)
    new_price = float(new_price or 0)
    await db.price_changes.insert_one({
        "id": f"pch_{datetime.now(timezone.utc).strftime('%H%M%S%f')}{(product_id or '')[-4:]}",
        "kind": kind,
        "product_id": product_id,
        "product_name": product_name,
        "variant_id": variant_id,
        "old_price": old_price,
        "new_price": new_price,
        "change_pct": round(((new_price - old_price) / old_price) * 1000) / 10 if old_price > 0 else 0,
        "qty": qty,
        "unit": unit,
        "sale_id": sale_id,
        "location_id": location_id or "",
        "changed_by": user.get("id", ""),
        "changed_by_name": user.get("name", "") or user.get("email", ""),
        "note": note,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })


@router.get("/price-changes")
async def list_price_changes(start: Optional[str] = None, end: Optional[str] = None,
                             location_id: Optional[str] = None, kind: Optional[str] = None,
                             current_user: dict = Depends(require_manager)):
    """The week's price changes, newest first, with a per-person tally.

    Defaults to the last 7 days. Managers only — a cashier cannot read back who
    gave what away.
    """
    today = datetime.now(timezone.utc)
    start = (start or (today - timedelta(days=7)).strftime("%Y-%m-%d"))[:10]
    end = (end or today.strftime("%Y-%m-%d"))[:10]
    query: dict = {"voided": {"$ne": True}, "created_at": {"$gte": f"{start}T00:00:00", "$lte": f"{end}T23:59:59.999999"}}
    campus = await get_campus_filter(current_user)
    if location_id:
        query["location_id"] = location_id
    elif campus.get("location_id"):
        query["location_id"] = campus["location_id"]
    if kind:
        query["kind"] = kind

    rows = await db.price_changes.find(query, {"_id": 0}).sort("created_at", -1).to_list(2000)

    by_person: dict = {}
    for r in rows:
        who = r.get("changed_by_name") or "Unknown"
        p = by_person.setdefault(who, {"person": who, "changes": 0, "catalogue_edits": 0, "given_away": 0.0, "added": 0.0})
        p["changes"] += 1
        # Money only counts where money actually crossed the counter. A catalogue
        # edit changes a shelf price, not a takings figure, so it is counted but
        # never added to the shillings.
        if r.get("kind") == "catalogue":
            p["catalogue_edits"] += 1
            continue
        moved = (float(r.get("new_price") or 0) - float(r.get("old_price") or 0)) * float(r.get("qty") or 1)
        if moved < 0:
            p["given_away"] += -moved
        else:
            p["added"] += moved
    for p in by_person.values():
        p["given_away"] = round(p["given_away"], 2)
        p["added"] = round(p["added"], 2)

    return {
        "start": start, "end": end, "count": len(rows),
        "by_person": sorted(by_person.values(), key=lambda p: -p["changes"]),
        "changes": rows,
    }
