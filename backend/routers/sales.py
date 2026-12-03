"""Sales / POS / draft (parked) sales / receipt lookup — extracted from financial.py"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from deps import db, get_current_user, require_manager, _audit, get_campus_filter, get_role_level, is_system_admin, logger
from datetime import datetime, timezone, timedelta
from typing import Optional, List
import uuid

from routers.product_scope import stock_field

router = APIRouter(prefix="/api", tags=["sales"])


async def _stock_field_for(product_id: str, store_id: str) -> str:
    """Which stock column a sale touches. A shared product counts its on-hand
    per store, so selling at one store must not move another store's number."""
    prod = await db.products.find_one({"id": product_id}, {"_id": 0, "is_universal": 1, "store_ids": 1})
    return stock_field(prod or {}, store_id)


def _can_edit_sale(user: dict, sale: dict) -> bool:
    """Admins, EDs, Advisers, and Directors can edit a sale.
    Directors are restricted to sales in their assigned location_ids/active_campus."""
    if is_system_admin(user):
        return True
    role = (user.get("role") or "").lower()
    if role in {"admin", "system_admin", "executive director", "adviser"}:
        return True
    if role == "director":
        user_locs = set(user.get("location_ids") or [])
        if user.get("location_id"):
            user_locs.add(user["location_id"])
        if user.get("active_campus_id"):
            user_locs.add(user["active_campus_id"])
        sale_loc = sale.get("location_id", "")
        return sale_loc in user_locs
    return False


class SaleCreate(BaseModel):
    items: List[dict]; customer_name: Optional[str] = "Walk-in Customer"; customer_phone: Optional[str] = None
    customer_id: Optional[str] = None
    total: float; payment_method: str = "cash"; notes: Optional[str] = None; location_id: Optional[str] = None
    deposit_to_account_id: Optional[str] = None  # FK → chart_accounts.id (cash/bank account receiving this sale)
    # Optional extras (offline sync, cash details, tier discount breakdown)
    subtotal: Optional[float] = None; packaging_total: Optional[float] = None; discount: Optional[float] = None
    amount_given: Optional[float] = None; change_due: Optional[float] = None
    offline_temp_id: Optional[str] = None; offline_created_at: Optional[str] = None
    cashier: Optional[str] = None; cashier_id: Optional[str] = None
    model_config = {"extra": "allow"}


# ========== FINANCIAL SUMMARY ==========

# ========== SALES ==========

@router.get("/sales")
async def list_sales(skip: int = 0, limit: int = 100, include_voided: bool = False,
                     location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    query = {**await get_campus_filter(current_user)}
    # A till asks for ITS store. Without this the POS showed every sale the
    # signed-in user could see — a manager over three shops watched all three
    # tills' receipts land in one history (iter415).
    if location_id:
        query["location_id"] = location_id
    if not include_voided:
        query["voided"] = {"$ne": True}
    return await db.sales.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)

