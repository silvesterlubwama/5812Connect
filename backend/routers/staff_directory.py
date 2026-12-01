"""A printable staff list — names, job titles and what each person is responsible for.

Managers print it for the noticeboard, an audit visit, or a handover.
"""
import asyncio
import io
import re
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from starlette.responses import StreamingResponse

from deps import db, get_campus_filter, logger, require_manager

router = APIRouter(prefix="/api", tags=["staff"])

NON_STAFF_ROLES = {"member", "guest", "parent", "customer", "donor", "resident", "student"}


async def _staff_rows(current_user: dict, location_id: Optional[str], include_inactive: bool) -> list:
    campus = await get_campus_filter(current_user)
    query: dict = {}
    if location_id:
        query["location_id"] = location_id
    elif campus.get("location_id"):
        query["location_id"] = campus["location_id"]
    if not include_inactive:
        query["status"] = {"$ne": "inactive"}
    rows = await db.users.find(query, {
        "_id": 0, "id": 1, "name": 1, "title": 1, "role": 1, "department": 1,
        "responsibilities": 1, "phone": 1, "email": 1, "status": 1, "location_id": 1,
    }).sort("name", 1).to_list(1000)
    staff = [r for r in rows if (r.get("role") or "").lower() not in NON_STAFF_ROLES]
    return staff


@router.get("/staff/directory")
async def staff_directory(location_id: Optional[str] = None, include_inactive: bool = False,
                          current_user: dict = Depends(require_manager)):
    """The same list the PDF prints, for the screen."""
    return {"staff": await _staff_rows(current_user, location_id, include_inactive)}


@router.get("/staff/directory.pdf")
async def staff_directory_pdf(location_id: Optional[str] = None, include_inactive: bool = False,
                              current_user: dict = Depends(require_manager)):
    staff = await _staff_rows(current_user, location_id, include_inactive)
    if not staff:
        raise HTTPException(status_code=404, detail="No staff to print for that campus")

    heading = "Staff list"
    loc_id = location_id or (await get_campus_filter(current_user)).get("location_id")
    if loc_id:
        loc = await db.locations.find_one({"id": loc_id}, {"_id": 0, "name": 1})
        if loc and loc.get("name"):
            heading = f"Staff list — {loc['name']}"

    def esc(v) -> str:
        return (str(v or "")
                .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    parts = []
    for i, st in enumerate(staff):
        phone = f"<div class='meta'>{esc(st.get('phone'))}</div>" if st.get("phone") else ""
        dept = f"<div class='meta'>{esc(st.get('department'))}</div>" if st.get("department") else ""
        duties = esc(st.get("responsibilities")) or "<span class='meta'>&mdash;</span>"
        parts.append(
            f"<tr><td class='n'>{i + 1}</td>"
            f"<td><strong>{esc(st.get('name'))}</strong>{phone}</td>"
            f"<td>{esc(st.get('title') or st.get('role'))}{dept}</td>"
            f"<td>{duties}</td>"
            f"<td class='c'>{esc((st.get('status') or 'active').title())}</td></tr>"
        )
    rows_html = "".join(parts)
    printed = datetime.now(timezone.utc).strftime("%d %b %Y")
    html = f"""<html><head><meta charset='utf-8'><style>
      @page {{ size: A4; margin: 14mm 12mm; }}
      body {{ font-family: 'Liberation Sans', Arial, sans-serif; font-size: 10pt; color: #111; }}
      h1 {{ font-size: 15pt; margin: 0 0 1mm; }}
      .meta {{ font-size: 8pt; color: #666; }}
      table {{ width: 100%; border-collapse: collapse; margin-top: 5mm; }}
      th {{ text-align: left; font-size: 8.5pt; text-transform: uppercase; letter-spacing: .4px;
            border-bottom: 1.2px solid #111; padding: 2mm 1.5mm; }}
      td {{ border-bottom: .4px solid #ddd; padding: 2mm 1.5mm; vertical-align: top; }}
      td.n, td.c, th.n, th.c {{ text-align: center; }}
      tr {{ page-break-inside: avoid; }}
    </style></head><body>
      <h1>{esc(heading)}</h1>
      <div class='meta'>{len(staff)} people · printed {printed} by {esc(current_user.get('name') or current_user.get('email'))}</div>
      <table>
        <thead><tr>
          <th class='n' style='width:8mm'>#</th>
          <th style='width:45mm'>Name</th>
          <th style='width:42mm'>Title</th>
          <th>Responsibilities</th>
          <th class='c' style='width:18mm'>Status</th>
        </tr></thead>
        <tbody>{rows_html}</tbody>
      </table>
    </body></html>"""

    from weasyprint import HTML
    try:
        pdf = await asyncio.to_thread(lambda: HTML(string=html).write_pdf())
    except Exception as e:
        logger.error(f"Staff list PDF failed: {e}")
        raise HTTPException(status_code=500, detail=f"Could not build the staff list PDF: {e}")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", heading)[:50]
    return StreamingResponse(
        io.BytesIO(pdf),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"'},
    )
