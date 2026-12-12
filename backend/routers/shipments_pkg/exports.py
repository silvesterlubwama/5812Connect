"""iter 444 — Manifest as a spreadsheet the clearing agent can work in.

GET /shipments/{id}/manifest.xlsx — the same lines as the printed manifest,
as real numbers in editable cells, with live SUM totals. `?photos=1` embeds
a thumbnail of each item so the person checking the container can match
item to line.
"""
from fastapi import APIRouter, Depends, HTTPException
from starlette.responses import StreamingResponse
from typing import Optional
from datetime import datetime, timezone
from io import BytesIO
import re

from deps import db, logger, require_admin
from ._common import (
    _sort_items_by_box,
    _loc_str,
    _resolve_group,
    _full_description,
    _vehicle_ids,
    _item_photo_url,
    _item_thumbnails,
)

router = APIRouter(prefix="/api", tags=["shipments"])

_COLS = [
    ("#", 5),
    ("Photo", 14),
    ("Item", 34),
    ("Description", 52),
    ("HS Code", 11),
    ("Condition", 11),
    ("Location", 22),
    ("Qty", 7),
    ("Unit kg", 9),
    ("Est. weight kg", 14),
    ("Unit USD", 10),
    ("Line value USD", 15),
    ("Engine / motor no.", 20),
    ("Chassis no.", 18),
    ("VIN", 20),
    ("PVoC", 7),
    ("Photo link", 30),
]


@router.get("/shipments/{shipment_id}/manifest.xlsx")
async def shipment_manifest_xlsx(
    shipment_id: str,
    group: Optional[str] = None,
    photos: int = 0,
    current_user: dict = Depends(require_admin),
):
    s = await db.shipments.find_one({"id": shipment_id}, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")
    items, group_meta = _resolve_group(s, group)
    packing_units = s.get("packing_units") or []
    items = _sort_items_by_box(items, packing_units)

    thumbs = await _item_thumbnails(items) if photos else {}

    try:
        import openpyxl
        from openpyxl.styles import Font, Alignment, PatternFill
        from openpyxl.utils import get_column_letter
        from openpyxl.drawing.image import Image as XlImage

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Manifest"

        heading = s.get("name", "")
        if group_meta:
            heading = f"{heading} — {group_meta.get('name', '')}"
        ws["A1"] = f"Container Manifest — {heading}"
        ws["A1"].font = Font(bold=True, size=14)
        ws["A2"] = (
            f"Shipment {s.get('id', '')} · Destination: {s.get('dest_country', '—')} · "
            f"Target ship: {s.get('target_ship_date', '—')} · "
            f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
        )
        if group_meta and (group_meta.get("consignee_name") or group_meta.get("consignee_address")):
            ws["A3"] = (
                "Consignee: "
                + (group_meta.get("consignee_name") or "")
                + (f" — {group_meta['consignee_address']}" if group_meta.get("consignee_address") else "")
            )

        header_row = 5
        head_fill = PatternFill("solid", fgColor="0F172A")
        for idx, (title, width) in enumerate(_COLS, 1):
            c = ws.cell(row=header_row, column=idx, value=title)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = head_fill
            c.alignment = Alignment(vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(idx)].width = width
        ws.freeze_panes = f"A{header_row + 1}"

        r = header_row
        for n, it in enumerate(items, 1):
            r += 1
            qty = int(it.get("qty_acquired") or 0)
            unit_kg = round(float(it.get("weight_kg") or 0), 3)
            unit_usd = round(float(it.get("value_usd") or 0), 2)
            vids = _vehicle_ids(it)
            photo_url = _item_photo_url(it)
            ws.cell(row=r, column=1, value=n)
            ws.cell(row=r, column=3, value=(it.get("name") or ""))
            ws.cell(row=r, column=4, value=_full_description(it)).alignment = Alignment(wrap_text=True, vertical="top")
            ws.cell(row=r, column=5, value=(it.get("hs_code") or ""))
            ws.cell(row=r, column=6, value=(it.get("condition") or "used"))
            ws.cell(row=r, column=7, value=_loc_str(it, packing_units))
            ws.cell(row=r, column=8, value=qty)
            ws.cell(row=r, column=9, value=unit_kg).number_format = "0.00"
            wt = ws.cell(row=r, column=10, value=f"=H{r}*I{r}")
            wt.number_format = "0.00"
            ws.cell(row=r, column=11, value=unit_usd).number_format = "#,##0.00"
            val = ws.cell(row=r, column=12, value=f"=H{r}*K{r}")
            val.number_format = "#,##0.00"
            ws.cell(row=r, column=13, value=vids.get("engine_number", ""))
            ws.cell(row=r, column=14, value=vids.get("chassis_number", ""))
            ws.cell(row=r, column=15, value=vids.get("vin", ""))
            ws.cell(row=r, column=16, value="YES" if it.get("requires_pvoc") else "")
            if photo_url:
                link = ws.cell(row=r, column=17, value=photo_url)
                if photo_url.startswith("http"):
                    link.hyperlink = photo_url
                    link.font = Font(color="0563C1", underline="single")
            thumb = thumbs.get(it.get("id"))
            if thumb:
                try:
                    img = XlImage(BytesIO(thumb))
                    scale = min(1.0, 86 / max(img.width, img.height))
                    img.width = int(img.width * scale)
                    img.height = int(img.height * scale)
                    ws.add_image(img, f"B{r}")
                    ws.row_dimensions[r].height = max(img.height * 0.78, 20)
                except Exception as e:  # noqa: BLE001
                    logger.info(f"manifest.xlsx image skipped: {e}")

        total_row = r + 1
        ws.cell(row=total_row, column=3, value=f"TOTALS — {len(items)} line items").font = Font(bold=True)
        if items:
            first = header_row + 1
            for col, fmt in ((8, "0"), (10, "0.00"), (12, "#,##0.00")):
                letter = get_column_letter(col)
                c = ws.cell(row=total_row, column=col, value=f"=SUM({letter}{first}:{letter}{r})")
                c.font = Font(bold=True)
                c.number_format = fmt

        note_row = total_row + 2
        ws.cell(
            row=note_row,
            column=1,
            value=(
                "Weights are estimates (unit weight × quantity) and values are declared in US dollars. "
                "Quantity, unit weight and unit value are editable — the weight, value and totals columns "
                "recalculate. HS codes are 6-digit WCO classifications; country-specific 8/10-digit "
                "suffixes must be applied at destination customs."
            ),
        )

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Manifest XLSX failed: {e}")
        raise HTTPException(status_code=500, detail=f"Spreadsheet generation failed: {e}")

    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", (heading or "manifest"))[:60]
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="manifest_{safe}_{shipment_id[:8]}.xlsx"'},
    )