@router.post("/sales")
async def create_sale(data: SaleCreate, current_user: dict = Depends(get_current_user)):
    # Traceable, human-readable receipt number: INV-YYYYMMDD-####
    # Atomic counter guarantees uniqueness even under concurrent POSTs on same day
    now = datetime.now(timezone.utc)
    date_tag = now.strftime("%Y%m%d")
    counter = await db.counters.find_one_and_update(
        {"_id": f"sales_{date_tag}"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    seq = (counter or {}).get("seq", 1)
    receipt_number = f"INV-{date_tag}-{seq:04d}"
    sale_id = receipt_number  # id equals receipt number for traceability
    # Payment status: cash sales are paid immediately, others default to pending until confirmed
    pm = (data.payment_method or "cash").lower()
    payment_status = "paid" if pm == "cash" else "pending"
    doc = {
        "id": sale_id,
        "receipt_number": receipt_number,
        **data.model_dump(),
        "payment_status": payment_status,
        "paid_at": now.isoformat() if payment_status == "paid" else None,
        "created_at": now.isoformat(),
        "created_by": current_user["id"],
        "cashier": current_user.get("name", "Unknown"),
        "cashier_id": current_user.get("id"),
    }
    if not doc.get("location_id"):
        # Fall back: use the user's primary store location, NOT their active_campus
        # (active_campus may be a parent campus while sales happen at a specific sub-location)
        doc["location_id"] = current_user.get("location_id") or current_user.get("active_campus_id") or ""
    # Enrich each cart item with `is_exit_restricted` from the product so the
    # security checkpoint's receipt-scan can see the flag without an extra lookup later.
    try:
        product_ids = list({it.get("product_id") for it in (doc.get("items") or []) if it.get("product_id")})
        if product_ids:
            restricted_map = {}
            async for p in db.products.find(
                {"id": {"$in": product_ids}, "is_exit_restricted": True},
                {"_id": 0, "id": 1},
            ):
                restricted_map[p["id"]] = True
            if restricted_map:
                for it in doc["items"]:
                    if it.get("product_id") in restricted_map and not it.get("is_exit_restricted"):
                        it["is_exit_restricted"] = True
    except Exception as _e:
        pass

    # A price typed in at the till is only allowed on items marked for it, and
    # is recorded against the list price so the receipt and the books show the
    # percentage the cashier gave away (or added).
    repriced_delta = 0.0   # what the server had to correct on the lines
    repriced = [it for it in (doc.get("items") or []) if it.get("price_edited")]
    if repriced:
        allowed = {}
        async for p in db.products.find(
            {"id": {"$in": [it.get("product_id") for it in repriced]}, "price_editable": True},
            {"_id": 0, "id": 1, "price": 1, "store_prices": 1, "variants": 1},
        ):
            allowed[p["id"]] = p
        for it in repriced:
            product = allowed.get(it.get("product_id"))
            if not product:
                raise HTTPException(
                    status_code=400,
                    detail=f"The price of {it.get('name') or 'that item'} can't be changed at the till — "
                           "tick 'The cashier can set this price at the till' on the product first",
                )
            # The list price always comes from the catalogue, never from the till,
            # so nobody can make a discount look smaller than it was.
            listed = 0.0
            if it.get("variant_id"):
                for v in (product.get("variants") or []):
                    if v.get("id") == it["variant_id"]:
                        listed = float(v.get("price") or 0)
                        break
            if not listed:
                listed = float((product.get("store_prices") or {}).get(doc.get("location_id")) or 0) \
                    or float(product.get("price") or 0)
            it["list_price"] = listed
            unit = float(it.get("unit_price") or it.get("price") or 0)
            it["price_adjust_pct"] = round(((unit - listed) / listed) * 1000) / 10 if listed > 0 else 0
            it["price_set_by"] = current_user.get("name", "")

    # Weighed goods: the weight is the quantity, and the per-unit price comes
    # from the catalogue unless the item is also priced at the till.
    weighed = [it for it in (doc.get("items") or []) if it.get("weighed")]
    if weighed:
        known = {}
        async for p in db.products.find(
            {"id": {"$in": [it.get("product_id") for it in weighed]}, "sold_by_weight": True},
            {"_id": 0, "id": 1, "price": 1, "store_prices": 1, "unit_of_measure": 1},
        ):
            known[p["id"]] = p
        for it in weighed:
            product = known.get(it.get("product_id"))
            if not product:
                raise HTTPException(
                    status_code=400,
                    detail=f"{it.get('name') or 'That item'} isn't sold by weight — tick 'Sold by weight or measure' on the product first",
                )
            if float(it.get("qty") or 0) <= 0:
                raise HTTPException(status_code=400, detail=f"Put the weight in for {it.get('name') or 'that item'}")
            it["unit_of_measure"] = it.get("unit_of_measure") or product.get("unit_of_measure") or "kg"
            if not it.get("price_edited"):
                it["unit_price"] = float((product.get("store_prices") or {}).get(doc.get("location_id")) or 0) \
                    or float(product.get("price") or 0)
                was = float(it.get("line_total") or 0)
                # A line already carries its own packaging and discount, so only
                # the price part is rebuilt and the rest of the line is left alone.
                extras = was - float(it.get("subtotal") or was)
                it["subtotal"] = round(float(it["unit_price"]) * float(it["qty"]), 2)
                it["line_total"] = round(it["subtotal"] + extras, 2)
                repriced_delta += it["line_total"] - was

    # Only the difference the server made is applied to the totals. Rebuilding
    # them from scratch would double-count packaging and discounts, which are
    # already inside each line, and would throw away anything else on the
    # receipt — that is what sent a wrong figure through to finance.
    if abs(repriced_delta) > 0.01:
        doc["total"] = round(float(doc.get("total") or 0) + repriced_delta, 2)
        if doc.get("subtotal") is not None:
            doc["subtotal"] = round(float(doc["subtotal"]) + repriced_delta, 2)
    # Capture store name on the sale for the receipt header.
    # Priority: store_settings.store_name (custom branded name) → location.name → blank.
    # ALSO auto-tag the sale to the default cash/bank/momo chart account for this store
    # if the caller didn't explicitly set deposit_to_account_id.
    if doc.get("location_id"):
        store_setting = await db.store_settings.find_one({"location_id": doc["location_id"]}, {"_id": 0}) or {}
        if store_setting.get("store_name"):
            doc["store_name"] = store_setting["store_name"]
        else:
            loc = await db.locations.find_one({"id": doc["location_id"]}, {"_id": 0, "name": 1, "code": 1})
            if loc:
                doc["store_name"] = loc.get("name") or loc.get("code") or ""
        if not doc.get("deposit_to_account_id"):
            # Map payment_method → which default account gets the deposit.
            # Falls back to default_cash_account_id when the specific default isn't set.
            default_key = {
                "cash": "default_cash_account_id",
                "card": "default_bank_account_id",
                "bank": "default_bank_account_id",
                "bank_transfer": "default_bank_account_id",
                "cheque": "default_bank_account_id",
                "check": "default_bank_account_id",  # US spelling
                "wire": "default_bank_account_id",
                "mobile_money": "default_momo_account_id",
                "momo": "default_momo_account_id",
                "airtel": "default_momo_account_id",
                "airtel_money": "default_momo_account_id",
                "mtn": "default_momo_account_id",
                "mtn_momo": "default_momo_account_id",
            }.get(pm, "default_cash_account_id")
            default_acct_id = store_setting.get(default_key) or store_setting.get("default_cash_account_id")
            if default_acct_id:
                doc["deposit_to_account_id"] = default_acct_id
                doc["deposit_auto_tagged"] = True
    await db.sales.insert_one(doc)
    # The price log: what the till set, and what came off the scale.
    try:
        from routers.price_log import log_price_event
        for it in (doc.get("items") or []):
            if it.get("price_edited"):
                await log_price_event("till_price", user=current_user,
                                      product_id=it.get("product_id") or "",
                                      product_name=it.get("name") or "",
                                      variant_id=it.get("variant_id"),
                                      old_price=it.get("list_price") or 0,
                                      new_price=it.get("unit_price") or it.get("price") or 0,
                                      qty=float(it.get("qty") or 1), unit=it.get("unit_of_measure") or "",
                                      location_id=doc.get("location_id") or "", sale_id=sale_id)
            elif it.get("weighed"):
                await log_price_event("weighed", user=current_user,
                                      product_id=it.get("product_id") or "",
                                      product_name=it.get("name") or "",
                                      variant_id=it.get("variant_id"),
                                      old_price=it.get("unit_price") or 0,
                                      new_price=it.get("unit_price") or 0,
                                      qty=float(it.get("qty") or 0), unit=it.get("unit_of_measure") or "",
                                      location_id=doc.get("location_id") or "", sale_id=sale_id,
                                      note=f"{it.get('qty')} {it.get('unit_of_measure') or 'unit'}")
    except Exception as ex:
        logger.warning(f"[prices] price log skipped for {sale_id}: {ex}")
    if doc.get("deposit_to_account_id"):
        from routers.chart_accounts import invalidate_balance_cache
        invalidate_balance_cache([doc["deposit_to_account_id"]])
    # Stock decrement: variant stock by qty AND main stock by qty * units_per_pack
    # A shared product is counted per store, so decrement THIS store's column.
    sale_store = doc.get("location_id") or ""
    for item in data.items:
        if item.get("product_id"):
            qty = item.get("qty", 1)
            units_per_pack = int(item.get("units_per_pack", 1) or 1)
            base_units = qty * max(1, units_per_pack)
            prod = await db.products.find_one({"id": item["product_id"]}, {"_id": 0, "is_universal": 1, "store_ids": 1})
            field = stock_field(prod or {}, sale_store)
            if item.get("variant_id"):
                await db.products.update_one(
                    {"id": item["product_id"], "variants.id": item["variant_id"]},
                    {"$inc": {"variants.$.stock": -qty, field: -base_units}}
                )
            else:
                await db.products.update_one(
                    {"id": item["product_id"]},
                    {"$inc": {field: -base_units}}
                )

    # iter-marketplace-resource + iter-marketplace-tickets:
    # If any line item's product is linked to a bookable resource or a paid
    # event, spawn the matching booking / ticket record so the two systems
    # stay locked in step.  Any failures here are logged but never block
    # the sale — the sale record is already committed above.
    linked_bookings: list = []
    linked_tickets: list = []
    try:
        product_ids = list({it.get("product_id") for it in doc.get("items", []) if it.get("product_id")})
        products_by_id: dict = {}
        if product_ids:
            async for p in db.products.find(
                {"id": {"$in": product_ids}},
                {"_id": 0, "id": 1, "name": 1, "resource_id": 1, "event_id": 1},
            ):
                products_by_id[p["id"]] = p
        from routers.bookings import check_booking_conflict as _cbc
        import uuid as _uuid
        for item in doc.get("items", []):
            pid = item.get("product_id")
            prod = products_by_id.get(pid, {})
            # ── Resource booking ──
            if prod.get("resource_id"):
                slot_date = item.get("booking_date") or doc.get("booking_date")
                start = item.get("booking_start_time") or doc.get("booking_start_time")
                end = item.get("booking_end_time") or doc.get("booking_end_time")
                if slot_date and start and end:
                    conflict = await _cbc(prod["resource_id"], None, slot_date, start, end)
                    if conflict:
                        logger.warning(f"Sale {sale_id} — resource {prod['resource_id']} already booked at {start}-{end}; skipping auto-booking")
                    else:
                        booking = {
                            "id": f"bk_{_uuid.uuid4().hex[:8]}",
                            "resource_id": prod["resource_id"],
                            "location_id": doc.get("location_id"),
                            "title": f"{prod.get('name') or 'Booking'} · {doc.get('customer_name') or 'Customer'}",
                            "date": slot_date,
                            "start_time": start,
                            "end_time": end,
                            "booked_by": current_user["id"],
                            "booked_by_name": doc.get("customer_name") or current_user.get("name"),
                            "notes": f"Auto-booked from sale {doc['id']}",
                            "status": "confirmed",
                            "source": "marketplace_sale",
                            "sale_id": doc["id"],
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }
                        await db.bookings.insert_one(booking)
                        booking.pop("_id", None)
                        linked_bookings.append(booking["id"])
            # ── Event ticket ──
            if prod.get("event_id"):
                qty = int(item.get("qty") or 1)
                for _ in range(max(1, qty)):
                    ticket = {
                        "id": f"tkt_{_uuid.uuid4().hex[:10]}",
                        "event_id": prod["event_id"],
                        "sale_id": doc["id"],
                        "holder_name": doc.get("customer_name") or "Guest",
                        "holder_phone": doc.get("customer_phone") or "",
                        "holder_id": doc.get("customer_id"),
                        "holder_person_id": doc.get("customer_id"),
                        "holder_email": (doc.get("customer_email") or "").strip().lower() or None,
                        "event_title": prod.get("name") or "",
                        "price": float(item.get("price") or 0),
                        "status": "issued",
                        "source": "marketplace_sale",
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                    await db.event_tickets.insert_one(ticket)
                    ticket.pop("_id", None)
                    linked_tickets.append(ticket["id"])
        if linked_bookings or linked_tickets:
            await db.sales.update_one(
                {"id": sale_id},
                {"$set": {"linked_booking_ids": linked_bookings, "linked_ticket_ids": linked_tickets}},
            )
            doc["linked_booking_ids"] = linked_bookings
            doc["linked_ticket_ids"] = linked_tickets
    except Exception as _e:
        logger.warning(f"Sale {sale_id} resource/ticket linkage skipped: {_e}")

    # Update customer account totals if linked
    customer_id = doc.get("customer_id")
    if customer_id:
        await db.customer_accounts.update_one(
            {"id": customer_id},
            {"$inc": {"total_purchases": 1, "total_spent": doc.get("total", 0)},
             "$push": {"receipt_history": {"receipt_number": receipt_number, "total": doc.get("total", 0), "date": doc.get("created_at"), "payment_status": payment_status}}}
        )
    else:
        # AUTO-CREATE customer: if a non-walk-in name was typed in for this sale and there's
        # no customer_id, upsert into customer_accounts so future sales can match by phone/name.
        try:
            cust_id = await _ensure_customer_account(doc, current_user)
            if cust_id:
                await db.sales.update_one({"id": sale_id}, {"$set": {"customer_id": cust_id}})
                doc["customer_id"] = cust_id
        except Exception as e:
            logger.warning(f"Auto-create customer failed: {e}")
    doc.pop("_id", None)
    await _audit(current_user["id"], "create", "sale", sale_id)
    # Universal activity trail — log against the customer's profile (when linked)
    try:
        if doc.get("customer_id"):
            from routers.activity import log_activity
            await log_activity(
                "customer", doc["customer_id"], "sale",
                title=f"Sale {doc.get('receipt_number') or doc['id']}",
                body=f"{len(doc.get('items', []) or [])} item(s) · {doc.get('payment_method', '?')}",
                actor_id=current_user["id"], actor_name=current_user.get("name", ""),
                amount=float(doc.get("total") or 0), currency=doc.get("currency", "UGX"),
                ref_id=doc["id"], ref_kind="sale",
                location_id=doc.get("location_id"),
            )
    except Exception as e:
        logger.warning(f"Activity log (sale) skipped: {e}")
    # Auto-post a balanced journal entry if a Sales journal exists for this location
    try:
        await _auto_post_sale_journal_entry(doc, current_user)
    except Exception as e:
        logger.warning(f"Sale auto-journal post skipped: {e}")
    # Discount-threshold guard: if a line or basket discount exceeds the campus threshold,
    # auto-spawn a sale_discount approval request and mark the sale as approval-pending.
    try:
        await _maybe_spawn_discount_approval(doc, current_user)
        # Re-fetch to surface the approval fields on the response
        latest = await db.sales.find_one({"id": sale_id}, {"_id": 0})
        if latest:
            doc.update(latest)
    except Exception as e:
        logger.warning(f"Discount approval check skipped: {e}")
    return doc


async def _maybe_spawn_discount_approval(sale: dict, current_user: dict):
    """If any line discount % or the aggregate basket discount exceeds the campus threshold
    (`discount_approval_threshold` on store_settings, default 20%), spawn an approval
    request of kind 'sale_discount' against a matching workflow.

    Side-effects on the sale:
      • requires_discount_approval: true
      • discount_approval_id: <areq_*>
      • discount_pct_max: <observed max %>
    Also forces payment_status -> 'pending' until the approval clears
    (a cashier-side guard the receipt can render as a watermark)."""
    threshold = 20.0
    try:
        s_settings = await db.store_settings.find_one({"location_id": sale.get("location_id")}, {"_id": 0, "discount_approval_threshold": 1})
        if s_settings and s_settings.get("discount_approval_threshold") is not None:
            threshold = float(s_settings["discount_approval_threshold"])
    except Exception:
        pass
    # Per-line discount: look at any `discount_pct` or `manual_discount_pct` field
    items = sale.get("items") or []
    max_line_disc = 0.0
    for it in items:
        for k in ("manual_discount_pct", "discount_pct", "discount_percent"):
            try:
                v = float(it.get(k) or 0)
                if v > max_line_disc:
                    max_line_disc = v
            except (TypeError, ValueError):
                continue
    # Aggregate basket discount
    subtotal = float(sale.get("subtotal") or 0)
    discount_amt = float(sale.get("discount") or 0)
    basket_pct = 0.0
    if subtotal > 0 and discount_amt > 0:
        basket_pct = (discount_amt / subtotal) * 100.0
    max_observed = max(max_line_disc, basket_pct)
    if max_observed <= threshold:
        return
    # Find a sale_discount workflow at this location (or any active one)
    wf = await db.approval_workflows.find_one({
        "kind": "sale_discount",
        "active": True,
        "$or": [{"location_id": sale.get("location_id")}, {"location_id": None}],
    }, {"_id": 0})
    if not wf:
        # No workflow configured → mark the sale for visibility but don't block
        await db.sales.update_one({"id": sale["id"]}, {"$set": {
            "requires_discount_approval": True,
            "discount_pct_max": round(max_observed, 2),
            "discount_threshold": threshold,
            "discount_approval_status": "no_workflow",
        }})
        return
    steps = wf.get("steps") or []
    now = datetime.now(timezone.utc).isoformat()
    step_states = [{"step_index": i, "status": "pending", "approvals": [], "started_at": (now if i == 0 else None)} for i, _ in enumerate(steps)]
    req = {
        "id": f"areq_{uuid.uuid4().hex[:10]}",
        "workflow_id": wf["id"],
        "workflow_name": wf.get("name"),
        "workflow_snapshot": {"steps": steps, "kind": wf.get("kind")},
        "subject_kind": "sale_discount",
        "subject_id": sale["id"],
        "title": f"Sale discount {round(max_observed,1)}% on {sale.get('receipt_number')}",
        "summary": f"{sale.get('cashier','cashier')} applied {round(max_observed,1)}% discount on receipt {sale.get('receipt_number')} (threshold {threshold}%).",
        "amount": float(sale.get("total") or 0),
        "currency": sale.get("currency") or "UGX",
        "metadata": {"sale_id": sale["id"], "max_discount_pct": round(max_observed, 2), "threshold": threshold},
        "status": "in_progress",
        "current_step": 0,
        "step_states": step_states,
        "submitted_by": current_user["id"],
        "submitted_by_name": current_user.get("name", ""),
        "location_id": sale.get("location_id"),
        "auto_generated": True,
        "created_at": now,
    }
    await db.approval_requests.insert_one(req)
    # Force payment to pending and tag the sale
    await db.sales.update_one({"id": sale["id"]}, {"$set": {
        "requires_discount_approval": True,
        "discount_approval_id": req["id"],
        "discount_pct_max": round(max_observed, 2),
        "discount_threshold": threshold,
        "discount_approval_status": "pending",
        "payment_status": "pending",
        "paid_at": None,
    }})


async def _ensure_customer_account(sale: dict, current_user: dict):
    """If the sale carries a customer name/phone that isn't already in
    `customer_accounts`, create the row and return its id. Returns None for
    walk-ins or when nothing usable was provided.

    Matching strategy (case-insensitive):
      1. phone (if non-empty)
      2. name (skip walk-in / anonymous-like names)
    """
    raw_name = (sale.get("customer_name") or "").strip()
    phone = (sale.get("customer_phone") or "").strip()
    if not raw_name and not phone:
        return None
    name_lower = raw_name.lower()
    if not phone and name_lower in {"", "walk-in", "walk-in customer", "walkin", "anonymous", "n/a"}:
        return None
    existing = None
    if phone:
        existing = await db.customer_accounts.find_one({"phone": phone}, {"_id": 0, "id": 1, "name": 1})
    if not existing and raw_name and name_lower not in {"walk-in", "walk-in customer"}:
        # Case-insensitive exact name match across the whole organisation — one
        # account follows the shopper between stores (iter415).
        import re
        existing = await db.customer_accounts.find_one(
            {"name": {"$regex": f"^{re.escape(raw_name)}$", "$options": "i"}},
            {"_id": 0, "id": 1, "name": 1},
        )
    if existing:
        # Bump aggregates on the existing account
        await db.customer_accounts.update_one(
            {"id": existing["id"]},
            {"$inc": {"total_purchases": 1, "total_spent": float(sale.get("total") or 0)},
             "$push": {"receipt_history": {
                 "receipt_number": sale.get("receipt_number") or sale.get("id"),
                 "total": float(sale.get("total") or 0),
                 "date": sale.get("created_at"),
                 "payment_status": sale.get("payment_status"),
             }}}
        )
        return existing["id"]
    # Create a new one
    cust_id = f"cust_{uuid.uuid4().hex[:10]}"
    doc = {
        "id": cust_id,
        "name": raw_name[:120] or "Walk-in Customer",
        "phone": phone[:40] or None,
        "email": (sale.get("customer_email") or "").strip()[:120] or None,
        "location_id": sale.get("location_id"),
        "total_purchases": 1,
        "total_spent": float(sale.get("total") or 0),
        "receipt_history": [{
            "receipt_number": sale.get("receipt_number") or sale.get("id"),
            "total": float(sale.get("total") or 0),
            "date": sale.get("created_at"),
            "payment_status": sale.get("payment_status"),
        }],
        "created_from_sale": sale.get("id"),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
    }
    await db.customer_accounts.insert_one(doc)
    return cust_id


async def _auto_post_sale_journal_entry(sale: dict, current_user: dict):
    """iter 246 (finance reset): all sale postings now go through the ONE
    balanced ledger in `routers.finance`. Only posts when the sale is
    settled (payment_status == 'paid'); pending sales stay off the ledger
    until they're actually collected.

    Idempotent by sale.id so a payment_status toggle Paid→Pending→Paid
    won't post twice."""
    if (sale.get("payment_status") or "").lower() != "paid":
        return
    from routers.finance.postings import post_sale
    try:
        await post_sale(sale, current_user)
    except Exception as ex:
        from deps import logger as _lg
        _lg.error(f"[finance] sale JE post failed for {sale.get('id')}: {ex}")


@router.put("/sales/{sale_id}/payment-status")
async def update_sale_payment_status(sale_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Toggle a sale's payment_status (paid/pending) — used for non-cash sales awaiting confirmation."""
    sale = await db.sales.find_one({"id": sale_id}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    new_status = (data.get("payment_status") or "").lower()
    if new_status not in {"paid", "pending"}:
        raise HTTPException(status_code=400, detail="payment_status must be 'paid' or 'pending'")
    # Block marking-as-paid while a discount approval is pending
    if new_status == "paid" and sale.get("requires_discount_approval") and sale.get("discount_approval_status") not in {"approved", "no_workflow"}:
        raise HTTPException(status_code=400, detail=f"Cannot mark paid — discount approval is {sale.get('discount_approval_status','pending')}. Approve the request first.")
    update = {
        "payment_status": new_status,
        "payment_updated_at": datetime.now(timezone.utc).isoformat(),
        "payment_updated_by": current_user["id"],
        "payment_updated_by_name": current_user.get("name", ""),
    }
    unset_fields = {}
    if new_status == "paid":
        update["paid_at"] = datetime.now(timezone.utc).isoformat()
        if data.get("payment_reference"):
            update["payment_reference"] = data["payment_reference"]
    else:
        # Reverting to pending — clear paid metadata
        unset_fields["paid_at"] = ""
        unset_fields["payment_reference"] = ""
    mongo_update = {"$set": update}
    if unset_fields:
        mongo_update["$unset"] = unset_fields
    await db.sales.update_one({"id": sale_id}, mongo_update)
    # Mirror to customer_accounts.receipt_history (if any)
    if sale.get("customer_id"):
        await db.customer_accounts.update_one(
            {"id": sale["customer_id"], "receipt_history.receipt_number": sale.get("receipt_number") or sale_id},
            {"$set": {"receipt_history.$.payment_status": new_status}}
        )
    # iter319 — THE LEDGER MUST FOLLOW THE STATUS.
    # Only cash sales are 'paid' at creation, which is the only moment
    # `_auto_post_sale_journal_entry` used to run. Every card / bank /
    # mobile-money / online sale is created 'pending' and confirmed HERE —
    # and nothing posted it, so those sales never reached the ledger at all.
    merged = {**sale, **update}
    if new_status == "paid":
        await _auto_post_sale_journal_entry(merged, current_user)
    else:
        # Un-paying must not leave revenue sitting in the ledger.
        prior = await db.finance_journal_entries.find_one(
            {"idempotency_key": f"sale:{sale_id}", "reversed": {"$ne": True}},
            {"_id": 0, "id": 1},
        )
        if prior:
            from routers.finance._common import reverse_journal_entry
            try:
                await reverse_journal_entry(
                    prior["id"], reason=f"Sale {sale_id} reverted to pending", current_user=current_user,
                )
            except Exception as ex:
                logger.error(f"[finance] could not reverse JE for un-paid sale {sale_id}: {ex}")

    await _audit(current_user["id"], "update", "sale_payment_status", sale_id, {"new_status": new_status})
    return merged


@router.put("/sales/{sale_id}")
async def update_sale(sale_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Edit a completed sale's metadata (cashier / location / customer).
    Restricted to admin / Executive Director / Adviser / Director (own campus)."""
    sale = await db.sales.find_one({"id": sale_id}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    if not _can_edit_sale(current_user, sale):
        raise HTTPException(status_code=403, detail="Only admins, EDs, advisers, and the campus director can edit completed sales")
    allowed = {"cashier", "cashier_id", "location_id", "customer_name", "customer_phone", "customer_id", "notes"}
    update = {k: v for k, v in (data or {}).items() if k in allowed}
    if not update:
        raise HTTPException(status_code=400, detail="No editable fields provided")
    # If location is changing, refresh the captured store_name (custom store_settings name → location name)
    if "location_id" in update and update["location_id"]:
        store_setting = await db.store_settings.find_one({"location_id": update["location_id"]}, {"_id": 0, "store_name": 1})
        if store_setting and store_setting.get("store_name"):
            update["store_name"] = store_setting["store_name"]
        else:
            loc = await db.locations.find_one({"id": update["location_id"]}, {"_id": 0, "name": 1, "code": 1})
            if loc:
                update["store_name"] = loc.get("name") or loc.get("code") or ""
    update["edited_at"] = datetime.now(timezone.utc).isoformat()
    update["edited_by"] = current_user["id"]
    update["edited_by_name"] = current_user.get("name", "")
    await db.sales.update_one({"id": sale_id}, {"$set": update})
    await _audit(current_user["id"], "update", "sale_meta", sale_id, {"changed_keys": list(update.keys())})
    return await db.sales.find_one({"id": sale_id}, {"_id": 0})


async def _reverse_sale_side_effects(sale: dict, current_user: dict, *, reason: str) -> dict:
    """Put back everything a sale moved: stock, the customer's running totals,
    the ledger entry and any booking/ticket it spawned.

    iter412 — deleting a sale only ever restored the store's stock column (and
    even that in the wrong units for multi-packs): variant stock, the customer's
    totals, the money in the books and the seat/ticket it sold all stayed
    behind. The journal entry is removed outright while the period is open and
    reversed with a contra entry once it is locked, so the books stay readable
    either way.
    """
    summary = {"stock_restored": 0, "journal_reversed": False, "bookings_released": 0, "tickets_released": 0}

    for item in (sale.get("items") or []):
        if not item.get("product_id"):
            continue
        # Units already handed back by a part refund are on the shelf already —
        # restoring them a second time would invent stock (iter415).
        qty = float(item.get("qty", 1) or 0) - float(item.get("refunded_qty") or 0)
        if qty <= 0:
            continue
        units_per_pack = int(item.get("units_per_pack", 1) or 1)
        base_units = qty * max(1, units_per_pack)
        restore_field = await _stock_field_for(item["product_id"], sale.get("location_id") or "")
        if item.get("variant_id"):
            await db.products.update_one(
                {"id": item["product_id"], "variants.id": item["variant_id"]},
                {"$inc": {"variants.$.stock": qty, restore_field: base_units}},
            )
        else:
            await db.products.update_one(
                {"id": item["product_id"]}, {"$inc": {restore_field: base_units}}
            )
        summary["stock_restored"] += 1

    if sale.get("customer_id"):
        await db.customer_accounts.update_one(
            {"id": sale["customer_id"]},
            {"$inc": {"total_purchases": -1,
                      "total_spent": -(float(sale.get("total", 0) or 0) - float(sale.get("refunded_total") or 0))},
             "$pull": {"receipt_history": {"sale_id": sale.get("id")}}},
        )

    # The money: take the sale back out of the books.
    try:
        from routers.finance._common import reverse_journal_entry
        je = await db.finance_journal_entries.find_one(
            {"idempotency_key": f"sale:{sale.get('id')}", "reversed": {"$ne": True}, "voided": {"$ne": True}},
            {"_id": 0, "id": 1},
        )
        if je:
            await reverse_journal_entry(je["id"], reason=reason, current_user=current_user)
            summary["journal_reversed"] = True
        # Any part refund already taken off this receipt was its own contra
        # entry. With the whole sale coming out of the books, leaving those
        # standing would knock the revenue down twice (iter415).
        async for prior in db.finance_journal_entries.find(
            {"reference": sale.get("id"), "source": "sale_refund",
             "reversed": {"$ne": True}, "voided": {"$ne": True}},
            {"_id": 0, "id": 1},
        ):
            await reverse_journal_entry(prior["id"], reason=f"{reason} (part refund rolled back)",
                                        current_user=current_user)
    except Exception as ex:
        logger.error(f"[finance] could not reverse JE for sale {sale.get('id')}: {ex}")

    # Seats and tickets this sale issued go back on sale too.
    try:
        bk = await db.bookings.delete_many({"sale_id": sale.get("id")})
        tk = await db.event_tickets.delete_many({"sale_id": sale.get("id")})
        summary["bookings_released"] = bk.deleted_count
        summary["tickets_released"] = tk.deleted_count
    except Exception as ex:
        logger.warning(f"Sale {sale.get('id')} booking/ticket release skipped: {ex}")

    if sale.get("deposit_to_account_id"):
        try:
            from routers.chart_accounts import invalidate_balance_cache
            invalidate_balance_cache([sale["deposit_to_account_id"]])
        except Exception:
            pass
    return summary


@router.post("/sales/{sale_id}/undo")
async def undo_sale(sale_id: str, current_user: dict = Depends(get_current_user)):
    """Quick-undo a sale within 60 seconds of creation — typical "oops" flow at the till.
    Reverses stock decrements + marks sale as voided. After 60s, requires admin/director edit instead."""
    sale = await db.sales.find_one({"id": sale_id}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    if sale.get("voided"):
        raise HTTPException(status_code=400, detail="Sale already voided")
    # Time window check — the cashier who made the sale can undo within 60s
    try:
        created = datetime.fromisoformat(sale.get("created_at", "").replace("Z", "+00:00"))
    except Exception:
        raise HTTPException(status_code=400, detail="Sale has invalid created_at")
    age_s = (datetime.now(timezone.utc) - created).total_seconds()
    is_owner = sale.get("created_by") == current_user["id"] or sale.get("cashier_id") == current_user["id"]
    can_force = _can_edit_sale(current_user, sale)
    if age_s > 60 and not can_force:
        raise HTTPException(status_code=403, detail="Undo window (60s) has passed. Ask a director to edit/refund.")
    if age_s <= 60 and not is_owner and not can_force:
        raise HTTPException(status_code=403, detail="Only the cashier who made this sale can undo it")
    # Put the stock, the customer's totals, the money and any seat back.
    await _reverse_sale_side_effects(sale, current_user, reason=f"Sale {sale.get('receipt_number') or sale_id} voided at the till")
    # Mark voided rather than delete (audit trail)
    await db.sales.update_one({"id": sale_id}, {"$set": {
        "voided": True,
        "voided_at": datetime.now(timezone.utc).isoformat(),
        "voided_by": current_user["id"],
        "voided_by_name": current_user.get("name", ""),
    }})
    await db.price_changes.update_many({"sale_id": sale_id}, {"$set": {"voided": True}})
    await _audit(current_user["id"], "void", "sale", sale_id, {"reason": "undo"})
    return {"message": "Sale voided and stock restored", "sale_id": sale_id}


class RefundLine(BaseModel):
    product_id: Optional[str] = None
    variant_id: Optional[str] = None
    qty: float
    name: Optional[str] = None
    model_config = {"extra": "allow"}


class RefundCreate(BaseModel):
    items: List[RefundLine]
    reason: Optional[str] = ""
    refund_method: Optional[str] = None
    model_config = {"extra": "allow"}


def _line_key(item: dict) -> str:
    return f"{item.get('product_id') or item.get('name') or ''}::{item.get('variant_id') or ''}"


def _unit_price(item: dict) -> float:
    """What one of this line costs. Prefer the price actually charged; fall
    back to the line total divided by how many were sold, so a discounted line
    refunds the discounted amount and not the shelf price."""
    sold = float(item.get("qty") or item.get("quantity") or 1) or 1
    line_total = item.get("line_total")
    if line_total not in (None, ""):
        try:
            return float(line_total) / sold
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    try:
        return float(item.get("price") or 0)
    except (TypeError, ValueError):
        return 0.0


def _can_refund_here(user: dict, sale: dict) -> bool:
    """Any cashier standing at the store that rang the sale may return a line;
    admins/directors may do it from anywhere (iter415 — the user asked for
    counter returns without fetching a manager)."""
    if _can_edit_sale(user, sale):
        return True
    if sale.get("cashier_id") == user.get("id") or sale.get("created_by") == user.get("id"):
        return True
    sale_loc = sale.get("location_id") or ""
    if not sale_loc:
        return False
    user_locs = set(user.get("location_ids") or [])
    for key in ("location_id", "active_campus_id"):
        if user.get(key):
            user_locs.add(user[key])
    return sale_loc in user_locs


@router.post("/sales/{sale_id}/refund")
async def refund_sale_lines(sale_id: str, data: RefundCreate, current_user: dict = Depends(get_current_user)):
    """Return part of a receipt — one line, or a few of a line's units.

    Puts just those units back into this store's stock, takes just that money
    back out of the books with its own contra entry, and leaves the rest of the
    receipt standing as a real sale. A whole-receipt return is still a void.
    """
    sale = await db.sales.find_one({"id": sale_id}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    if sale.get("voided"):
        raise HTTPException(status_code=400, detail="This sale was voided — the whole receipt is already refunded")
    if not _can_refund_here(current_user, sale):
        raise HTTPException(status_code=403, detail="You can only refund sales rung up at your own store")
    if not data.items:
        raise HTTPException(status_code=400, detail="Pick at least one line to refund")

    sold_lines = sale.get("items") or []
    by_key = {}
    for idx, it in enumerate(sold_lines):
        by_key.setdefault(_line_key(it), (idx, it))

    refunded_lines: list = []
    amount = 0.0
    for req in data.items:
        key = _line_key(req.model_dump())
        found = by_key.get(key)
        if not found:
            raise HTTPException(status_code=400, detail=f"{req.name or req.product_id} is not on this receipt")
        idx, item = found
        sold_qty = float(item.get("qty") or item.get("quantity") or 0)
        already = float(item.get("refunded_qty") or 0)
        qty = float(req.qty or 0)
        if qty <= 0:
            continue
        if qty > sold_qty - already + 1e-9:
            raise HTTPException(
                status_code=400,
                detail=f"Only {sold_qty - already:g} of {item.get('name') or 'this item'} left to refund on this receipt",
            )
        unit = _unit_price(item)
        line_amount = round(unit * qty, 2)
        amount += line_amount
        refunded_lines.append({
            "index": idx,
            "product_id": item.get("product_id"),
            "variant_id": item.get("variant_id"),
            "name": item.get("name") or item.get("product_name") or "Item",
            "qty": qty,
            "price": unit,
            "line_total": line_amount,
            "units_per_pack": int(item.get("units_per_pack") or 1),
        })

    if not refunded_lines:
        raise HTTPException(status_code=400, detail="Nothing to refund — all quantities were zero")

    amount = round(amount, 2)
    refund_id = f"ref_{uuid.uuid4().hex[:10]}"
    now = datetime.now(timezone.utc).isoformat()
    store_id = sale.get("location_id") or ""

    # Stock: only the units coming back, into THIS store's column.
    for line in refunded_lines:
        if not line["product_id"]:
            continue
        base_units = line["qty"] * max(1, line["units_per_pack"])
        field = await _stock_field_for(line["product_id"], store_id)
        if line.get("variant_id"):
            await db.products.update_one(
                {"id": line["product_id"], "variants.id": line["variant_id"]},
                {"$inc": {"variants.$.stock": line["qty"], field: base_units}},
            )
        else:
            await db.products.update_one({"id": line["product_id"]}, {"$inc": {field: base_units}})

    refund_doc = {
        "id": refund_id,
        "at": now,
        "by": current_user["id"],
        "by_name": current_user.get("name", ""),
        "reason": (data.reason or "").strip(),
        "method": data.refund_method or sale.get("payment_method") or "cash",
        "amount": amount,
        "items": [{k: v for k, v in line.items() if k != "index"} for line in refunded_lines],
    }
    inc_fields = {"refunded_total": amount}
    set_fields = {"last_refund_at": now}
    for line in refunded_lines:
        inc_fields[f"items.{line['index']}.refunded_qty"] = line["qty"]
    await db.sales.update_one({"id": sale_id}, {"$inc": inc_fields, "$set": set_fields,
                                                "$push": {"refunds": refund_doc}})

    # Fully returned line by line? Flag it so the history reads honestly.
    latest = await db.sales.find_one({"id": sale_id}, {"_id": 0})
    fully = all(
        float(it.get("refunded_qty") or 0) >= float(it.get("qty") or it.get("quantity") or 0) - 1e-9
        for it in (latest.get("items") or [])
    ) if (latest.get("items") or []) else False
    if fully:
        await db.sales.update_one({"id": sale_id}, {"$set": {"fully_refunded": True}})
        latest["fully_refunded"] = True

    if sale.get("customer_id"):
        await db.customer_accounts.update_one({"id": sale["customer_id"]}, {"$inc": {"total_spent": -amount}})

    # The money: its own contra entry, because the rest of the receipt stands.
    journal_posted = False
    if (sale.get("payment_status") or "").lower() == "paid":
        try:
            from routers.finance.postings import post_sale_refund
            je = await post_sale_refund(sale, amount, current_user,
                                        refund_id=refund_id, reason=refund_doc["reason"])
            journal_posted = bool(je)
        except Exception as ex:
            logger.error(f"[finance] refund JE post failed for {sale_id}: {ex}")
    if sale.get("deposit_to_account_id"):
        try:
            from routers.chart_accounts import invalidate_balance_cache
            invalidate_balance_cache([sale["deposit_to_account_id"]])
        except Exception:
            pass

    await _audit(current_user["id"], "refund", "sale", sale_id,
                 {"refund_id": refund_id, "amount": amount,
                  "lines": len(refunded_lines), "reason": refund_doc["reason"]})

    return {
        "message": f"Refunded {amount:,.0f} on {len(refunded_lines)} line(s) — stock restored",
        "refund": refund_doc,
        "journal_posted": journal_posted,
        "fully_refunded": fully,
        "refunded_total": float(latest.get("refunded_total") or amount),
        "sale": latest,
    }


class ExchangeCreate(BaseModel):
    returns: List[RefundLine]
    items: List[dict]
    payment_method: Optional[str] = None
    reason: Optional[str] = "Exchange"
    total: Optional[float] = None
    model_config = {"extra": "allow"}


@router.post("/sales/{sale_id}/exchange")
async def exchange_sale_lines(sale_id: str, data: ExchangeCreate, current_user: dict = Depends(get_current_user)):
    """Swap a returned item for another there and then — the customer pays, or
    is given, only the difference.

    It is a part refund and a fresh sale stitched together: the refund puts the
    returned units back and takes that money out, the new sale takes the
    replacement units off the shelf and puts its money in, so the ledger nets to
    exactly the difference that crossed the counter (iter416).
    """
    if not data.items:
        raise HTTPException(status_code=400, detail="Put the replacement items in the basket first")

    refund = await refund_sale_lines(
        sale_id,
        RefundCreate(items=data.returns, reason=data.reason or "Exchange",
                     refund_method="exchange"),
        current_user,
    )
    original = refund["sale"]
    refunded = float(refund["refund"]["amount"])
    new_total = float(data.total if data.total is not None
                      else sum(float(i.get("line_total") if i.get("line_total") not in (None, "")
                                     else float(i.get("price") or 0) * float(i.get("qty") or 0))
                               for i in data.items))
    difference = round(new_total - refunded, 2)

    new_sale = await create_sale(SaleCreate(
        items=data.items,
        customer_name=original.get("customer_name") or "Walk-in Customer",
        customer_phone=original.get("customer_phone"),
        customer_id=original.get("customer_id"),
        total=new_total,
        payment_method=data.payment_method or original.get("payment_method") or "cash",
        location_id=original.get("location_id"),
        notes=f"Exchange against receipt {original.get('receipt_number') or sale_id}",
    ), current_user)

    new_id = new_sale.get("id") if isinstance(new_sale, dict) else None
    await db.sales.update_one({"id": new_id}, {"$set": {
        "exchange_of": sale_id,
        "exchange_credit": refunded,
        "exchange_difference": difference,
    }})
    await db.sales.update_one({"id": sale_id}, {"$set": {"exchanged_for": new_id}})

    if difference >= 0:
        message = (f"Exchanged — {('customer pays ' + format(difference, ',.0f')) if difference else 'nothing to pay'}")
    else:
        message = f"Exchanged — give back {abs(difference):,.0f}"
    return {
        "message": message,
        "refund": refund["refund"],
        "credit": refunded,
        "new_total": new_total,
        "difference": difference,
        "sale": {**(new_sale if isinstance(new_sale, dict) else {}),
                 "exchange_of": sale_id, "exchange_credit": refunded,
                 "exchange_difference": difference},
        "original": refund["sale"],
    }


@router.get("/sales/refund-report")
async def refund_report(start: Optional[str] = None, end: Optional[str] = None,
                        location_id: Optional[str] = None,
                        current_user: dict = Depends(get_current_user)):
    """What keeps coming back — by product and by reason.

    Counted by the day the refund was GIVEN, so it reconciles with the till.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start = (start or today)[:10]
    end = (end or today)[:10]
    window = {"$gte": f"{start}T00:00:00", "$lte": f"{end}T23:59:59.999999"}

    query: dict = {"refunds.at": window}
    loc = location_id or current_user.get("active_campus_id") or current_user.get("location_id") or ""
    if loc:
        query["location_id"] = loc

    by_reason: dict = {}
    by_product: dict = {}
    total_amount = 0.0
    total_count = 0
    total_qty = 0.0
    sales = await db.sales.find(query, {"_id": 0, "refunds": 1, "receipt_number": 1}).to_list(5000)
    for sale in sales:
        for ref in (sale.get("refunds") or []):
            at = str(ref.get("at") or "")
            if not (window["$gte"] <= at <= window["$lte"]):
                continue
            reason = (ref.get("reason") or "").strip() or "No reason given"
            amount = float(ref.get("amount") or 0)
            total_amount += amount
            total_count += 1
            r = by_reason.setdefault(reason, {"reason": reason, "count": 0, "qty": 0.0, "amount": 0.0})
            r["count"] += 1
            r["amount"] += amount
            for line in (ref.get("items") or []):
                qty = float(line.get("qty") or 0)
                line_amount = float(line.get("line_total") or 0)
                total_qty += qty
                r["qty"] += qty
                key = line.get("product_id") or line.get("name") or "Unknown"
                p = by_product.setdefault(key, {
                    "product_id": line.get("product_id"), "name": line.get("name") or "Item",
                    "qty": 0.0, "amount": 0.0, "count": 0, "reasons": {},
                })
                p["qty"] += qty
                p["amount"] += line_amount
                p["count"] += 1
                p["reasons"][reason] = round(p["reasons"].get(reason, 0) + qty, 2)

    def _round(rows, keys):
        for row in rows:
            for k in keys:
                row[k] = round(row[k], 2)
        return rows

    products = _round(sorted(by_product.values(), key=lambda r: -r["qty"]), ["qty", "amount"])
    reasons = _round(sorted(by_reason.values(), key=lambda r: -r["amount"]), ["qty", "amount"])
    store_name = ""
    if loc:
        store = await db.locations.find_one({"id": loc}, {"_id": 0, "name": 1})
        store_name = (store or {}).get("name", "")
    return {
        "start": start, "end": end, "location_id": loc, "store_name": store_name,
        "refunds_count": total_count,
        "refunds_total": round(total_amount, 2),
        "items_returned": round(total_qty, 2),
        "by_product": products,
        "by_reason": reasons,
        "worst": products[0] if products else None,
    }


# ========== DRAFT / PARKED SALES ==========

@router.get("/sales/z-report")
async def z_report(
    date: Optional[str] = None,
    location_id: Optional[str] = None,
    cashier_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
):
    """End-of-day takings for one till (iter414).

    Everything rung up at this till on this date: what was sold, what came in by
    each payment method, what was voided, and — if shifts were used — the cash
    that should be in the drawer against what was counted.
    """
    day = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    loc = location_id or current_user.get("active_campus_id") or current_user.get("location_id") or ""
    window = {"$gte": f"{day}T00:00:00", "$lte": f"{day}T23:59:59.999999"}
    query: dict = {"created_at": window}
    if loc:
        query["location_id"] = loc
    if cashier_id:
        query["cashier_id"] = cashier_id

    sales = await db.sales.find(query, {"_id": 0}).sort("created_at", 1).to_list(5000)
    live = [s for s in sales if not s.get("voided")]
    voided = [s for s in sales if s.get("voided")]

    by_method: dict = {}
    by_cashier: dict = {}
    items_sold = 0
    gross = discounts = tax = 0.0
    for s in live:
        total = float(s.get("total") or 0)
        gross += total
        discounts += float(s.get("discount") or 0)
        tax += float(s.get("tax") or 0)
        items_sold += sum(int(i.get("qty") or 0) for i in (s.get("items") or []))
        method = (s.get("payment_method") or "unknown").lower()
        m = by_method.setdefault(method, {"method": method, "count": 0, "total": 0.0})
        m["count"] += 1
        m["total"] += total
        name = s.get("cashier_name") or s.get("created_by_name") or "Unknown"
        c = by_cashier.setdefault(name, {"cashier": name, "count": 0, "total": 0.0})
        c["count"] += 1
        c["total"] += total

    receipts = [s.get("receipt_number") for s in sales if s.get("receipt_number")]
    # Part refunds given out TODAY, even against a receipt from an earlier day.
    refund_query: dict = {"refunds.at": window}
    if loc:
        refund_query["location_id"] = loc
    refunds_total = 0.0
    refunds_count = 0
    refunded_sales = await db.sales.find(refund_query, {"_id": 0, "refunds": 1, "cashier_id": 1}).to_list(2000)
    for s in refunded_sales:
        if cashier_id and s.get("cashier_id") != cashier_id:
            continue
        for r in (s.get("refunds") or []):
            at = str(r.get("at") or "")
            if at >= window["$gte"] and at <= window["$lte"]:
                refunds_total += float(r.get("amount") or 0)
                refunds_count += 1

    shift_query = {"opened_at": window, "status": "closed"}
    if loc:
        shift_query["location_id"] = loc
    if cashier_id:
        shift_query["cashier_id"] = cashier_id
    shifts = await db.shifts.find(shift_query, {"_id": 0}).to_list(100)
    drawer = {
        "shifts": len(shifts),
        "opening_cash": sum(float(s.get("opening_cash") or 0) for s in shifts),
        "cash_drops": sum(float(s.get("cash_drops_total") or 0) for s in shifts),
        "expected_cash": sum(float(s.get("expected_cash") or 0) for s in shifts),
        "counted_cash": sum(float(s.get("closing_cash") or 0) for s in shifts),
        "variance": sum(float(s.get("variance") or 0) for s in shifts),
    }

    store = None
    if loc:
        store = await db.locations.find_one({"id": loc}, {"_id": 0, "name": 1})

    return {
        "date": day,
        "location_id": loc,
        "store_name": (store or {}).get("name", ""),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generated_by": current_user.get("name") or current_user.get("email", ""),
        "sales_count": len(live),
        "items_sold": items_sold,
        "gross": round(gross, 2),
        "discounts": round(discounts, 2),
        "tax": round(tax, 2),
        "net": round(gross - discounts - refunds_total, 2),
        "average_sale": round(gross / len(live), 2) if live else 0,
        "refunds_count": refunds_count,
        "refunds_total": round(refunds_total, 2),
        "voided_count": len(voided),
        "voided_total": round(sum(float(s.get("total") or 0) for s in voided), 2),
        "by_method": sorted(by_method.values(), key=lambda m: -m["total"]),
        "by_cashier": sorted(by_cashier.values(), key=lambda c: -c["total"]),
        "first_receipt": receipts[0] if receipts else "",
        "last_receipt": receipts[-1] if receipts else "",
        "drawer": drawer,
    }


@router.get("/sales/drafts")
async def list_draft_sales(location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """List parked/draft sales for the current kiosk/location (shared with all staff at this campus)."""
    loc_id = location_id or current_user.get("active_campus_id") or current_user.get("location_id") or ""
    query = {"status": "draft"}
    if loc_id:
        query["location_id"] = loc_id
    drafts = await db.sale_drafts.find(query, {"_id": 0}).sort("created_at", -1).to_list(50)
    return drafts


# ========== CASHIER SHIFTS (open / close with cash counts + variance report) ==========

@router.get("/shifts/current")
async def get_current_shift(location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Return the current OPEN shift for this user at this location (or None)."""
    loc_id = location_id or current_user.get("location_id") or current_user.get("active_campus_id") or ""
    query = {"cashier_id": current_user["id"], "status": "open"}
    if loc_id:
        query["location_id"] = loc_id
    return await db.shifts.find_one(query, {"_id": 0})


@router.post("/shifts/open")
async def open_shift(data: dict, current_user: dict = Depends(get_current_user)):
    """Open a cashier shift with declared starting cash count.
    One open shift per (cashier, location). Auto-prevents double-opens."""
    loc_id = data.get("location_id") or current_user.get("location_id") or current_user.get("active_campus_id") or ""
    existing = await db.shifts.find_one({"cashier_id": current_user["id"], "location_id": loc_id, "status": "open"})
    if existing:
        raise HTTPException(status_code=400, detail="You already have an open shift at this location. Close it first.")
    shift_id = f"shift_{uuid.uuid4().hex[:8]}"
    doc = {
        "id": shift_id,
        "cashier_id": current_user["id"],
        "cashier_name": current_user.get("name", "Unknown"),
        "location_id": loc_id,
        "currency": data.get("currency", "UGX"),
        "opening_cash": float(data.get("opening_cash") or 0),
        "opened_at": datetime.now(timezone.utc).isoformat(),
        "status": "open",
        "notes": data.get("notes", ""),
    }
    await db.shifts.insert_one(doc)
    doc.pop("_id", None)
    await _audit(current_user["id"], "open", "shift", shift_id, {"opening_cash": doc["opening_cash"]})
    return doc


@router.post("/shifts/{shift_id}/close")
async def close_shift(shift_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Close a shift: enter declared closing cash → system computes variance vs expected cash."""
    shift = await db.shifts.find_one({"id": shift_id}, {"_id": 0})
    if not shift:
        raise HTTPException(status_code=404, detail="Shift not found")
    if shift.get("status") != "open":
        raise HTTPException(status_code=400, detail="Shift already closed")
    if shift.get("cashier_id") != current_user["id"] and not _can_edit_sale(current_user, shift):
        raise HTTPException(status_code=403, detail="Only the cashier or an admin/director can close this shift")
    closing_cash = float(data.get("closing_cash") or 0)
    # Compute cash sales during this shift
    opened_at = shift.get("opened_at")
    closed_at = datetime.now(timezone.utc).isoformat()
    sales_in_shift = await db.sales.aggregate([{"$match": {
        "cashier_id": shift["cashier_id"],
        "location_id": shift["location_id"],
        "payment_method": "cash",
        "created_at": {"$gte": opened_at, "$lte": closed_at},
        "voided": {"$ne": True},
    }}, {"$group": {"_id": None, "total": {"$sum": "$total"}, "count": {"$sum": 1}}}]).to_list(1)
    cash_sales_total = sales_in_shift[0]["total"] if sales_in_shift else 0
    cash_sales_count = sales_in_shift[0]["count"] if sales_in_shift else 0
    # Cash drops during shift
    drops_in_shift = await db.cash_drops.aggregate([{"$match": {
        "location_id": shift["location_id"],
        "created_by": shift["cashier_id"],
        "created_at": {"$gte": opened_at, "$lte": closed_at},
    }}, {"$group": {"_id": None, "total": {"$sum": "$amount"}}}]).to_list(1)
    cash_drops_total = drops_in_shift[0]["total"] if drops_in_shift else 0
    expected_cash = shift.get("opening_cash", 0) + cash_sales_total - cash_drops_total
    variance = closing_cash - expected_cash
    update = {
        "status": "closed",
        "closing_cash": closing_cash,
        "closed_at": closed_at,
        "closed_by": current_user["id"],
        "cash_sales_total": cash_sales_total,
        "cash_sales_count": cash_sales_count,
        "cash_drops_total": cash_drops_total,
        "expected_cash": expected_cash,
        "variance": variance,
        "variance_notes": data.get("variance_notes", ""),
    }
    await db.shifts.update_one({"id": shift_id}, {"$set": update})
    await _audit(current_user["id"], "close", "shift", shift_id, {"variance": variance})
    return {**shift, **update}


@router.get("/shifts")
async def list_shifts(
    location_id: Optional[str] = None,
    cashier_id: Optional[str] = None,
    status: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    """List shifts. Cashiers see their own only; admins/directors see all in their scope."""
    query = {}
    if location_id:
        query["location_id"] = location_id
    if status:
        query["status"] = status
    if cashier_id:
        query["cashier_id"] = cashier_id
    elif not (is_system_admin(current_user) or (current_user.get("role") or "").lower() in {"admin", "director", "executive director", "adviser", "manager"}):
        query["cashier_id"] = current_user["id"]
    return await db.shifts.find(query, {"_id": 0}).sort("opened_at", -1).limit(200).to_list(200)


@router.get("/cash-reconciliation/daily")
async def daily_cash_reconciliation(
    date: Optional[str] = None,
    location_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    """Daily cash reconciliation: aggregates all closed shifts at a location on a date.
    Returns total cash sales, drops, expected, counted, total variance + per-cashier breakdown
    + flags individuals with repeated negative discrepancies."""
    if not date:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start = date + "T00:00:00"
    end = date + "T23:59:59"
    query = {"opened_at": {"$gte": start, "$lte": end + ".999"}, "status": "closed"}
    if location_id:
        query["location_id"] = location_id
    else:
        scope = current_user.get("location_id") or current_user.get("active_campus_id")
        if scope:
            query["location_id"] = scope
    shifts = await db.shifts.find(query, {"_id": 0}).sort("opened_at", 1).to_list(200)
    by_cashier = {}
    totals = {"opening_cash": 0, "cash_sales": 0, "cash_drops": 0, "expected": 0, "counted": 0, "variance": 0, "shifts": 0}
    for s in shifts:
        cid = s.get("cashier_id") or "unknown"
        if cid not in by_cashier:
            by_cashier[cid] = {"cashier_id": cid, "cashier_name": s.get("cashier_name", ""), "shifts": 0, "opening_cash": 0, "cash_sales": 0, "cash_drops": 0, "expected": 0, "counted": 0, "variance": 0, "shift_ids": []}
        c = by_cashier[cid]
        c["shifts"] += 1
        c["opening_cash"] += s.get("opening_cash", 0)
        c["cash_sales"] += s.get("cash_sales_total", 0)
        c["cash_drops"] += s.get("cash_drops_total", 0)
        c["expected"] += s.get("expected_cash", 0)
        c["counted"] += s.get("closing_cash", 0)
        c["variance"] += s.get("variance", 0)
        c["shift_ids"].append(s.get("id"))
        for k in ("opening_cash", "cash_sales", "cash_drops", "expected", "counted", "variance"):
            totals[k] += s.get(k.replace("cash_sales", "cash_sales_total").replace("cash_drops", "cash_drops_total").replace("expected", "expected_cash").replace("counted", "closing_cash") if k in ("cash_sales","cash_drops","expected","counted") else k, 0)
        totals["shifts"] += 1
    # Flag cashiers with repeated negative variance — look at last 30 days
    flagged = []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    for cid, info in by_cashier.items():
        if info["variance"] < 0:
            past = await db.shifts.count_documents({
                "cashier_id": cid,
                "status": "closed",
                "variance": {"$lt": 0},
                "closed_at": {"$gte": cutoff},
            })
            if past >= 3:
                flagged.append({"cashier_id": cid, "cashier_name": info["cashier_name"], "neg_shifts_30d": past})
    return {
        "date": date,
        "location_id": location_id or current_user.get("location_id"),
        "totals": totals,
        "by_cashier": list(by_cashier.values()),
        "flagged_cashiers": flagged,
    }


@router.get("/payroll-reconciliation")
async def payroll_reconciliation(
    period: Optional[str] = None,
    location_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user)
):
    """Payroll reconciliation: compares aggregated payroll expense vs sum of paid payslips.
    Flags discrepancies for auditors during end-of-month close."""
    if not period:
        period = datetime.now(timezone.utc).strftime("%Y-%m")
    payslip_query = {"period": period, "status": "paid"}
    expense_query = {"source": "hr_payroll_aggregate", "payroll_period": period}
    if location_id:
        payslip_query["location_id"] = location_id
        expense_query["location_id"] = location_id
    else:
        scope = current_user.get("location_id") or current_user.get("active_campus_id")
        if scope:
            payslip_query["location_id"] = scope
            expense_query["location_id"] = scope
    payslips = await db.hr_payslips.find(payslip_query, {"_id": 0}).to_list(2000)
    expenses = await db.expenses.find(expense_query, {"_id": 0}).to_list(2000)
    payslip_total = sum(float(p.get("net_salary") or 0) for p in payslips)
    expense_total = sum(float(e.get("amount") or 0) for e in expenses)
    variance = expense_total - payslip_total
    return {
        "period": period,
        "location_id": location_id or current_user.get("location_id"),
        "paid_payslips_count": len(payslips),
        "paid_payslips_total": payslip_total,
        "aggregated_expense_count": len(expenses),
        "aggregated_expense_total": expense_total,
        "variance": variance,
        "is_balanced": abs(variance) < 1,
        "expense_dates": sorted({e.get("date") for e in expenses}),
    }
    """List parked/draft sales for the current kiosk/location (shared with all staff at this campus)."""
    loc_id = current_user.get("active_campus_id") or current_user.get("location_id") or ""
    query = {"status": "draft"}
    if loc_id:
        query["location_id"] = loc_id
    drafts = await db.sale_drafts.find(query, {"_id": 0}).sort("created_at", -1).to_list(50)
    return drafts


# ========== CASH MANAGEMENT (drawer transfers to safe / bank) ==========

@router.post("/cash-drops")
async def create_cash_drop(data: dict, current_user: dict = Depends(get_current_user)):
    """Record a cash transfer from a POS drawer to a safe / bank / central account.
    Body: { amount, currency, location_id (drawer), destination ('safe' | 'bank' | account_id),
            notes?, attachments? }
    Creates an audit-loggable record + (optional) financial transfer if a target account_id is given."""
    amount = float(data.get("amount") or 0)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be > 0")
    loc_id = data.get("location_id") or current_user.get("location_id") or current_user.get("active_campus_id") or ""
    dest = (data.get("destination") or "safe").strip()
    drop_id = f"drop_{uuid.uuid4().hex[:8]}"
    doc = {
        "id": drop_id,
        "amount": amount,
        "currency": data.get("currency") or "UGX",
        "location_id": loc_id,
        "destination": dest,
        "destination_account_id": data.get("destination_account_id"),
        "notes": data.get("notes", ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
        "created_by_name": current_user.get("name", ""),
    }
    await db.cash_drops.insert_one(doc)
    doc.pop("_id", None)
    await _audit(current_user["id"], "create", "cash_drop", drop_id, {"amount": amount, "destination": dest})
    return doc


@router.get("/cash-drops")
async def list_cash_drops(location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """List recent cash drops for the user's campus or a specific location."""
    query = {}
    if location_id:
        query["location_id"] = location_id
    else:
        loc = current_user.get("location_id") or current_user.get("active_campus_id")
        if loc:
            query["location_id"] = loc
    return await db.cash_drops.find(query, {"_id": 0}).sort("created_at", -1).limit(200).to_list(200)


@router.get("/cash-drops/balance/{location_id}")
async def cash_drawer_balance(location_id: str, current_user: dict = Depends(get_current_user)):
    """Compute current cash-on-hand at a location: sum(cash sales) − sum(cash drops)."""
    # Sum of paid cash sales (not voided) at this location
    sales_agg = await db.sales.aggregate([
        {"$match": {"location_id": location_id, "payment_method": "cash", "voided": {"$ne": True}}},
        {"$group": {"_id": None, "total": {"$sum": "$total"}}}
    ]).to_list(1)
    total_in = sales_agg[0]["total"] if sales_agg else 0

    drops_agg = await db.cash_drops.aggregate([
        {"$match": {"location_id": location_id}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
    ]).to_list(1)
    total_out = drops_agg[0]["total"] if drops_agg else 0

    return {
        "location_id": location_id,
        "cash_in": total_in,
        "cash_dropped": total_out,
        "cash_on_hand": total_in - total_out,
    }


@router.post("/sales/drafts")
async def create_draft_sale(data: dict, current_user: dict = Depends(get_current_user)):
    """Park/save an in-progress sale so it can be reopened later (by anyone at the same campus)."""
    draft_id = f"draft_{uuid.uuid4().hex[:8]}"
    loc_id = data.get("location_id") or current_user.get("active_campus_id") or current_user.get("location_id") or ""
    doc = {
        "id": draft_id,
        "status": "draft",
        "items": data.get("items", []),
        "customer_name": data.get("customer_name", "Walk-in Customer"),
        "customer_id": data.get("customer_id"),
        "customer_phone": data.get("customer_phone"),
        "payment_method": data.get("payment_method", "cash"),
        "total": float(data.get("total", 0)),
        "notes": data.get("notes", ""),
        "location_id": loc_id,
        "parked_by": current_user["id"],
        "parked_by_name": current_user.get("name", ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.sale_drafts.insert_one(doc)
    doc.pop("_id", None)
    return doc


@router.delete("/sales/drafts/{draft_id}")
async def delete_draft_sale(draft_id: str, current_user: dict = Depends(get_current_user)):
    """Discard a parked draft sale."""
    await db.sale_drafts.delete_one({"id": draft_id})
    return {"message": "Draft discarded"}


@router.get("/sales/by-receipt/{receipt_number}")
async def get_sale_by_receipt(receipt_number: str):
    """Public — look up a sale by its receipt number (used for QR code tracing)."""
    sale = await db.sales.find_one({"$or": [{"receipt_number": receipt_number}, {"id": receipt_number}]}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Receipt not found")
    # Return minimal, non-sensitive fields
    return {
        "receipt_number": sale.get("receipt_number", sale.get("id")),
        "created_at": sale.get("created_at"),
        "total": sale.get("total"),
        "customer_name": sale.get("customer_name"),
        "cashier": sale.get("cashier"),
        "items": [{"name": i.get("name"), "qty": i.get("qty"), "unit_price": i.get("unit_price")} for i in (sale.get("items") or [])],
        "payment_method": sale.get("payment_method"),
        "payment_status": sale.get("payment_status", "paid"),
        "location_id": sale.get("location_id"),
        "store_name": sale.get("store_name"),
    }

@router.delete("/sales/{sale_id}")
async def delete_sale(sale_id: str, current_user: dict = Depends(get_current_user)):
    """Delete a sale entry with time-based approval tiers:
    - Within 5 min: user can delete own entry
    - 5-30 min: manager approval needed
    - 7+ days: director approval needed
    - 30+ days: admin only"""
    sale = await db.sales.find_one({"id": sale_id}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    
    created = sale.get("created_at", "")
    role_level = get_role_level(current_user.get("role", ""))
    is_owner = sale.get("created_by") == current_user["id"]
    
    minutes_old = 999999
    if created:
        try:
            from dateutil.parser import parse as dt_parse
            age = datetime.now(timezone.utc) - dt_parse(created).replace(tzinfo=timezone.utc)
            minutes_old = age.total_seconds() / 60
        except Exception:
            pass
    
    can_delete = False
    if role_level >= 10:  # Admin — always
        can_delete = True
    elif minutes_old <= 5 and is_owner:  # Own entry within 5 min
        can_delete = True
    elif minutes_old <= 30 and role_level >= 7:  # Manager+ within 30 min
        can_delete = True
    elif minutes_old <= (7 * 24 * 60) and role_level >= 8:  # Director+ within 7 days
        can_delete = True
    elif minutes_old <= (30 * 24 * 60) and role_level >= 8:  # Director+ within 30 days
        can_delete = True
    
    if not can_delete:
        if minutes_old <= 30:
            raise HTTPException(status_code=403, detail="Manager approval required to delete entries older than 5 minutes")
        elif minutes_old <= (7 * 24 * 60):
            raise HTTPException(status_code=403, detail="Director approval required to delete entries older than 30 minutes")
        else:
            raise HTTPException(status_code=403, detail="Only administrators can delete entries older than 30 days")
    
    # A voided sale has already given everything back — don't do it twice.
    if sale.get("voided"):
        await db.sales.delete_one({"id": sale_id})
        await _audit(current_user["id"], "delete", "sale", sale_id, {"was_voided": True})
        return {"message": "Voided sale removed", "stock_restored": 0,
                "journal_reversed": False, "bookings_released": 0, "tickets_released": 0}

    # Undo everything the sale did, THEN remove it.
    reversal = await _reverse_sale_side_effects(
        sale, current_user,
        reason=f"Sale {sale.get('receipt_number') or sale_id} deleted by {current_user.get('name') or current_user['id']}",
    )
    await db.sales.delete_one({"id": sale_id})
    await _audit(current_user["id"], "delete", "sale", sale_id, {
        "receipt_number": sale.get("receipt_number"),
        "total": sale.get("total"),
        **reversal,
    })
    parts = ["Sale deleted", f"stock restored on {reversal['stock_restored']} item(s)"]
    if reversal["journal_reversed"]:
        parts.append("takings removed from the books")
    if reversal["bookings_released"] or reversal["tickets_released"]:
        parts.append(f"{reversal['bookings_released'] + reversal['tickets_released']} booking(s) released")
    return {"message": " — ".join(parts), **reversal}


# ========== SALES EXPORT / IMPORT ==========

@router.get("/sales/export")
async def export_sales(location_id: Optional[str] = None, date_from: Optional[str] = None, date_to: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Export sales data as JSON for the given location/date range."""
    query = {**await get_campus_filter(current_user)}
    if location_id:
        query["location_id"] = location_id
    if date_from or date_to:
        query["created_at"] = {}
        if date_from:
            query["created_at"]["$gte"] = date_from
        if date_to:
            query["created_at"]["$lte"] = date_to + "T23:59:59"
    sales = await db.sales.find(query, {"_id": 0}).sort("created_at", -1).to_list(5000)
    return {"sales": sales, "count": len(sales)}


@router.post("/sales/import")
async def import_sales(data: dict, current_user: dict = Depends(require_manager)):
    """Import sales data from JSON array."""
    sales_data = data.get("sales", [])
    if not sales_data:
        raise HTTPException(status_code=400, detail="No sales data provided")
    imported = 0
    for sale in sales_data:
        sale_id = f"inv_{str(uuid.uuid4())[:8].upper()}"
        doc = {
            "id": sale_id,
            "items": sale.get("items", []),
            "customer_name": sale.get("customer_name", "Imported"),
            "total": float(sale.get("total", 0)),
            "payment_method": sale.get("payment_method", "cash"),
            "location_id": sale.get("location_id", current_user.get("location_id", "")),
            "notes": sale.get("notes", "Imported"),
            "created_at": sale.get("created_at", datetime.now(timezone.utc).isoformat()),
            "created_by": current_user["id"],
            "cashier": current_user.get("name", "Import"),
        }
        await db.sales.insert_one(doc)
        imported += 1
    await _audit(current_user["id"], "create", "sales_import", None, {"count": imported})
    return {"imported": imported}
