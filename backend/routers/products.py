"""Product CRUD + variant management — extracted from financial.py"""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel
from deps import db, get_current_user, get_campus_filter, is_system_admin, require_sales_view, default_creation_location, logger
from datetime import datetime, timezone
from typing import Optional, List
import uuid

from routers.product_scope import (
    availability_query, resolve_for_store, is_shared, stock_at, stock_field, stores_for,
    locations_from_campus_filter,
)

router = APIRouter(prefix="/api", tags=["products"], dependencies=[Depends(require_sales_view)])


# ---------- Helpers ----------
COUNTRY_TO_CODE = {
    "uganda": "UG", "kenya": "KE", "usa": "US", "united states": "US",
    "haiti": "HT", "thailand": "TH",
}


def _country_code(country: str) -> str:
    if not country:
        return "XX"
    return COUNTRY_TO_CODE.get(country.strip().lower(), country[:2].upper())


def _abbr(name: str) -> str:
    if not name:
        return "XXX"
    words = [w for w in name.replace(":", " ").replace("/", " ").split() if w and not w.isdigit()]
    if not words:
        return "XXX"
    if len(words) == 1:
        return words[0][:3].upper()
    return ("".join(w[0] for w in words[:3]) + words[-1][:1]).upper()[:3] or "XXX"


def _can_issue_barcodes(user: dict) -> bool:
    """Admins, directors, and managers may issue / change product barcodes."""
    if is_system_admin(user):
        return True
    role = (user.get("role") or "").lower()
    return role in {"admin", "system_admin", "executive director", "director", "adviser",
                    "manager", "leader", "coordinator"}


