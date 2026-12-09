"""Commercial invoices for a shipment, and what a used thing is worth.

Customs wants a value against every line. For used goods the defensible figure is
the lowest this kind of item has ever been declared at before — not a guess and
not the retail price of a new one. The valuation run looks that figure up, the
invoice is built from what is actually packed, and every line stays editable
before it is printed. Paperwork only: nothing here posts to the books.
"""
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from deps import db, logger, require_admin, _audit

from ._common import _resolve_group, _sort_items_for_invoice

router = APIRouter(prefix="/api", tags=["shipments"])

MIN_USED_VALUE = 1.0   # customs will not take a zero


def _key(name: str) -> str:
    """Two spellings of the same thing should value the same."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", "", (name or "").lower())).strip()


async def _lowest_used_prices(exclude_shipment: str = "") -> dict:
    """The lowest value each kind of used item has been declared at before.

    The shipment being valued is left out: counting its own figures would make
    every line "already the lowest" and the run would do nothing.
    """
    lowest: dict = {}
    async for s in db.shipments.find({"id": {"$ne": exclude_shipment}},
                                    {"_id": 0, "id": 1, "name": 1, "items": 1}):
        for it in (s.get("items") or []):
            if (it.get("condition") or "used").lower() != "used":
                continue
            value = float(it.get("value_usd") or 0)
            if value < MIN_USED_VALUE:
                continue
            k = _key(it.get("name"))
            if not k:
                continue
            seen = lowest.get(k)
            if not seen or value < seen["value_usd"]:
                lowest[k] = {"value_usd": value, "from_shipment": s.get("name") or s.get("id")}
    return lowest


@router.post("/shipments/{shipment_id}/value-used")
async def value_used_items(shipment_id: str, apply: bool = False,
                           current_user: dict = Depends(require_admin)):
    """Price every used line at the lowest this kind of item has gone out at.

    Runs as a preview by default (`apply=false`): it reports what each line would
    change to and where that figure comes from, and touches nothing. New items are
    never re-valued, and a line already at or below the lowest is left alone.
    """
    s = await db.shipments.find_one({"id": shipment_id}, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")

    lowest = await _lowest_used_prices(exclude_shipment=shipment_id)
    changes, unchanged, no_guide = [], 0, []
    items = list(s.get("items") or [])
    for it in items:
        if (it.get("condition") or "used").lower() != "used":
            unchanged += 1
            continue
        guide = lowest.get(_key(it.get("name")))
        current = float(it.get("value_usd") or 0)
        if not guide:
            no_guide.append(it.get("name") or it.get("id"))
            continue
        target = round(max(guide["value_usd"], MIN_USED_VALUE), 2)
        if current and current <= target + 0.001:
            unchanged += 1
            continue
        changes.append({
            "item_id": it.get("id"), "name": it.get("name"),
            "qty": int(it.get("qty_acquired") or 0),
            "was": round(current, 2), "now": target,
            "based_on": guide["from_shipment"],
        })
        if apply:
            it["value_usd"] = target
            it["valued_at"] = datetime.now(timezone.utc).isoformat()
            it["valued_from"] = guide["from_shipment"]

    if apply and changes:
        await db.shipments.update_one({"id": shipment_id}, {"$set": {"items": items}})
        await _audit(current_user["id"], "value", "shipment", shipment_id,
                     {"lines": len(changes), "basis": "lowest recorded used price"})

    return {
        "applied": bool(apply and changes),
        "changed": changes,
        "left_alone": unchanged,
        "no_previous_price": no_guide,
        "total_after": round(sum(float(i.get("value_usd") or 0) * int(i.get("qty_acquired") or 0)
                                 for i in items), 2),
    }


def _lines_from_items(items: list, units: list) -> list:
    out = []
    for it in _sort_items_for_invoice(items, units or []):
        qty = int(it.get("qty_acquired") or 0)
        unit = round(float(it.get("value_usd") or 0), 2)
        out.append({
            "id": f"ivl_{uuid.uuid4().hex[:8]}",
            "item_id": it.get("id"),
            "description": (it.get("name") or "")[:120],
            "hs_code": it.get("hs_code") or "",
            "condition": (it.get("condition") or "used").lower(),
            "qty": qty,
            "unit_value_usd": unit,
            "line_total_usd": round(unit * qty, 2),
        })
    return out


def _totals(lines: list) -> dict:
    for ln in lines:
        ln["qty"] = int(ln.get("qty") or 0)
        ln["unit_value_usd"] = round(float(ln.get("unit_value_usd") or 0), 2)
        ln["line_total_usd"] = round(ln["unit_value_usd"] * ln["qty"], 2)
    return {
        "total_qty": sum(ln["qty"] for ln in lines),
        "total_usd": round(sum(ln["line_total_usd"] for ln in lines), 2),
    }


@router.post("/shipments/{shipment_id}/invoice")
async def build_invoice(shipment_id: str, group: Optional[str] = None,
                        current_user: dict = Depends(require_admin)):
    """Build the invoice from what is packed. Rebuilding replaces the draft."""
    s = await db.shipments.find_one({"id": shipment_id}, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")
    items, group_meta = _resolve_group(s, group)
    lines = _lines_from_items(items, s.get("packing_units") or [])
    if not lines:
        raise HTTPException(status_code=400, detail="Nothing is packed on this shipment yet")

    existing = await db.shipment_invoices.find_one(
        {"shipment_id": shipment_id, "group": group or ""}, {"_id": 0, "id": 1, "number": 1})
    now = datetime.now(timezone.utc)
    doc = {
        "id": existing["id"] if existing else f"sinv_{uuid.uuid4().hex[:10]}",
        "number": existing["number"] if existing else f"CI-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:4].upper()}",
        "shipment_id": shipment_id,
        "shipment_name": s.get("name") or "",
        "group": group or "",
        "consignee_name": (group_meta or {}).get("consignee_name", ""),
        "consignee_address": (group_meta or {}).get("consignee_address", ""),
        "currency": "USD",
        "status": "draft",
        "lines": lines,
        **_totals(lines),
        "built_at": now.isoformat(),
        "built_by": current_user.get("name") or current_user.get("email"),
    }
    await db.shipment_invoices.update_one(
        {"shipment_id": shipment_id, "group": group or ""}, {"$set": doc}, upsert=True)
    await _audit(current_user["id"], "build", "shipment_invoice", doc["id"],
                 {"lines": len(lines), "total_usd": doc["total_usd"]})
    return doc


@router.get("/shipments/{shipment_id}/invoice")
async def get_invoice(shipment_id: str, group: Optional[str] = None,
                      current_user: dict = Depends(require_admin)):
    doc = await db.shipment_invoices.find_one(
        {"shipment_id": shipment_id, "group": group or ""}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="No invoice built for this shipment yet")
    return doc


@router.put("/shipments/{shipment_id}/invoice")
async def update_invoice(shipment_id: str, data: dict, group: Optional[str] = None,
                         current_user: dict = Depends(require_admin)):
    """Save edited lines. Line and invoice totals are worked out here, not sent in."""
    doc = await db.shipment_invoices.find_one(
        {"shipment_id": shipment_id, "group": group or ""}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="No invoice built for this shipment yet")
    lines = data.get("lines")
    patch: dict = {}
    if lines is not None:
        if not isinstance(lines, list) or not lines:
            raise HTTPException(status_code=400, detail="An invoice needs at least one line")
        patch["lines"] = lines
        patch.update(_totals(lines))
    for field in ("consignee_name", "consignee_address", "notes", "status"):
        if field in data:
            patch[field] = str(data[field])[:300]
    patch["updated_at"] = datetime.now(timezone.utc).isoformat()
    patch["updated_by"] = current_user.get("name") or current_user.get("email")
    await db.shipment_invoices.update_one({"id": doc["id"]}, {"$set": patch})
    await _audit(current_user["id"], "update", "shipment_invoice", doc["id"],
                 {"total_usd": patch.get("total_usd", doc.get("total_usd"))})
    return {**doc, **patch}


@router.get("/shipments/{shipment_id}/invoice.pdf")
async def invoice_pdf(shipment_id: str, group: Optional[str] = None,
                      current_user: dict = Depends(require_admin)):
    """The saved invoice, exactly as edited, on paper."""
    import asyncio
    import io

    from starlette.responses import StreamingResponse

    doc = await db.shipment_invoices.find_one(
        {"shipment_id": shipment_id, "group": group or ""}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="No invoice built for this shipment yet")

    def esc(v):
        return str(v or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    rows = "".join(
        f"<tr><td class='n'>{i}</td><td>{esc(ln.get('description'))}</td>"
        f"<td class='c'>{esc(ln.get('hs_code')) or '—'}</td>"
        f"<td class='c'>{esc((ln.get('condition') or 'used').upper())}</td>"
        f"<td class='n'>{int(ln.get('qty') or 0)}</td>"
        f"<td class='n'>${float(ln.get('unit_value_usd') or 0):,.2f}</td>"
        f"<td class='n'>${float(ln.get('line_total_usd') or 0):,.2f}</td></tr>"
        for i, ln in enumerate(doc.get("lines") or [], 1)
    )
    consignee = ""
    if doc.get("consignee_name") or doc.get("consignee_address"):
        consignee = (f"<p><strong>Consignee:</strong> {esc(doc.get('consignee_name'))}"
                     f"{' — ' + esc(doc.get('consignee_address')) if doc.get('consignee_address') else ''}</p>")
    html = f"""<html><head><meta charset='utf-8'><style>
      @page {{ size: A4; margin: 14mm 12mm; }}
      body {{ font-family: 'Liberation Sans', Arial, sans-serif; font-size: 10pt; color: #111; }}
      h1 {{ font-size: 15pt; margin: 0 0 1mm; }}
      .meta {{ font-size: 8.5pt; color: #666; }}
      table {{ width: 100%; border-collapse: collapse; margin-top: 5mm; }}
      th {{ text-align: left; font-size: 8.5pt; text-transform: uppercase; letter-spacing: .4px;
            border-bottom: 1.2px solid #111; padding: 2mm 1.5mm; }}
      td {{ border-bottom: .4px solid #ddd; padding: 2mm 1.5mm; vertical-align: top; }}
      td.n, th.n {{ text-align: right; }} td.c, th.c {{ text-align: center; }}
      tfoot td {{ border-top: 1.2px solid #111; font-weight: bold; border-bottom: none; }}
      .note {{ margin-top: 8mm; font-size: 8.5pt; color: #444; }}
    </style></head><body>
      <h1>Commercial invoice {esc(doc.get('number'))}</h1>
      <div class='meta'>{esc(doc.get('shipment_name'))} · built {esc(str(doc.get('built_at'))[:10])}
        {('· updated ' + esc(str(doc.get('updated_at'))[:10])) if doc.get('updated_at') else ''}</div>
      {consignee}
      <table>
        <thead><tr>
          <th class='n' style='width:8mm'>#</th><th>Item</th>
          <th class='c' style='width:22mm'>HS</th><th class='c' style='width:18mm'>Condition</th>
          <th class='n' style='width:14mm'>Qty</th><th class='n' style='width:24mm'>Unit value</th>
          <th class='n' style='width:26mm'>Line total</th>
        </tr></thead>
        <tbody>{rows}</tbody>
        <tfoot><tr>
          <td colspan='4'>Total ({esc(doc.get('currency') or 'USD')})</td>
          <td class='n'>{doc.get('total_qty') or 0}</td><td></td>
          <td class='n'>${float(doc.get('total_usd') or 0):,.2f}</td>
        </tr></tfoot>
      </table>
      <p class='note'>Used household goods, valued at the lowest price recorded for each
        item in previous consignments. {esc(doc.get('notes') or '')}</p>
    </body></html>"""

    from weasyprint import HTML
    try:
        pdf = await asyncio.to_thread(lambda: HTML(string=html).write_pdf())
    except Exception as e:
        logger.error(f"Shipment invoice PDF failed: {e}")
        raise HTTPException(status_code=500, detail=f"PDF generation failed: {e}")
    return StreamingResponse(
        io.BytesIO(pdf), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{doc.get("number")}.pdf"'},
    )