async def _generate_variant_barcode(product_location_id: str, variant_num: int) -> str:
    """Generate a 58:12-prefixed barcode for a variant.
    Format: 5812-{COUNTRY}{ABBR}-{DDMMYY}-V{NN}-{NNNN}
    Uses an atomic per-day-per-product-location counter for uniqueness."""
    loc = None
    if product_location_id:
        loc = await db.locations.find_one(
            {"id": product_location_id},
            {"_id": 0, "country": 1, "code": 1, "name": 1}
        )
    country_code = _country_code(loc.get("country") if loc else "")
    if loc and loc.get("code"):
        abbr = _abbr(loc["code"])
    elif loc and loc.get("name"):
        abbr = _abbr(loc["name"])
    else:
        abbr = "XXX"
    today = datetime.now(timezone.utc)
    date_tag = today.strftime("%d%m%y")
    counter_key = f"variant_barcode_{product_location_id or 'NOLOC'}_{date_tag}"
    counter = await db.counters.find_one_and_update(
        {"_id": counter_key},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    seq = (counter or {}).get("seq", 1)
    return f"5812-{country_code}{abbr}-{date_tag}-V{variant_num:02d}-{seq:04d}"


class ProductCreate(BaseModel):
    name: str; description: Optional[str] = None; price: float = 0; currency: str = "UGX"; stock: float = 0
    category: Optional[str] = None; sku: Optional[str] = None; reorder_level: int = 5; location_id: Optional[str] = None
    has_variants: bool = False; product_type: Optional[str] = None; variants: Optional[List[dict]] = None
    # Bulk discount tiers — list of {min_qty, discount_pct} sorted by min_qty asc
    qty_discount_tiers: Optional[List[dict]] = None
    max_discount_pct: Optional[float] = 20
    # Security checkpoint flag — if true, the receipt exit-scan denies departure
    # until a supervisor approves. See routers/security_checkpoint.py:receipt_exit_scan.
    is_exit_restricted: bool = False
    # iter-marketplace-resource: link a POS/marketplace product to a bookable
    # resource. When a sale of this product lands, `create_sale` writes a row
    # into `bookings` so the staff booking dialog's `check_booking_conflict`
    # naturally blocks that slot — no separate reconciliation needed.
    resource_id: Optional[str] = None
    # iter-marketplace-tickets: link a product to a paid public event. Each
    # sold unit becomes an `event_ticket` row so families walking in can just
    # buy at the door and get a scannable ticket.
    event_id: Optional[str] = None
    # iter319: publish to the public Shop tab. Opt-in — nothing is exposed
    # to anonymous visitors unless a staffer ticks this.
    sell_online: bool = False
    # iter320: public shop gallery — ordered list of image URLs, first is the cover.
    images: List[str] = []
    # iter391 shared products: one catalogue entry several stores can sell.
    # `is_universal` = every store; `store_ids` = named stores. Stock is then
    # counted per store in `store_stock`, and a store may override the price.
    is_universal: bool = False
    store_ids: Optional[List[str]] = None
    store_stock: Optional[dict] = None
    store_prices: Optional[dict] = None
    # iter417 livestock/lifecycle: this product becomes another one after a set
    # time — brooder chicks become 4-week broilers, at a different price. Each
    # intake becomes a dated batch that a nightly cron moves on when due.
    grows_into_product_id: Optional[str] = None
    grow_after_days: Optional[int] = None
    grow_ratio: Optional[float] = 1
    # iter418 restaurant: this is cooked to order, so it goes to the kitchen on
    # a ticket rather than straight off the shelf.
    is_kitchen_item: bool = False
    # iter424 — a produce item lives through stages kept as variants (chicks →
    # broilers) and its stock comes in as dated batches.
    is_produce: bool = False
    # Weighed or haggled-over goods: the cashier sets the price at the till.
    price_editable: bool = False
    # Sold by weight or measure: `price` is per unit_of_measure and the till
    # works the line out from the weight the cashier types in.
    sold_by_weight: bool = False
    unit_of_measure: Optional[str] = "kg"
    prep_station: Optional[str] = None

class ProductUpdate(BaseModel):
    name: Optional[str] = None; description: Optional[str] = None; price: Optional[float] = None
    currency: Optional[str] = None; sku: Optional[str] = None
    stock: Optional[float] = None; category: Optional[str] = None; reorder_level: Optional[int] = None; location_id: Optional[str] = None
    has_variants: Optional[bool] = None; product_type: Optional[str] = None
    variants: Optional[List[dict]] = None
    qty_discount_tiers: Optional[List[dict]] = None
    max_discount_pct: Optional[float] = None
    is_exit_restricted: Optional[bool] = None
    resource_id: Optional[str] = None
    event_id: Optional[str] = None
    sell_online: Optional[bool] = None
    images: Optional[List[str]] = None
    is_universal: Optional[bool] = None
    store_ids: Optional[List[str]] = None
    store_stock: Optional[dict] = None
    store_prices: Optional[dict] = None
    grows_into_product_id: Optional[str] = None
    grow_after_days: Optional[int] = None
    grow_ratio: Optional[float] = None
    is_kitchen_item: Optional[bool] = None
    prep_station: Optional[str] = None
    is_produce: Optional[bool] = None
    price_editable: Optional[bool] = None
    sold_by_weight: Optional[bool] = None
    unit_of_measure: Optional[str] = None

# ========== PRODUCTS ==========

def _guard_shared(product: dict) -> None:
    """Variants add a second stock dimension that nothing downstream handles,
    so a product cannot be both shared and variant-based."""
    if is_shared(product) and product.get("has_variants"):
        raise HTTPException(
            status_code=400,
            detail="A product with variants can't be shared across stores yet — keep it to one store, or drop the variants.",
        )


def _seed_store_stock(product: dict) -> None:
    """First time a product becomes shared, move its single on-hand count into
    its home store so nothing looks like it evaporated."""
    if not is_shared(product):
        return
    per_store = dict(product.get("store_stock") or {})
    if not per_store:
        home = product.get("location_id") or ""
        if home:
            per_store[home] = float(product.get("stock") or 0)
    product["store_stock"] = per_store


@router.get("/products")
async def list_products(location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Products this user may see.

    `location_id` narrows to one store and resolves each row to that store's own
    stock and price, so the POS grid keeps reading plain `stock` and `price`.
    Shared products appear for every store they serve, and a product saved with
    no store at all is treated as available everywhere (it used to fall outside
    every campus filter and disappear).
    """
    campus = await get_campus_filter(current_user)
    allowed = locations_from_campus_filter(campus)
    query = availability_query(allowed, location_id or "")
    rows = await db.products.find(query, {"_id": 0}).sort("name", 1).to_list(500)
    return [resolve_for_store(p, location_id or "") for p in rows]

async def _start_batch_if_growing(product: dict, qty: float, current_user: dict, note: str,
                                  supplier: str = "", variant_id: str = None) -> None:
    """Stock arriving for a product that grows on (chicks → broilers) starts its
    own dated batch, so the clock runs from when THESE birds came in (iter417).
    The supplier travels with it, so one hatchery's run can be set against
    another's later (iter420)."""
    if qty <= 0:
        return
    produce_stage = bool(product.get("is_produce") and variant_id)
    if not produce_stage and not (product.get("grows_into_product_id") and product.get("grow_after_days")):
        return
    try:
        from routers.stock_lifecycle import BatchCreate, create_batch
        await create_batch(BatchCreate(product_id=product["id"], qty=qty,
                                       location_id=product.get("location_id") or None,
                                       supplier=supplier or "",
                                       variant_id=variant_id if produce_stage else None,
                                       note=note), current_user)
    except Exception as ex:
        logger.error(f"[grow] could not start a batch for {product.get('id')}: {ex}")


@router.post("/products")
async def create_product(data: ProductCreate, current_user: dict = Depends(get_current_user)):
    doc = {"id": f"prod_{str(uuid.uuid4())[:8]}", **data.model_dump(), "created_at": datetime.now(timezone.utc).isoformat()}
    doc["location_id"] = default_creation_location(current_user, doc.get("location_id"))
    _guard_shared(doc)
    _seed_store_stock(doc)
    await db.products.insert_one(doc); doc.pop("_id", None)
    await _start_batch_if_growing(doc, float(doc.get("stock") or 0), current_user, "Opening stock")
    return doc

@router.put("/products/{product_id}")
async def update_product(product_id: str, data: ProductUpdate, current_user: dict = Depends(get_current_user)):
    update_data = {k: v for k, v in data.model_dump().items() if v is not None}
    existing = await db.products.find_one({"id": product_id}, {"_id": 0}) or {}
    _guard_shared({**existing, **update_data})
    # If product has variants, main stock is derived from variant totals
    if update_data.get("has_variants") and update_data.get("variants"):
        update_data["stock"] = sum(int(v.get("stock", 0) or 0) for v in update_data["variants"])
    if "is_universal" in update_data or "store_ids" in update_data:
        merged = {**existing, **update_data}
        _seed_store_stock(merged)
        update_data["store_stock"] = merged.get("store_stock") or {}
    await db.products.update_one({"id": product_id}, {"$set": update_data})
    # A catalogue price edit goes in the price log so a manager can see it next
    # to what the tills did that week.
    if "price" in update_data and float(update_data["price"] or 0) != float(existing.get("price") or 0):
        try:
            from routers.price_log import log_price_event
            await log_price_event("catalogue", user=current_user, product_id=product_id,
                                  product_name=existing.get("name") or update_data.get("name") or "",
                                  old_price=existing.get("price") or 0, new_price=update_data["price"],
                                  location_id=existing.get("location_id") or "")
        except Exception as ex:
            logger.warning(f"[prices] catalogue price not logged for {product_id}: {ex}")
    return await db.products.find_one({"id": product_id}, {"_id": 0})

@router.delete("/products/{product_id}")
async def delete_product(product_id: str, current_user: dict = Depends(get_current_user)):
    await db.products.delete_one({"id": product_id}); return {"message": "Product deleted"}

# ========== PRODUCT VARIANTS + BARCODES ==========

@router.post("/products/{product_id}/variants")
async def add_product_variant(product_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Add a variant to a product (size, color, etc.)."""
    product = await db.products.find_one({"id": product_id}, {"_id": 0})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    if product.get("variants") is None:
        await db.products.update_one({"id": product_id}, {"$set": {"variants": []}})
    variant_num = len(product.get("variants") or []) + 1
    # Use manually entered barcode if provided, else auto-generate 5812-* prefixed
    manual_barcode = (data.get("barcode") or "").strip()
    if manual_barcode:
        if not _can_issue_barcodes(current_user):
            raise HTTPException(status_code=403, detail="Only admins, directors, and managers can set product barcodes manually")
        barcode = manual_barcode
    else:
        barcode = await _generate_variant_barcode(product.get("location_id", ""), variant_num)
    variant = {
        "id": f"var_{uuid.uuid4().hex[:6]}",
        "name": data.get("name", ""),
        "type": data.get("type", ""),
        "value": data.get("value", ""),
        "price": float(data.get("price", 0)),
        "stock": int(data.get("stock", 0)),
        "sku": data.get("sku", ""),
        "barcode": barcode,
        "barcode_auto_generated": not bool(manual_barcode),
        # Pack conversion: 1 variant = N base units (e.g. 1 tray of 30 eggs)
        "units_per_pack": int(data.get("units_per_pack", 1)) or 1,
        # Optional packaging cost (e.g. physical egg tray = UGX 500)
        "packaging_cost": float(data.get("packaging_cost", 0) or 0),
        "packaging_label": data.get("packaging_label", "") or "",
        # Produce stages (iter424): how long this stage runs before it becomes
        # the next one. Empty means it does not grow on.
        "grow_after_days": int(data.get("grow_after_days") or 0) or None,
        "grows_into_variant_id": data.get("grows_into_variant_id") or None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.products.update_one({"id": product_id}, {
        "$push": {"variants": variant},
        "$set": {"has_variants": True, "updated_at": datetime.now(timezone.utc).isoformat()},
    })
    return variant


@router.put("/products/{product_id}/variants/{variant_id}")
async def update_product_variant(product_id: str, variant_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Update a variant. Barcode changes require admin/director/manager."""
    allowed = {"name", "type", "value", "price", "stock", "sku", "barcode",
               "units_per_pack", "packaging_cost", "packaging_label"}
    if "barcode" in data and not _can_issue_barcodes(current_user):
        raise HTTPException(status_code=403, detail="Only admins, directors, and managers can change product barcodes")
    update_fields = {f"variants.$.{k}": v for k, v in data.items() if k in allowed}
    if not update_fields:
        raise HTTPException(status_code=400, detail="No valid fields")
    if "barcode" in data:
        update_fields["variants.$.barcode_auto_generated"] = False
    await db.products.update_one({"id": product_id, "variants.id": variant_id}, {"$set": update_fields})
    product = await db.products.find_one({"id": product_id}, {"_id": 0})
    return next((v for v in (product.get("variants") or []) if v["id"] == variant_id), None)


@router.delete("/products/{product_id}/variants/{variant_id}")
async def delete_product_variant(product_id: str, variant_id: str, current_user: dict = Depends(get_current_user)):
    await db.products.update_one({"id": product_id}, {"$pull": {"variants": {"id": variant_id}}})
    # Check if any variants remain
    product = await db.products.find_one({"id": product_id}, {"_id": 0, "variants": 1})
    if not product.get("variants"):
        await db.products.update_one({"id": product_id}, {"$set": {"has_variants": False}})
    return {"message": "Variant deleted"}


@router.post("/products/{product_id}/generate-barcodes")
async def generate_product_barcodes(product_id: str, force: bool = False, current_user: dict = Depends(get_current_user)):
    """Auto-generate 5812-* barcodes for all variants of a product.
    By default only fills variants that have no barcode (or a non-5812 one).
    Pass `?force=true` to regenerate fresh barcodes for ALL variants (useful after
    a barcode collision or printer mis-print). Only admins, directors, and
    managers may issue barcodes."""
    if not _can_issue_barcodes(current_user):
        raise HTTPException(status_code=403, detail="Only admins, directors, and managers can issue product barcodes")
    product = await db.products.find_one({"id": product_id}, {"_id": 0})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    if not product.get("location_id"):
        raise HTTPException(status_code=400, detail="Set product location/campus first — the barcode prefix derives from it.")
    updated = 0
    for i, v in enumerate(product.get("variants") or []):
        needs_new = force or (not v.get("barcode") or not str(v.get("barcode")).startswith("5812-"))
        if needs_new:
            barcode = await _generate_variant_barcode(product["location_id"], i + 1)
            await db.products.update_one(
                {"id": product_id, "variants.id": v["id"]},
                {"$set": {"variants.$.barcode": barcode, "variants.$.barcode_auto_generated": True}}
            )
            updated += 1
    return {"message": f"Generated {updated} barcodes", "format": "5812-{COUNTRY}{ABBR}-{DDMMYY}-V{NN}-{NNNN}", "force": force}



@router.get("/products/{product_id}/barcode-labels")
async def get_barcode_labels(product_id: str, current_user: dict = Depends(get_current_user)):
    """Generate printable barcode SVGs for product variants."""
    import barcode
    from barcode.writer import SVGWriter
    import io
    product = await db.products.find_one({"id": product_id}, {"_id": 0})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    labels = []
    for v in (product.get("variants") or []):
        code = v.get("barcode") or v.get("sku") or v.get("id", "")
        try:
            bc = barcode.get("code128", code, writer=SVGWriter())
            buf = io.BytesIO()
            bc.write(buf)
            svg = buf.getvalue().decode()
            labels.append({"variant_id": v["id"], "name": v.get("name", ""), "barcode": code, "price": v.get("price", 0), "svg": svg})
        except Exception as e:
            labels.append({"variant_id": v.get("id", ""), "name": v.get("name", ""), "barcode": code, "error": str(e)})
    # Also generate for the main product if no variants
    if not product.get("variants"):
        code = product.get("sku") or product["id"]
        try:
            bc = barcode.get("code128", code, writer=SVGWriter())
            buf = io.BytesIO(); bc.write(buf)
            labels.append({"variant_id": "main", "name": product["name"], "barcode": code, "price": product.get("price", 0), "svg": buf.getvalue().decode()})
        except Exception as e:
            labels.append({"variant_id": "main", "name": product["name"], "barcode": code, "error": str(e)})
    return {"product_name": product["name"], "labels": labels}



# ========== STOCK MOVEMENTS (Odoo-style audit trail) ==========

@router.post("/products/{product_id}/stock-movement")
async def record_stock_movement(product_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Adjust stock with an audit-trail record.
    Body: { delta (int, +inbound/-outbound), reason (purchase|sale|adjustment|transfer|return|count|loss),
            variant_id?, notes?, reference? (e.g. sale_id, PO number) }"""
    product = await db.products.find_one({"id": product_id}, {"_id": 0})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    try:
        delta = float(data.get("delta", 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="delta must be a number")
    if not product.get("sold_by_weight") and delta != int(delta):
        raise HTTPException(status_code=400, detail="delta must be a whole number for items counted in pieces")
    if not product.get("sold_by_weight"):
        delta = int(delta)
    if delta == 0:
        raise HTTPException(status_code=400, detail="delta cannot be 0")
    reason = (data.get("reason") or "adjustment").strip()
    if reason not in {"purchase", "sale", "adjustment", "transfer", "return", "count", "loss", "initial"}:
        raise HTTPException(status_code=400, detail="invalid reason")
    variant_id = data.get("variant_id")
    if variant_id:
        variant = next((v for v in (product.get("variants") or []) if v.get("id") == variant_id), None)
        if not variant:
            raise HTTPException(status_code=404, detail="Variant not found")
        before = float(variant.get("stock", 0) or 0)
        after = before + delta
        if after < 0:
            raise HTTPException(status_code=400, detail=f"Insufficient variant stock ({before} on hand)")
        await db.products.update_one(
            {"id": product_id, "variants.id": variant_id},
            {"$set": {"variants.$.stock": after}},
        )
        # Recompute parent product stock from variants
        product = await db.products.find_one({"id": product_id}, {"_id": 0})
        new_total = round(sum(float(v.get("stock", 0) or 0) for v in (product.get("variants") or [])), 3)
        await db.products.update_one({"id": product_id}, {"$set": {"stock": new_total}})
    else:
        store_id = (data.get("location_id") or "").strip()
        if is_shared(product) and not store_id:
            raise HTTPException(
                status_code=400,
                detail="This product is shared across stores — say which store the stock moved at (location_id).",
            )
        field = stock_field(product, store_id)
        before = stock_at(product, store_id)
        after = before + delta
        if after < 0:
            raise HTTPException(status_code=400, detail=f"Insufficient stock ({before} on hand)")
        await db.products.update_one({"id": product_id}, {"$set": {field: after}})
    movement = {
        "id": f"sm_{uuid.uuid4().hex[:10]}",
        "product_id": product_id,
        "product_name": product.get("name"),
        "variant_id": variant_id,
        "delta": delta,
        "before": before,
        "after": after,
        "reason": reason,
        "notes": (data.get("notes") or "")[:500],
        "reference": (data.get("reference") or "")[:120],
        "supplier": (data.get("supplier") or "").strip()[:120] or None,
        "location_id": (data.get("location_id") or "").strip() or product.get("location_id"),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
        "created_by_name": current_user.get("name", ""),
    }
    await db.stock_movements.insert_one(movement)
    movement.pop("_id", None)
    if delta > 0 and reason in {"purchase", "initial", "adjustment", "transfer", "count"}:
        # Produce comes in as dated batches per stage (iter424); the old
        # product-to-product rule still runs for items set up that way.
        await _start_batch_if_growing({**product, "location_id": movement["location_id"]},
                                      float(delta), current_user, f"Stock in ({reason})",
                                      supplier=(data.get("supplier") or "").strip(),
                                      variant_id=variant_id)
    return movement


@router.get("/products/{product_id}/stock-movements")
async def list_stock_movements(product_id: str, limit: int = 100, current_user: dict = Depends(get_current_user)):
    return await db.stock_movements.find({"product_id": product_id}, {"_id": 0}).sort("created_at", -1).to_list(min(limit, 500))


@router.get("/stock-movements")
async def list_all_stock_movements(reason: Optional[str] = None, limit: int = 200, current_user: dict = Depends(get_current_user)):
    """All recent stock movements across the user's scope (for the warehouse log view)."""
    campus = await get_campus_filter(current_user)
    query = {**campus} if campus else {}
    if reason:
        query["reason"] = reason
    return await db.stock_movements.find(query, {"_id": 0}).sort("created_at", -1).to_list(min(limit, 1000))


# ========== REORDER ALERTS ==========

@router.get("/products/reorder-alerts")
async def reorder_alerts(current_user: dict = Depends(get_current_user)):
    """Products at or below their `reorder_level` (Odoo-style reorder rule)."""
    campus = await get_campus_filter(current_user)
    allowed = locations_from_campus_filter(campus)
    all_products = await db.products.find(availability_query(allowed), {"_id": 0}).to_list(2000)
    all_locations = allowed or [
        loc["id"] for loc in await db.locations.find({}, {"_id": 0, "id": 1}).to_list(200)
    ]
    alerts = []
    for p in all_products:
        reorder = int(p.get("reorder_level") or 0)
        if reorder <= 0:
            continue
        # Per-variant alerts if has_variants
        if p.get("has_variants") and p.get("variants"):
            low_variants = [v for v in p["variants"] if float(v.get("stock", 0) or 0) <= reorder]
            if low_variants:
                alerts.append({
                    "product_id": p["id"],
                    "product_name": p.get("name"),
                    "reorder_level": reorder,
                    "location_id": p.get("location_id"),
                    "low_variants": [{"variant_id": v["id"], "name": v.get("name"), "stock": v.get("stock", 0)} for v in low_variants],
                })
        else:
            # A shared product can be short at one store and fine at another,
            # so report the shortfall store by store.
            if is_shared(p):
                for store in stores_for(p, all_locations):
                    on_hand = stock_at(p, store)
                    if on_hand <= reorder:
                        alerts.append({
                            "product_id": p["id"],
                            "product_name": p.get("name"),
                            "reorder_level": reorder,
                            "stock": on_hand,
                            "location_id": store,
                            "shared": True,
                        })
                continue
            stock = float(p.get("stock", 0) or 0)
            if stock <= reorder:
                alerts.append({
                    "product_id": p["id"],
                    "product_name": p.get("name"),
                    "reorder_level": reorder,
                    "stock": stock,
                    "location_id": p.get("location_id"),
                })
    return alerts


# ========== CUSTOMER PRICELISTS (per-customer pricing/discount) ==========

@router.get("/pricelists")
async def list_pricelists(current_user: dict = Depends(get_current_user)):
    campus = await get_campus_filter(current_user)
    query = {**campus} if campus else {}
    return await db.pricelists.find(query, {"_id": 0}).sort("name", 1).to_list(500)


@router.post("/pricelists")
async def create_pricelist(data: dict, current_user: dict = Depends(get_current_user)):
    """Create a customer pricelist.
    Body: { name, customer_id? (single), customer_ids? (multi), discount_pct?, product_prices? [{product_id, variant_id?, price}] }"""
    name = (data.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name required")
    doc = {
        "id": f"pl_{uuid.uuid4().hex[:10]}",
        "name": name,
        "customer_id": data.get("customer_id"),
        "customer_ids": data.get("customer_ids") or ([data["customer_id"]] if data.get("customer_id") else []),
        "discount_pct": float(data.get("discount_pct") or 0),
        "product_prices": data.get("product_prices") or [],
        "active": True,
        "location_id": default_creation_location(current_user, data.get("location_id")),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
    }
    await db.pricelists.insert_one(doc)
    doc.pop("_id", None)
    return doc


@router.put("/pricelists/{pricelist_id}")
async def update_pricelist(pricelist_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    allowed = {"name", "customer_id", "customer_ids", "discount_pct", "product_prices", "active"}
    update = {k: v for k, v in data.items() if k in allowed}
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.pricelists.update_one({"id": pricelist_id}, {"$set": update})
    return await db.pricelists.find_one({"id": pricelist_id}, {"_id": 0})


@router.delete("/pricelists/{pricelist_id}")
async def delete_pricelist(pricelist_id: str, current_user: dict = Depends(get_current_user)):
    await db.pricelists.delete_one({"id": pricelist_id})
    return {"message": "Pricelist deleted"}


@router.get("/pricelists/resolve")
async def resolve_pricelist(customer_id: str, product_id: str, variant_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Return the effective price for a customer × product (variant optional).
    Looks up the customer's active pricelist; returns { price, source }."""
    product = await db.products.find_one({"id": product_id}, {"_id": 0})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    base_price = float(product.get("price") or 0)
    if variant_id:
        variant = next((v for v in (product.get("variants") or []) if v.get("id") == variant_id), None)
        if variant:
            base_price = float(variant.get("price") or 0) or base_price
    # Find active pricelist for this customer
    pl = await db.pricelists.find_one({
        "$or": [{"customer_id": customer_id}, {"customer_ids": customer_id}],
        "active": True,
    }, {"_id": 0})
    if not pl:
        return {"price": base_price, "source": "base", "currency": product.get("currency", "UGX")}
    # 1) Explicit product/variant override
    for entry in (pl.get("product_prices") or []):
        if entry.get("product_id") == product_id and (entry.get("variant_id") or None) == (variant_id or None):
            return {"price": float(entry.get("price") or base_price), "source": "pricelist_override", "pricelist_id": pl["id"], "pricelist_name": pl.get("name")}
    # 2) Blanket % discount
    pct = float(pl.get("discount_pct") or 0)
    if pct > 0:
        return {
            "price": round(base_price * (1 - pct / 100.0), 2),
            "source": "pricelist_discount",
            "discount_pct": pct,
            "pricelist_id": pl["id"], "pricelist_name": pl.get("name"),
        }
    return {"price": base_price, "source": "base", "currency": product.get("currency", "UGX")}


# ---- Product gallery (iter320) --------------------------------------------
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_PRODUCT = 8


@router.post("/products/{product_id}/images")
async def upload_product_image(product_id: str, file: UploadFile = File(...),
                               current_user: dict = Depends(get_current_user)):
    """Add a photo to a product's gallery. First image is the shop cover."""
    product = await db.products.find_one({"id": product_id}, {"_id": 0, "id": 1, "images": 1})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    images = product.get("images") or []
    if len(images) >= MAX_IMAGES_PER_PRODUCT:
        raise HTTPException(status_code=400, detail=f"A product can have at most {MAX_IMAGES_PER_PRODUCT} photos")
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail="That file isn't an image")
    data = await file.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="Each photo must be under 5 MB")
    ext = (file.filename or "").rsplit(".", 1)[-1].lower() if "." in (file.filename or "") else "jpg"
    unique = f"{product_id}-{uuid.uuid4().hex[:8]}.{ext}"
    try:
        from upload_helper import save_upload_sync
        url = save_upload_sync("product-images", unique, data, file.content_type)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not save the photo: {e}")
    images.append(url)
    await db.products.update_one({"id": product_id}, {"$set": {"images": images, "image_url": images[0]}})
    return {"images": images, "url": url}


@router.delete("/products/{product_id}/images")
async def delete_product_image(product_id: str, url: str,
                               current_user: dict = Depends(get_current_user)):
    """Remove one photo. The cover follows whatever is left in first position."""
    product = await db.products.find_one({"id": product_id}, {"_id": 0, "id": 1, "images": 1})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    images = [i for i in (product.get("images") or []) if i != url]
    await db.products.update_one(
        {"id": product_id},
        {"$set": {"images": images, "image_url": images[0] if images else ""}},
    )
    return {"images": images}
