"""HR Module: contracts, salaries, payslips, document requests, per-campus settings"""
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from deps import db, get_current_user, require_staff, require_manager, require_director, require_admin, _audit, logger, get_campus_filter, get_role_level, require_hr_view, can_view_pay, require_pay_view
from datetime import datetime, timezone, date as dt_date, timedelta as td
from typing import Optional, List, Tuple
import asyncio
import calendar
import io
import re
import uuid

from routers.stock_lifecycle import (
    pending_loss_lines, mark_loss_deductions, unmark_loss_deductions,
)
from routers.payroll_engine import (
    apply_statutory_lines, compliance_lines_for, employer_totals,
    DEFAULT_LIABILITY_CODE, EMPLOYER_TYPE,
)

router = APIRouter(prefix="/api/hr", tags=["hr"])


# ─── PAY PERIOD HELPERS (bi-weekly / weekly / monthly) ───────────────────────
# A pay period is one of:
#   monthly    → 'YYYY-MM'                        (e.g. '2026-02')
#   bi-weekly  → 'YYYY-MM-DD_YYYY-MM-DD (Www)'    (e.g. '2026-02-09_2026-02-22 (W07)')
#   weekly     → same format, 7-day window
# The date-range prefix lets us sort by ISO date and stay unique across the
# 2- or 3-payday months. The ISO week suffix (Www) keeps the label short in
# the UI when we need it.

def _iso(d: dt_date) -> str:
    return d.strftime("%Y-%m-%d")


def _biweekly_period(start: dt_date, days: int = 14) -> str:
    """Format a bi-weekly/weekly period label from its start date.

    Iter 334 fix: for a 14-day biweekly window, show BOTH ISO weeks in the
    label (e.g. `2026-09-16_2026-09-29 (W38-W39)`) so staff don't
    misread the amount as one week's pay. Weekly windows stay as a single
    `(Www)` label.
    """
    end = start + td(days=days - 1)
    iso_year_s, iso_week_s, _ = start.isocalendar()
    iso_year_e, iso_week_e, _ = end.isocalendar()
    if iso_week_s == iso_week_e:
        return f"{_iso(start)}_{_iso(end)} (W{iso_week_s:02d})"
    return f"{_iso(start)}_{_iso(end)} (W{iso_week_s:02d}-W{iso_week_e:02d})"


def _snap_to_weekday(d: dt_date, weekday: int) -> dt_date:
    """Shift `d` forward to the next occurrence of `weekday` (0=Mon...6=Sun).
    Returns `d` unchanged if it already lands on that weekday. iter309."""
    if weekday is None or weekday == "":
        return d
    try:
        wd = int(weekday)
    except (TypeError, ValueError):
        return d
    if wd < 0 or wd > 6:
        return d
    delta = (wd - d.weekday()) % 7
    return d + td(days=delta)


def _paydays_for_frequency(pay_frequency: str, anchor_iso: str, month: dt_date, payday_weekday=None) -> List[dt_date]:
    """List every payday in the calendar month `month` for the given frequency.
    - monthly:  1 date (day-of-month clamp to month end).
    - bi-weekly: every 14 days from anchor; typically 2, sometimes 3 in a month.
    - weekly:  every 7 days from anchor; 4 or 5 per month.
    `anchor_iso` should be the reference payday stored in hr_settings
    (`next_pay_date` when available, else `pay_day` day-of-month).
    `payday_weekday` (0=Mon...6=Sun) snaps every computed payday to the next
    occurrence of that weekday. Used for weekly/bi-weekly cadences where the
    admin wants the actual pay run to always land on the same day of the week
    (e.g. "pay for the last two Mon-Sun weeks always runs on Wednesday").
    """
    freq = (pay_frequency or "monthly").lower().replace(" ", "").replace("_", "-")
    month_start = month.replace(day=1)
    # first day of next month
    if month.month == 12:
        next_month_start = month_start.replace(year=month.year + 1, month=1)
    else:
        next_month_start = month_start.replace(month=month.month + 1)

    if freq == "monthly":
        try:
            anchor = dt_date.fromisoformat(anchor_iso) if anchor_iso else month_start.replace(day=28)
        except Exception:
            anchor = month_start.replace(day=28)
        day = min(anchor.day, (next_month_start - td(days=1)).day)
        return [month_start.replace(day=day)]

    step = 14 if freq in {"bi-weekly", "biweekly", "fortnightly"} else 7
    try:
        anchor = dt_date.fromisoformat(anchor_iso) if anchor_iso else month_start
    except Exception:
        anchor = month_start
    # walk backwards to first payday <= month_start
    d = anchor
    while d > month_start:
        d = d - td(days=step)
    while d < month_start:
        d = d + td(days=step)
    out: List[dt_date] = []
    while d < next_month_start:
        # iter309 — snap to configured weekday before recording.
        snapped = _snap_to_weekday(d, payday_weekday) if payday_weekday is not None else d
        if snapped < next_month_start:
            out.append(snapped)
        d = d + td(days=step)
    return out


# ─── iter350 — admin-configured pay cycle + period anchor ────────────────────
# A campus's pay periods are fully derived from two hr_settings fields:
#   pay_frequency      weekly | biweekly (fortnightly) | monthly
#   period_anchor_date the FIRST DAY of any one pay period (falls back to
#                      next_pay_date for campuses configured before iter350)
# Every timesheet, payslip and payroll surface derives its window from these,
# so the kiosk, the XLSX sheet and payroll can never disagree again.

def _normalize_freq(pay_frequency: str) -> str:
    freq = (pay_frequency or "monthly").lower().replace(" ", "").replace("_", "-")
    if freq in {"bi-weekly", "biweekly", "fortnightly"}:
        return "biweekly"
    if freq == "weekly":
        return "weekly"
    return "monthly"


def _cycle_step_days(pay_frequency: str) -> Optional[int]:
    """Calendar days per period — None for monthly (variable length)."""
    freq = _normalize_freq(pay_frequency)
    return 7 if freq == "weekly" else (14 if freq == "biweekly" else None)


def _cycle_anchor_iso(settings: dict) -> str:
    s = settings or {}
    return (s.get("period_anchor_date") or s.get("next_pay_date") or "").strip()


def _period_containing(pay_frequency: str, anchor_iso: str, d: dt_date) -> str:
    """Canonical period label for the window that contains date `d`."""
    step = _cycle_step_days(pay_frequency)
    if step is None:
        return d.strftime("%Y-%m")
    try:
        anchor = dt_date.fromisoformat((anchor_iso or "")[:10])
    except Exception:
        anchor = d - td(days=d.weekday())  # Monday of d's week
    # Floor division works for dates before the anchor too.
    start = anchor + td(days=((d - anchor).days // step) * step)
    return _biweekly_period(start, step)


def _payroll_month_in_hand(d: dt_date) -> str:
    """Which month payroll is working on today — monthly cycles only.

    A month's pay is run at its end and finished off in the first days of the
    next one, so on the 2nd of November the payslips being made are October's,
    not November's. From five days before month end onwards the month in hand is
    the current one.
    """
    last_day = calendar.monthrange(d.year, d.month)[1]
    if d.day >= last_day - 4:
        return d.strftime("%Y-%m")
    return (d.replace(day=1) - td(days=1)).strftime("%Y-%m")


def _period_in_hand(pay_frequency: str, anchor_iso: str, d: dt_date) -> str:
    """The period payroll is working on — what every generator defaults to."""
    if _cycle_step_days(pay_frequency) is None:
        return _payroll_month_in_hand(d)
    return _period_containing(pay_frequency, anchor_iso, d)


def _period_for_payday(pay_frequency: str, anchor_iso: str, payday: dt_date) -> str:
    """The period whose work a given payday settles.

    Monthly → a payday in the first half of a month is settling the month just
    gone (paid on the 2nd, you are being paid for last month); from mid-month
    onwards it settles the month it falls in. Weekly/biweekly → the window that
    CLOSED on or before the payday (you are paid after working, so the payday
    itself belongs to the next window).
    """
    if _cycle_step_days(pay_frequency) is None:
        if payday.day <= 15:
            return (payday.replace(day=1) - td(days=1)).strftime("%Y-%m")
        return payday.strftime("%Y-%m")
    return _period_containing(pay_frequency, anchor_iso, payday - td(days=1))


def _period_label(pay_frequency: str, payday: dt_date, anchor_iso: str = "") -> str:
    """Convert a payday into the canonical period identifier."""
    return _period_for_payday(pay_frequency, anchor_iso, payday)


def _period_span_days(period: str) -> int:
    """Return the calendar-day length of a period string.
    - Biweekly/weekly windows (`YYYY-MM-DD_YYYY-MM-DD ...`) → parsed span.
    - Monthly (`YYYY-MM`) → days in the month.
    - Fallback → 30.
    """
    import re as _re
    m = _re.match(r"^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})", period or "")
    if m:
        try:
            s = dt_date.fromisoformat(m.group(1))
            e = dt_date.fromisoformat(m.group(2))
            return max(1, (e - s).days + 1)
        except Exception:
            return 14
    if _re.match(r"^\d{4}-\d{2}$", period or ""):
        try:
            y, mo = period.split("-")
            first = dt_date(int(y), int(mo), 1)
            nxt = dt_date(int(y) + (1 if int(mo) == 12 else 0),
                          1 if int(mo) == 12 else int(mo) + 1, 1)
            return (nxt - first).days
        except Exception:
            return 30
    return 30


def _period_bounds(period: str) -> tuple:
    """(start_date, end_date) for a period string. Handles both
    `YYYY-MM` and multi-pay windows like `YYYY-MM-DD_YYYY-MM-DD (W07)`."""
    import re as _re
    m = _re.match(r"^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})", period or "")
    if m:
        try:
            return dt_date.fromisoformat(m.group(1)), dt_date.fromisoformat(m.group(2))
        except Exception:
            pass
    if _re.match(r"^\d{4}-\d{2}$", period or ""):
        y, mo = map(int, period.split("-"))
        first = dt_date(y, mo, 1)
        nxt = dt_date(y + (1 if mo == 12 else 0), 1 if mo == 12 else mo + 1, 1)
        return first, nxt - td(days=1)
    # A bare date — HR is allowed to type "any date inside the period" on a
    # manual payslip. Without this it fell through to today, so a payslip for
    # July was filed into the CURRENT pay period.
    if _re.match(r"^\d{4}-\d{2}-\d{2}$", (period or "")[:10]):
        try:
            d = dt_date.fromisoformat(period[:10])
            return d, d
        except Exception:
            pass
    today = dt_date.today()
    return today.replace(day=1), today


def _worked_dates(timesheet: dict) -> set:
    """Dates the staffer actually worked, from a timesheet's daily breakdown."""
    out = set()
    for e in ((timesheet or {}).get("entries") or []):
        d = (e.get("date") or "")[:10]
        if not d:
            continue
        if float(e.get("hours") or 0) > 0 or e.get("day_worked"):
            out.add(d)
    return out


DEFAULT_HOLIDAY_HOURS = 8.0


async def _holiday_credit(sal: dict, period: str, timesheet: dict) -> dict:
    """Auto pay credit for public holidays inside `period` (iter 316).

    Admin marks each holiday `paid` or `optional_paid` on the Calendar
    (see routers/holidays.py). Rules:
      • hourly → credited `holiday_hours` (default 8, per-staff override)
        for a PAID holiday even when they also work it, so worked hours
        stack on top. Optional-paid credits only when they don't work.
      • daily  → credited a full day. A paid holiday they DO work becomes
        double pay (the worked day + the holiday day).
      • salaried/weekly/biweekly/monthly → already covered by base pay.
    """
    wage_type = (sal.get("wage_type") or "salary").lower()
    empty = {"hours": 0.0, "days": 0.0, "dates": [], "note": ""}
    if wage_type not in {"hourly", "daily"}:
        return empty
    from routers.holidays import observed_holidays
    start, end = _period_bounds(period)
    holidays = await observed_holidays(start, end)
    if not holidays:
        return empty
    worked = _worked_dates(timesheet)
    per_day_hours = float(sal.get("holiday_hours") or DEFAULT_HOLIDAY_HOURS)
    hours = 0.0
    days = 0.0
    detail = []
    for h in holidays:
        was_worked = h["date"] in worked
        if h["policy"] == "optional_paid" and was_worked:
            continue  # chose to work an optional day off → normal pay only
        if wage_type == "hourly":
            hours += per_day_hours
        else:
            days += 1.0
        detail.append({"date": h["date"], "name": h["name"], "policy": h["policy"], "worked": was_worked})
    if not detail:
        return empty
    unit = f"{hours:g}h" if wage_type == "hourly" else f"{days:g} day(s)"
    return {"hours": round(hours, 2), "days": days, "dates": detail,
            "note": f"holiday credit {unit} ({len(detail)} holiday(s))"}


def _compute_base_gross(sal: dict, period: str, working_days: Optional[int], days_worked: Optional[float], hours_worked: Optional[float]) -> tuple[float, str]:
    """Iter 336 — compute a payslip's BASE gross based on the salary's
    `wage_type`. Returns (gross, details_string) where details is a human
    breakdown like "60,000 × 10 days".

    Iter 337 — hourly wage_type now honours an optional overtime tier:
    ``ot_threshold_hours`` (per WEEK; default 40) and ``ot_multiplier``
    (default 1.5). Hours above the threshold are paid at
    ``rate × multiplier``. Weekly threshold is scaled by the period's
    week-count so a biweekly period allows 2× threshold before OT kicks in.

    Wage types
    ----------
    - salary / monthly → monthly_base × pay_frequency_proration (existing)
    - daily            → daily_rate × days_worked (falls back to working_days)
    - hourly           → hourly_rate × hours_worked (falls back to
                         days_worked×8h then working_days×8h); OT applied.
    - weekly           → weekly_rate × (period_span_days / 7)
    - biweekly         → biweekly_rate × (period_span_days / 14)
    """
    wage_type = (sal.get("wage_type") or "salary").lower()
    monthly_base = float(sal.get("base_salary", 0) or 0)
    period_days = _period_span_days(period)
    weeks_in_period = period_days / 7.0

    if wage_type == "daily":
        rate = float(sal.get("daily_rate") or 0) or monthly_base
        days = days_worked if days_worked is not None else (working_days or round(period_days * 5 / 7))
        gross = round(rate * float(days), 2)
        return gross, f"{rate:,.0f} × {float(days):g} days"

    if wage_type == "hourly":
        rate = float(sal.get("hourly_rate") or 0) or monthly_base
        if hours_worked is not None:
            hrs = float(hours_worked)
            src = "hours worked"
        elif days_worked is not None:
            hrs = float(days_worked) * 8.0
            src = f"{float(days_worked):g} days × 8h"
        else:
            hrs = float(working_days or round(period_days * 5 / 7)) * 8.0
            src = f"{working_days} days × 8h"

        # Iter 337 — overtime tier. Weekly threshold scales with the
        # period. Only applied when the salary explicitly enables OT
        # (ot_threshold_hours > 0). Multiplier defaults to 1.5×.
        ot_threshold_weekly = float(sal.get("ot_threshold_hours") or 0)
        ot_multiplier = float(sal.get("ot_multiplier") or 1.5)
        if ot_threshold_weekly > 0 and hrs > 0:
            period_threshold = ot_threshold_weekly * max(1.0, weeks_in_period)
            if hrs > period_threshold:
                reg_hrs = period_threshold
                ot_hrs = hrs - period_threshold
                gross = round(rate * reg_hrs + rate * ot_multiplier * ot_hrs, 2)
                return gross, (
                    f"{rate:,.0f} × {reg_hrs:g}h reg + "
                    f"{rate:,.0f} × {ot_multiplier:g}× × {ot_hrs:g}h OT"
                )
        gross = round(rate * hrs, 2)
        return gross, f"{rate:,.0f} × {hrs:g}h ({src})"

    if wage_type == "weekly":
        rate = float(sal.get("weekly_rate") or 0) or monthly_base
        gross = round(rate * weeks_in_period, 2)
        return gross, f"{rate:,.0f} × {weeks_in_period:g} wk"

    if wage_type == "biweekly":
        rate = float(sal.get("biweekly_rate") or 0) or monthly_base
        gross = round(rate * (weeks_in_period / 2.0), 2)
        return gross, f"{rate:,.0f} × {weeks_in_period / 2:g} bi-wk"

    is_multi_pay = _period_is_multi_pay(period)
    factor = _proration_factor(sal.get("pay_frequency") or "monthly") if is_multi_pay else 1.0
    gross = round(monthly_base * factor, 2)
    return gross, f"{monthly_base:,.0f} × {factor:.4f}"


def _proration_factor(pay_frequency: str) -> float:
    """Multiplier to convert a monthly base_salary into one payslip's gross.

    Monthly is 1.0. Bi-weekly uses the standard 12/26 (~0.4615) to keep annual
    take-home identical across a 12-month year. Weekly uses 12/52. Daily is
    treated as 1/22 of a month (avg working days).

    NOTE: for `wage_type=daily` we don't scale base_salary — the payslip's gross
    is computed as `daily_rate * days_worked` in `_generate_payslips_for`. This
    factor is only the fallback when no daily_rate is set."""
    freq = (pay_frequency or "monthly").lower().replace(" ", "").replace("_", "-")
    if freq in {"bi-weekly", "biweekly", "fortnightly"}:
        return 12.0 / 26.0
    if freq == "weekly":
        return 12.0 / 52.0
    if freq == "daily":
        return 1.0 / 22.0
    if freq == "hourly":
        return 1.0 / (22.0 * 8.0)  # 22 workdays * 8h — refined by hours_worked in generation
    return 1.0


def _period_is_multi_pay(period: str) -> bool:
    """True when period is a bi-weekly/weekly window rather than a plain YYYY-MM."""
    return "_" in period or "(W" in period


def _next_payday_after(pay_frequency: str, this_payday: dt_date, payday_weekday=None) -> dt_date:
    freq = (pay_frequency or "monthly").lower().replace(" ", "").replace("_", "-")
    if freq in {"bi-weekly", "biweekly", "fortnightly"}:
        base = this_payday + td(days=14)
        return _snap_to_weekday(base, payday_weekday) if payday_weekday is not None else base
    if freq == "weekly":
        base = this_payday + td(days=7)
        return _snap_to_weekday(base, payday_weekday) if payday_weekday is not None else base
    # monthly: same day next month (clamp to month end)
    y, m = this_payday.year, this_payday.month + 1
    if m > 12:
        y, m = y + 1, 1
    # last day of target month
    if m == 12:
        last = dt_date(y + 1, 1, 1) - td(days=1)
    else:
        last = dt_date(y, m + 1, 1) - td(days=1)
    return dt_date(y, m, min(this_payday.day, last.day))


# Legacy local helper kept as an alias to the centralised `has_module_access(user, 'hr')` —
# all HR endpoints now go through `require_hr` which delegates to the standard module guard.
def _require_hr_access(user: dict):
    from deps import has_module_access
    return has_module_access(user, "hr")


# `require_hr` is the dependency historically used by every endpoint in this file —
# it now simply re-exports the shared `require_hr_view` (Director+ implicit, HR role
# implicit, all others by explicit admin-granted TTL access).
require_hr = require_hr_view


# ============================================================
#  HR SCOPE HELPER (iter214)
#  Admin/system_admin: full access.
#  Director/HR/manager: filter by `location_id in current_user.location_ids`.
#  Regular staff: filter to own `staff_id` only.
#  Returns a Mongo query dict to be merged into base query.
# ============================================================
def _hr_scope(current_user: dict, user_field: str = "staff_id", loc_field: str = "location_id",
              pay_sensitive: bool = False) -> dict:
    role = (current_user.get("role") or "").lower()
    if role in {"admin", "system_admin"}:
        return {}
    # Pay figures are campus-wide only for HR and finance (iter388). Everything
    # else — timesheets, leave — keeps the wider manager scope.
    campus_wide = (can_view_pay(current_user) if pay_sensitive
                   else role in {"hr", "director", "executive director", "regional director", "manager"})
    if campus_wide:
        loc_ids = current_user.get("location_ids") or []
        if not loc_ids and current_user.get("active_campus_id"):
            loc_ids = [current_user["active_campus_id"]]
        if loc_ids:
            return {loc_field: {"$in": loc_ids}}
        return {loc_field: "__NO_LOCATION__"}
    return {user_field: current_user["id"]}


def _is_hr_or_above(current_user: dict) -> bool:
    return (current_user.get("role") or "").lower() in {
        "admin", "system_admin", "hr", "director", "executive director", "regional director", "manager"
    }


# ========== HR SETTINGS PER CAMPUS ==========

@router.get("/pending-count")
async def hr_pending_count(current_user: dict = Depends(get_current_user)):
    """Counts of HR items awaiting the caller's decision — powers the red
    pip on the HR sidebar nav. Restricted to manager+ / HR roles.
    Also counts items delegated to the caller while their original
    approver is out on approved leave."""
    role = (current_user.get("role") or "")
    if role not in {"admin", "system_admin", "Executive Director", "Adviser", "Director",
                    "Regional Director", "Manager", "Coordinator", "HR"}:
        return {"leave": 0, "reimbursements": 0, "total": 0, "delegated_from": []}
    # Scope pending items to the approver's location(s) — admins see all.
    location_scope = {}
    if role not in {"admin", "system_admin", "Executive Director", "Adviser"}:
        loc_ids = list(current_user.get("location_ids") or [])
        if current_user.get("active_campus_id"):
            loc_ids.append(current_user["active_campus_id"])
        loc_ids = list(dict.fromkeys(loc_ids))
        if loc_ids:
            location_scope = {"location_id": {"$in": loc_ids}}
    # Approvers should NOT count their own pending requests.
    self_exclude = {"staff_id": {"$ne": current_user["id"]}}
    leave = await db.hr_leave_requests.count_documents({
        "status": "pending", **self_exclude, **location_scope,
    })
    reimb = await db.hr_reimbursements.count_documents({
        "status": "pending", **{"staff_id": {"$ne": current_user["id"]}}, **location_scope,
    })
    # Delegation pass — anyone currently on approved leave who delegated to
    # this caller adds their pending items on top. Only counts while today
    # falls inside the delegate window (inclusive).
    today = datetime.now(timezone.utc).date().isoformat()
    delegators = await db.users.find(
        {"approval_delegate_to": current_user["id"]},
        {"_id": 0, "id": 1, "name": 1, "approval_delegate_from": 1, "approval_delegate_until": 1},
    ).to_list(50)
    delegated_from = []
    delegated_leave = 0
    delegated_reimb = 0
    for d in delegators:
        d_from = d.get("approval_delegate_from") or ""
        d_until = d.get("approval_delegate_until") or ""
        if d_from and today < d_from:
            continue
        if d_until and today > d_until:
            continue
        delegated_from.append({"id": d["id"], "name": d.get("name", "")})
        # Items originally waiting on this delegator at their location.
        d_locs = []
        u = await db.users.find_one({"id": d["id"]}, {"_id": 0, "location_id": 1, "location_ids": 1})
        if u:
            d_locs = list(u.get("location_ids") or [])
            if u.get("location_id"):
                d_locs.append(u["location_id"])
        d_scope = {"location_id": {"$in": list(dict.fromkeys(d_locs))}} if d_locs else {}
        delegated_leave += await db.hr_leave_requests.count_documents({
            "status": "pending", "staff_id": {"$nin": [current_user["id"], d["id"]]}, **d_scope,
        })
        delegated_reimb += await db.hr_reimbursements.count_documents({
            "status": "pending", "staff_id": {"$nin": [current_user["id"], d["id"]]}, **d_scope,
        })
    total = leave + reimb + delegated_leave + delegated_reimb
    return {
        "leave": leave + delegated_leave,
        "reimbursements": reimb + delegated_reimb,
        "total": total,
        "delegated_from": delegated_from,
    }


@router.get("/settings/{location_id}")
async def get_hr_settings(location_id: str, current_user: dict = Depends(require_hr)):
    doc = await db.hr_settings.find_one({"location_id": location_id}, {"_id": 0})
    return doc or {"location_id": location_id, "hr_enabled": False, "pay_frequency": "monthly", "currency": "UGX", "country": "", "tax_rules": []}


@router.put("/settings/{location_id}")
async def update_hr_settings(location_id: str, data: dict, current_user: dict = Depends(require_director)):
    allowed = {"hr_enabled", "pay_frequency", "currency", "country", "tax_rules", "benefits",
               "deduction_types", "pay_day", "payday_weekday", "next_pay_date",
               "period_anchor_date", "compliance_lines",
               "aggregated_payroll_expense", "payslip_message",
               # iter382 — payroll controls: second signature before payment,
               # and emailing the payslip PDF to staff on payday.
               "dual_approval", "email_payslips"}
    update = {k: v for k, v in data.items() if k in allowed}
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.hr_settings.update_one({"location_id": location_id}, {"$set": update}, upsert=True)
    return await db.hr_settings.find_one({"location_id": location_id}, {"_id": 0})


# ========== COMPLIANCE OPTIONS (per-country common deductions/additions) ==========

# Researched defaults per country. Admins pick from dropdown then can edit rates.
COMPLIANCE_OPTIONS = {
    "Uganda": [
        {"name": "PAYE (Pay-As-You-Earn)", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         # URA monthly resident bands — marginal, so each slice is taxed at its
         # own rate. Editable; a flat per-employee rate overrides them.
         "bands": [{"up_to": 235000, "rate": 0}, {"up_to": 335000, "rate": 10},
                   {"up_to": 410000, "rate": 20}, {"up_to": 10000000, "rate": 30},
                   {"up_to": None, "rate": 40}],
         "notes": "Progressive URA bands (monthly). Withheld from staff and remitted to URA."},
        {"name": "NSSF Employee", "type": "deduction", "is_percentage": True, "amount": 5,
         "liability_account_code": "2200",
         "notes": "5% employee contribution to National Social Security Fund."},
        {"name": "NSSF Employer", "type": "employer_contribution", "mode": "employer_cost",
         "is_percentage": True, "amount": 10,
         "account_code": "5002", "liability_account_code": "2200",
         "notes": "10% paid by the organisation on top of salary — employer cost, not deducted from staff."},
        {"name": "LST (Local Service Tax) — annual", "type": "deduction", "is_percentage": False, "amount": 0,
         "liability_account_code": "2200", "band_mode": "bracket_amount",
         "active_months": [7],
         # Local Governments (Amendment) (No. 2) Act 2008 schedule for persons in
         # gainful employment — a flat yearly figure per monthly-income bracket,
         # not a percentage and not progressive.
         "bands": [{"up_to": 100000, "amount": 0}, {"up_to": 200000, "amount": 5000},
                   {"up_to": 300000, "amount": 10000}, {"up_to": 400000, "amount": 20000},
                   {"up_to": 500000, "amount": 30000}, {"up_to": 600000, "amount": 40000},
                   {"up_to": 700000, "amount": 60000}, {"up_to": 800000, "amount": 70000},
                   {"up_to": 900000, "amount": 80000}, {"up_to": 1000000, "amount": 90000},
                   {"up_to": None, "amount": 100000}],
         "notes": "Full YEAR's LST taken in one go, in July only. Switch to the instalment version if you spread it."},
        {"name": "LST (Local Service Tax) — monthly instalment", "type": "deduction",
         "is_percentage": False, "amount": 0,
         "liability_account_code": "2200", "band_mode": "bracket_amount",
         "active_months": [7, 8, 9, 10],
         # Common practice is four equal instalments across Jul-Oct, so each
         # band is a quarter of the annual figure.
         "bands": [{"up_to": 100000, "amount": 0}, {"up_to": 200000, "amount": 1250},
                   {"up_to": 300000, "amount": 2500}, {"up_to": 400000, "amount": 5000},
                   {"up_to": 500000, "amount": 7500}, {"up_to": 600000, "amount": 10000},
                   {"up_to": 700000, "amount": 15000}, {"up_to": 800000, "amount": 17500},
                   {"up_to": 900000, "amount": 20000}, {"up_to": 1000000, "amount": 22500},
                   {"up_to": None, "amount": 25000}],
         "notes": "A quarter of the annual LST, for the four instalments due Jul-Oct. Remit to the local government by 31 Oct."},
        {"name": "Medical / health cover (employer)", "type": "employer_contribution",
         "mode": "employer_cost", "is_percentage": False, "amount": 0,
         "account_code": "5003", "liability_account_code": "2200",
         "notes": "Employer-paid health cover — booked to Health Insurance, shown as employer cost."},
    ],
    "Kenya": [
        {"name": "PAYE", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         "bands": [{"up_to": 24000, "rate": 10}, {"up_to": 32333, "rate": 25},
                   {"up_to": 500000, "rate": 30}, {"up_to": 800000, "rate": 32.5},
                   {"up_to": None, "rate": 35}],
         "notes": "Graduated KRA bands (monthly)."},
        {"name": "NHIF", "type": "deduction", "is_percentage": False, "amount": 1700,
         "liability_account_code": "2200",
         "notes": "Graduated; ~KES 1,700 for KES 100k earner."},
        {"name": "NSSF Employee", "type": "deduction", "is_percentage": True, "amount": 6,
         "liability_account_code": "2200",
         "notes": "6% of pensionable pay (capped)."},
        {"name": "NSSF Employer", "type": "employer_contribution", "mode": "employer_cost",
         "is_percentage": True, "amount": 6, "account_code": "5002", "liability_account_code": "2200",
         "notes": "Matching 6% employer contribution."},
        {"name": "Affordable Housing Levy", "type": "deduction", "is_percentage": True, "amount": 1.5,
         "liability_account_code": "2200",
         "notes": "1.5% of gross pay (since 2024)."},
    ],
    "USA": [
        {"name": "Federal Income Tax Withholding", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         "notes": "Per W-4 + tax tables. Set per employee."},
        {"name": "Social Security (FICA) — employee", "type": "deduction", "is_percentage": True, "amount": 6.2,
         "liability_account_code": "2200",
         "notes": "6.2% up to wage base limit."},
        {"name": "Social Security (FICA) — employer", "type": "employer_contribution",
         "mode": "employer_cost", "is_percentage": True, "amount": 6.2,
         "account_code": "5002", "liability_account_code": "2200",
         "notes": "Matching employer 6.2%."},
        {"name": "Medicare (FICA) — employee", "type": "deduction", "is_percentage": True, "amount": 1.45,
         "liability_account_code": "2200",
         "notes": "1.45% with no cap; +0.9% over $200k."},
        {"name": "Medicare (FICA) — employer", "type": "employer_contribution",
         "mode": "employer_cost", "is_percentage": True, "amount": 1.45,
         "account_code": "5002", "liability_account_code": "2200",
         "notes": "Matching employer 1.45%."},
        {"name": "Health insurance (employer share)", "type": "employer_contribution",
         "mode": "employer_cost", "is_percentage": False, "amount": 0,
         "account_code": "5003", "liability_account_code": "2200",
         "notes": "Employer-paid premium — employer cost, booked to Health Insurance."},
        {"name": "State Income Tax", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         "notes": "Varies by state (0% in TX, FL, etc.)."},
    ],
    "Haiti": [
        {"name": "Income Tax (Impot sur le Revenu)", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         "notes": "Progressive bands."},
        {"name": "ONA (Office National d'Assurance Vieillesse) — employee", "type": "deduction",
         "is_percentage": True, "amount": 3, "liability_account_code": "2200",
         "notes": "3% employee contribution to pension."},
        {"name": "ONA — employer", "type": "employer_contribution", "mode": "employer_cost",
         "is_percentage": True, "amount": 3, "account_code": "5002", "liability_account_code": "2200",
         "notes": "Matching 3% employer pension contribution."},
        {"name": "OFATMA (Health insurance)", "type": "deduction", "is_percentage": True, "amount": 1,
         "liability_account_code": "2200",
         "notes": "1% workers' health & maternity insurance."},
    ],
    "Thailand": [
        {"name": "Personal Income Tax (PIT)", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         "notes": "Progressive 0-35%."},
        {"name": "Social Security Fund — employee", "type": "deduction", "is_percentage": True, "amount": 5,
         "liability_account_code": "2200",
         "notes": "5% of wage, capped at THB 750/month."},
        {"name": "Social Security Fund — employer", "type": "employer_contribution",
         "mode": "employer_cost", "is_percentage": True, "amount": 5,
         "account_code": "5002", "liability_account_code": "2200",
         "notes": "Matching 5% employer contribution."},
        {"name": "Provident Fund", "type": "deduction", "is_percentage": True, "amount": 0,
         "liability_account_code": "2200",
         "notes": "Optional 2-15% employee contribution."},
    ],
}


@router.get("/compliance-options/{country}")
async def get_compliance_options(country: str, current_user: dict = Depends(require_hr)):
    """Return common compliance deductions / additions for a given country.
    Admins can pick from this list when configuring a campus's payroll compliance lines."""
    options = COMPLIANCE_OPTIONS.get(country, [])
    return {"country": country, "options": options}


@router.get("/compliance-options")
async def list_compliance_country_options(current_user: dict = Depends(require_hr)):
    """List all countries that have seeded compliance options."""
    return {"countries": list(COMPLIANCE_OPTIONS.keys())}


# ========== SALARY MANAGEMENT ==========

@router.get("/salaries")
async def list_salaries(location_id: Optional[str] = None, current_user: dict = Depends(require_pay_view)):
    query = {}
    if location_id:
        query["location_id"] = location_id
    else:
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    return await db.hr_salaries.find(query, {"_id": 0}).sort("staff_name", 1).to_list(500)


@router.post("/salaries")
async def create_salary(data: dict, current_user: dict = Depends(require_director)):
    staff_id = data.get("staff_id", "")
    if not staff_id:
        raise HTTPException(status_code=400, detail="staff_id required")
    staff = await db.users.find_one({"id": staff_id}, {"_id": 0, "name": 1, "role": 1, "location_id": 1, "department": 1})
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
    # iter298 — wage_type + rate fields. `pay_frequency` is the payslip cadence
    # (monthly/biweekly/weekly), independent from `wage_type` which is how the
    # base amount is expressed (salary/hourly/daily/weekly/biweekly/monthly).
    wage_type = (data.get("wage_type") or "salary").lower()
    if wage_type not in {"salary", "hourly", "daily", "weekly", "biweekly", "monthly"}:
        raise HTTPException(status_code=400, detail="wage_type must be one of: salary, hourly, daily, weekly, biweekly, monthly")
    doc = {
        "id": f"sal_{uuid.uuid4().hex[:8]}",
        "staff_id": staff_id,
        "staff_name": staff.get("name", ""),
        "staff_role": staff.get("role", ""),
        "department": staff.get("department", ""),
        # iter-departments: cost-centre dimension. `department_ids` is the
        # multi-department tag (e.g., HR + Social Work). `department_splits`
        # is the funding split — [{department_id, pct}] summing to 100 —
        # honoured by payroll expense poster and department P&L reports.
        "department_ids": data.get("department_ids") or [],
        "department_splits": data.get("department_splits") or [],
        "location_id": data.get("location_id") or staff.get("location_id") or current_user.get("active_campus_id", ""),
        "base_salary": float(data.get("base_salary", 0)),
        "wage_type": wage_type,
        "hourly_rate": float(data.get("hourly_rate") or 0),
        "daily_rate": float(data.get("daily_rate") or 0),
        "weekly_rate": float(data.get("weekly_rate") or 0),
        "biweekly_rate": float(data.get("biweekly_rate") or 0),
        # iter 337 — optional overtime tier for hourly staff. Threshold is
        # per-week (40h is US default; can be overridden per campus policy).
        "ot_threshold_hours": float(data.get("ot_threshold_hours") or 0),
        "ot_multiplier": float(data.get("ot_multiplier") or 1.5),
        # iter 316 — hours credited for a paid public holiday (hourly staff).
        "holiday_hours": float(data.get("holiday_hours") or 0) or DEFAULT_HOLIDAY_HOURS,
        "currency": data.get("currency", "UGX"),
        "pay_frequency": data.get("pay_frequency", "monthly"),
        "effective_date": data.get("effective_date", datetime.now(timezone.utc).isoformat()[:10]),
        "line_items": data.get("line_items", []),  # [{name, type (allowance/deduction), amount, is_percentage}]
        # iter381 — {line_key: {enabled, amount, is_percentage}} overrides for
        # the campus statutory lines (PAYE rate per person, NSSF opt-out, …).
        "statutory_overrides": data.get("statutory_overrides") or {},
        "status": "active",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
    }
    # Validate splits sum to 100 (allow empty/none)
    splits = doc.get("department_splits") or []
    if splits:
        total_pct = sum(float(s.get("pct") or 0) for s in splits)
        if abs(total_pct - 100.0) > 0.01:
            raise HTTPException(status_code=400, detail=f"department_splits must sum to 100 (got {total_pct:g})")
    await db.hr_salaries.insert_one(doc)
    doc.pop("_id", None)
    await _audit(current_user["id"], "create", "salary", doc["id"], {"staff": staff.get("name")})
    return doc


@router.put("/salaries/{salary_id}")
async def update_salary(salary_id: str, data: dict, current_user: dict = Depends(require_director)):
    existing = await db.hr_salaries.find_one({"id": salary_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Salary not found")
    allowed = {"base_salary", "currency", "pay_frequency", "effective_date", "line_items", "status",
               # iter381: per-employee statutory overrides (rate change / opt-out).
               "statutory_overrides",
               # iter-departments: allow retagging & re-splitting on edit.
               "department_ids", "department_splits",
               # iter 336: allow wage_type + type-specific rate edits.
               "wage_type", "hourly_rate", "daily_rate", "weekly_rate", "biweekly_rate",
               # iter 337: overtime tier.
               "ot_threshold_hours", "ot_multiplier",
               # iter 316: per-staff paid-holiday hours.
               "holiday_hours"}
    update = {k: v for k, v in data.items() if k in allowed}
    if "department_splits" in update and update["department_splits"]:
        total_pct = sum(float(s.get("pct") or 0) for s in update["department_splits"])
        if abs(total_pct - 100.0) > 0.01:
            raise HTTPException(status_code=400, detail=f"department_splits must sum to 100 (got {total_pct:g})")
    if "base_salary" in update:
        update["base_salary"] = float(update["base_salary"])
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    # Capture change diff for the audit timeline
    changes = {}
    for k, v in update.items():
        if k in {"updated_at"}:
            continue
        if k == "statutory_overrides":
            # Diff line by line so the timeline reads "NSSF Employer: off → on"
            # rather than one opaque blob of JSON.
            changes.update(_diff_statutory_overrides(existing.get(k) or {}, v or {}))
            continue
        if existing.get(k) != v:
            changes[k] = {"from": existing.get(k), "to": v}
    await db.hr_salaries.update_one({"id": salary_id}, {"$set": update})
    if changes:
        await db.hr_salary_history.insert_one({
            "id": f"slh_{uuid.uuid4().hex[:8]}",
            "salary_id": salary_id,
            "staff_id": existing.get("staff_id"),
            "staff_name": existing.get("staff_name"),
            "location_id": existing.get("location_id"),
            "changes": changes,
            "changed_at": update["updated_at"],
            "changed_by": current_user["id"],
            "changed_by_name": current_user.get("name", ""),
            "changed_by_role": current_user.get("role", ""),
            "reason": (data.get("reason") or "").strip()[:500],
        })
        await _audit(current_user["id"], "update", "salary", salary_id, {"changes": changes, "staff": existing.get("staff_name")})
    return await db.hr_salaries.find_one({"id": salary_id}, {"_id": 0})


def _describe_override(ov: dict) -> str:
    """Human-readable state of one statutory line for a single employee."""
    if not ov:
        return "campus default"
    bits = []
    if ov.get("enabled") is True:
        bits.append("on")
    elif ov.get("enabled") is False:
        bits.append("off")
    amount = ov.get("amount")
    if ov.get("employer_pays"):
        bits.append(f"employer covers {ov.get('employer_share', 100)}% of the first cycle")
    if amount is not None:
        bits.append(f"{amount}%" if ov.get("is_percentage") else f"{amount}")
    return ", ".join(bits) or "campus default"


def _diff_statutory_overrides(before: dict, after: dict) -> dict:
    """Per-line diff of an employee's statutory overrides, keyed
    `statutory:<line_key>` so the salary history shows who switched which
    statutory line on or off, and when."""
    out = {}
    for key in sorted(set(before or {}) | set(after or {})):
        was, now = (before or {}).get(key) or {}, (after or {}).get(key) or {}
        if was == now:
            continue
        out[f"statutory:{key}"] = {"from": _describe_override(was), "to": _describe_override(now)}
    return out


@router.get("/salaries/history")
async def list_salary_history(staff_id: Optional[str] = None, salary_id: Optional[str] = None, limit: int = 200, current_user: dict = Depends(require_pay_view)):
    """Salary-change audit timeline. Filter by staff_id or salary_id."""
    query = {}
    if staff_id:
        query["staff_id"] = staff_id
    if salary_id:
        query["salary_id"] = salary_id
    if not query:
        # Default: scope to current campus
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    return await db.hr_salary_history.find(query, {"_id": 0}).sort("changed_at", -1).to_list(min(limit, 1000))


@router.delete("/salaries/{salary_id}")
async def delete_salary(salary_id: str, current_user: dict = Depends(require_director)):
    await db.hr_salaries.delete_one({"id": salary_id})
    return {"message": "Salary record deleted"}


# ========== PAYSLIPS ==========

@router.get("/payslips")
async def list_payslips(staff_id: Optional[str] = None, period: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """List payslips scoped by role (iter214, tightened iter388):
    - Anyone without HR or finance access → only their own payslips
    - HR / finance → payslips at their assigned location_ids
    - Admin → all"""
    query = {}
    if staff_id:
        query["staff_id"] = staff_id
    if period:
        query["period"] = period
    # Apply role scope
    scope = _hr_scope(current_user, user_field="staff_id", loc_field="location_id", pay_sensitive=True)
    query.update(scope)
    # Retain campus filter for HR/finance only — admins see truly all
    # (fixes iter214 minor note: admin was previously scoped to active_campus).
    role = (current_user.get("role") or "").lower()
    if role not in {"admin", "system_admin"} and can_view_pay(current_user):
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    return await db.hr_payslips.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)


@router.get("/payslips/upcoming-paydays")
async def upcoming_paydays(
    count: int = 6,
    location_id: Optional[str] = None,
    current_user: dict = Depends(require_director),
):
    """Return the next `count` paydays for a campus, honouring hr_settings
    (pay_frequency, next_pay_date/pay_day, payday_weekday).

    Response: {
      frequency: 'monthly'|'weekly'|'biweekly',
      payday_weekday: int|null,
      paydays: [{ date: 'YYYY-MM-DD', period: '<canonical period label>' }, ...]
    }

    The `period` field is the canonical identifier used by
    `/payslips/generate` — monthly → 'YYYY-MM', weekly/biweekly →
    'YYYY-MM-DD_YYYY-MM-DD (Www)'. The frontend passes it back verbatim.
    """
    loc = location_id or current_user.get("active_campus_id")
    if not loc:
        raise HTTPException(status_code=400, detail="No campus set")
    count = max(1, min(int(count or 6), 24))

    s = await db.hr_settings.find_one({"location_id": loc}, {"_id": 0}) or {}
    freq_raw = s.get("pay_frequency") or "monthly"
    freq = freq_raw.lower().replace(" ", "").replace("_", "-")
    payday_weekday = s.get("payday_weekday")
    today = datetime.now(timezone.utc).date()

    # Anchor payday: next_pay_date wins; else pay_day day-of-month (monthly only).
    # Iter 334: for weekly/biweekly, pay_day (day of month) is meaningless — the
    # cadence is anchor-driven, not calendar-day-driven. So we IGNORE pay_day
    # for those frequencies and force the admin to set next_pay_date instead.
    anchor_iso = (s.get("next_pay_date") or "").strip()
    anchor_d: Optional[dt_date] = None
    if anchor_iso:
        try:
            anchor_d = dt_date.fromisoformat(anchor_iso)
        except Exception:
            anchor_d = None
    if anchor_d is None and freq == "monthly" and s.get("pay_day"):
        try:
            anchor_d = today.replace(day=int(s["pay_day"]))
        except Exception:
            anchor_d = None
    if anchor_d is None and freq != "monthly":
        # Biweekly / weekly without a Next Pay Date — the admin needs to set
        # one before we can compute future paydays. Surface a friendly error
        # instead of silently defaulting to a wrong anchor.
        raise HTTPException(
            status_code=400,
            detail=(
                f"{freq.capitalize()} pay frequency requires a Next Pay Date. "
                "Open HR Settings and set it — future paydays are calculated "
                "from there every 14 days (biweekly) or 7 days (weekly)."
            ),
        )
    if anchor_d is None:
        anchor_d = today.replace(day=min(28, today.day))

    paydays: List[dt_date] = []

    if freq == "monthly":
        # Roll anchor into the current or nearest upcoming month
        d = anchor_d
        while d < today:
            d = _next_payday_after("monthly", d)
        # The payday just gone is kept on the list: early in a month the
        # payslips being made are last month's, and that is the payday which
        # settles them.
        prev = d
        for _ in range(2):
            candidate = prev.replace(day=1) - td(days=1)
            try:
                candidate = candidate.replace(day=d.day)
            except ValueError:
                pass
            if candidate < d:
                prev = candidate
                break
        if prev < d:
            paydays.append(prev)
        paydays.append(d)
        for _ in range(count - 1):
            paydays.append(_next_payday_after("monthly", paydays[-1]))
    else:
        step = 14 if freq in {"biweekly", "bi-weekly", "fortnightly"} else 7
        d = anchor_d
        # Snap first so we walk aligned with the payday weekday preference
        if payday_weekday is not None:
            d = _snap_to_weekday(d, payday_weekday)
        # Walk to the first payday >= today
        while d < today:
            d = d + td(days=step)
            if payday_weekday is not None:
                d = _snap_to_weekday(d, payday_weekday)
        for _ in range(count):
            paydays.append(d)
            d = d + td(days=step)
            if payday_weekday is not None:
                d = _snap_to_weekday(d, payday_weekday)

    return {
        "frequency": freq,
        "payday_weekday": payday_weekday,
        # What payroll is working on right now, so the generator opens on it:
        # last month until the last five days of this one.
        "period_in_hand": _period_in_hand(freq, _cycle_anchor_iso(s), today),
        "paydays": [
            {"date": p.isoformat(), "period": _period_label(freq, p, _cycle_anchor_iso(s))}
            for p in paydays
        ],
    }


@router.post("/payslips/generate")
async def generate_payslips(data: dict, current_user: dict = Depends(require_director)):
    """Generate payslips for a pay period. Body:
    { period: 'YYYY-MM',
      location_id?: str,
      days_worked_override?: {staff_id: days},
      pto_days_override?: {staff_id: days},
      use_timesheets?: bool  (default true — pulls approved timesheets for the period)
    }"""
    # No period given: the month payroll is working on, which in the first
    # weeks of a month is the one just gone.
    period = data.get("period") or _payroll_month_in_hand(datetime.now(timezone.utc).date())
    location_id = data.get("location_id")
    days_worked = dict(data.get("days_worked_override") or {})
    pto_days = dict(data.get("pto_days_override") or {})
    hours_worked = dict(data.get("hours_worked_override") or {})
    use_timesheets = data.get("use_timesheets", True)
    # Merge in approved timesheets — explicit overrides win
    if use_timesheets:
        async for ts in db.hr_timesheets.find({"period": period, "status": "approved"}, {"_id": 0}):
            days_worked.setdefault(ts["staff_id"], ts.get("days_worked"))
            pto_days.setdefault(ts["staff_id"], ts.get("pto_days", 0))
            if ts.get("hours_worked") is not None:
                hours_worked.setdefault(ts["staff_id"], ts.get("hours_worked"))
    return await _generate_payslips_for(period, location_id, current_user, days_worked, pto_days, hours_worked)


@router.post("/payslips/preview")
async def preview_payslips(data: dict, current_user: dict = Depends(require_director)):
    # Charges already shown on an earlier row of this same dry run.
    previewed_losses: set = set()
    """Dry-run of `/payslips/generate` — computes every staffer's gross / net
    for the given period WITHOUT writing anything to the database. Used by the
    HR Preview dialog so directors can catch surprises before drafting.

    Same body as `/payslips/generate`. Response:
      { period, location_id, count, existing_count, rows: [
          { staff_id, staff_name, department, currency, base_salary,
            pay_frequency, gross, allowances, deductions, net,
            unpaid_leave_days, working_days, days_worked, pto_days,
            already_generated (bool) }
      ] }
    """
    # No period given: the month payroll is working on, which in the first
    # weeks of a month is the one just gone.
    period = data.get("period") or _payroll_month_in_hand(datetime.now(timezone.utc).date())
    location_id = data.get("location_id")
    days_worked_override = dict(data.get("days_worked_override") or {})
    pto_days_override = dict(data.get("pto_days_override") or {})
    hours_worked_override = dict(data.get("hours_worked_override") or {})
    if data.get("use_timesheets", True):
        async for ts in db.hr_timesheets.find({"period": period, "status": "approved"}, {"_id": 0}):
            days_worked_override.setdefault(ts["staff_id"], ts.get("days_worked"))
            pto_days_override.setdefault(ts["staff_id"], ts.get("pto_days", 0))
            if ts.get("hours_worked") is not None:
                hours_worked_override.setdefault(ts["staff_id"], ts.get("hours_worked"))

    is_multi_pay = _period_is_multi_pay(period)
    query = {"status": "active"}
    if location_id:
        query["location_id"] = location_id
    salaries = await db.hr_salaries.find(query, {"_id": 0}).to_list(500)

    rows = []
    existing_count = 0
    compliance_cache: dict = {}
    for sal in salaries:
        existing = await db.hr_payslips.find_one(
            {"salary_id": sal["id"], "period": period}, {"_id": 0, "id": 1}
        )
        already = bool(existing)
        if already:
            existing_count += 1

        monthly_base = float(sal.get("base_salary", 0) or 0)
        wage_type = (sal.get("wage_type") or "salary").lower()
        unpaid_days, working_days = await _unpaid_leave_days_in_period(sal["staff_id"], period)
        override_days = days_worked_override.get(sal["staff_id"])
        hours_override = hours_worked_override.get(sal["staff_id"])
        eff_days = override_days if override_days is not None else max(0, working_days - unpaid_days)
        hol = await _holiday_credit(sal, period, await db.hr_timesheets.find_one({"period": period, "staff_id": sal["staff_id"], "status": "approved"}, {"_id": 0}))
        hours_for_calc = hours_override
        days_for_calc = eff_days if wage_type in {"daily", "hourly"} else None
        if wage_type == "hourly" and hol["hours"]:
            hours_for_calc = (hours_override if hours_override is not None else float(eff_days) * 8.0) + hol["hours"]
        elif wage_type == "daily" and hol["days"]:
            days_for_calc = float(eff_days) + hol["days"]
        base_gross, wage_details = _compute_base_gross(
            sal, period, working_days, days_for_calc, hours_for_calc,
        )
        if hol["note"]:
            wage_details += f" — incl. {hol['note']}"
        skip_days_proration = wage_type in {"daily", "hourly"}
        proration_amount = 0.0
        effective_gross = base_gross
        if not skip_days_proration and unpaid_days > 0 and working_days > 0 and base_gross > 0:
            proration_amount = round(base_gross * (unpaid_days / working_days), 2)
            effective_gross = max(0.0, base_gross - proration_amount)

        deductions = proration_amount
        allowances = 0.0
        if not skip_days_proration and override_days is not None and working_days > 0 and base_gross > 0:
            wd_after_unpaid = max(0, working_days - unpaid_days)
            days_worked_val = float(override_days)
            if wd_after_unpaid > 0 and days_worked_val < wd_after_unpaid:
                short_days = wd_after_unpaid - days_worked_val
                short_amount = round(effective_gross * (short_days / wd_after_unpaid), 2)
                effective_gross = max(0.0, effective_gross - short_amount)
                deductions += short_amount

        gross_for_pct = effective_gross
        for li in (sal.get("line_items") or []):
            amt = float(li.get("amount", 0))
            if li.get("is_percentage"):
                amt = gross_for_pct * amt / 100
            if li.get("type") == "deduction":
                deductions += amt
            else:
                allowances += amt
        sal_loc = sal.get("location_id") or location_id or ""
        if sal_loc not in compliance_cache:
            compliance_cache[sal_loc] = await compliance_lines_for(sal_loc)
        stat = apply_statutory_lines(compliance_cache[sal_loc], sal, gross_for_pct, period=period)
        deductions += stat["employee_deductions"]
        allowances += stat["pay_additions"]
        # iter419 — show any negligence charge that will come off, without
        # marking it: a preview must never swallow a debt.
        preview_loss_lines, preview_apps = await pending_loss_lines(
            sal["staff_id"], max(0.0, base_gross + allowances - deductions),
            exclude=previewed_losses)
        previewed_losses.update(a["loss_id"] for a in preview_apps)
        for line in preview_loss_lines:
            deductions += float(line["amount"])
        net = base_gross + allowances - deductions

        rows.append({
            "staff_id": sal["staff_id"],
            "staff_name": sal.get("staff_name", ""),
            "department": sal.get("department", ""),
            "currency": sal.get("currency", "UGX"),
            "base_salary": monthly_base,
            "wage_type": wage_type,
            "wage_details": wage_details,
            "pay_frequency": sal.get("pay_frequency") or "monthly",
            "gross": round(base_gross, 2),
            "allowances": round(allowances, 2),
            "deductions": round(deductions, 2),
            "net": round(net, 2),
            "statutory_items": stat["items"],
            "stock_loss_items": preview_loss_lines,
            "employer_contributions": stat["employer_cost"],
            "total_cost": round(base_gross + allowances + stat["employer_cost"], 2),
            "unpaid_leave_days": unpaid_days,
            "working_days": working_days,
            "days_worked": override_days if override_days is not None else max(0, working_days - unpaid_days),
            "pto_days": pto_days_override.get(sal["staff_id"], 0),
            "holiday_credit": hol,
            "already_generated": already,
        })

    return {
        "period": period,
        "location_id": location_id,
        "count": len(rows),
        "existing_count": existing_count,
        "rows": rows,
    }


@router.post("/payslips/manual")
async def manual_payslip(data: dict, current_user: dict = Depends(require_director)):
    """One-off payslip — HR types the amount + deductions directly, no recurring
    salary record needed. Use for casual workers, end-of-year bonuses, hardship
    payments, severance, etc.

    iter354 — the period is now normalised onto the campus pay cycle
    (weekly / fortnightly / monthly + anchor, see `_period_containing`), and the
    working-day breakdown is filled in from leave + the approved timesheet, so a
    manual slip reads exactly like a generated one instead of showing "—".

    Body: {
        staff_id: str,             # users.id (or members.id) of the recipient
        period: canonical period label, or any date inside the period,
        gross_salary: number,      # base amount the payslip pays out
        currency?: str (default UGX),
        allowances?: [{ name, amount }],
        deductions?: [{ name, amount }],
        notes?: str,
    }
    """
    staff_id = (data.get("staff_id") or "").strip()
    if not staff_id:
        raise HTTPException(status_code=400, detail="staff_id required")
    period = (data.get("period") or "").strip()
    if not period:
        raise HTTPException(status_code=400, detail="period required")
    try:
        gross = float(data.get("gross_salary") or 0)
    except Exception:
        raise HTTPException(status_code=400, detail="gross_salary must be a number")
    if gross <= 0:
        raise HTTPException(status_code=400, detail="gross_salary must be > 0")

    # Resolve staff record (users first, then members fallback)
    staff = await db.users.find_one({"id": staff_id}, {"_id": 0, "id": 1, "name": 1, "department": 1, "location_id": 1, "email": 1})
    if not staff:
        staff = await db.members.find_one({"id": staff_id}, {"_id": 0, "id": 1, "name": 1, "department": 1, "location_id": 1, "email": 1})
    if not staff:
        raise HTTPException(status_code=404, detail=f"Staff {staff_id} not found")

    # ---- Normalise the period onto this campus's pay cycle (iter354) ----
    loc_id = (data.get("location_id") or staff.get("location_id")
              or current_user.get("active_campus_id") or "")
    settings = await db.hr_settings.find_one({"location_id": loc_id}, {"_id": 0}) or {}
    freq = _normalize_freq(settings.get("pay_frequency"))
    anchor = _cycle_anchor_iso(settings)
    requested_period = period
    canonical = _period_containing(freq, anchor, _period_bounds(period)[0])
    if canonical != period:
        period = canonical

    # ---- Day breakdown, same maths the generated payslips use ----
    unpaid_days, working_days = await _unpaid_leave_days_in_period(staff_id, period)
    ts = await db.hr_timesheets.find_one(
        {"staff_id": staff_id, "period": period, "status": {"$in": ["approved", "submitted"]}},
        {"_id": 0, "days_worked": 1, "hours_worked": 1, "pto_days": 1},
        sort=[("status", 1)],
    )
    days_worked = (ts or {}).get("days_worked")
    if days_worked is None:
        days_worked = max(0, working_days - unpaid_days)
    p_start, p_end = _period_bounds(period)

    # Sanitise line items
    line_items = []
    total_allowances = 0.0
    for li in (data.get("allowances") or []):
        try:
            amt = float(li.get("amount") or 0)
        except Exception:
            continue
        if amt <= 0:
            continue
        line_items.append({
            "name": (li.get("name") or "Allowance")[:60],
            "type": "allowance",
            "amount": amt,
            "calculated_amount": amt,
            "is_percentage": False,
        })
        total_allowances += amt
    total_deductions = 0.0
    for li in (data.get("deductions") or []):
        try:
            amt = float(li.get("amount") or 0)
        except Exception:
            continue
        if amt <= 0:
            continue
        line_items.append({
            "name": (li.get("name") or "Deduction")[:60],
            "type": "deduction",
            "amount": amt,
            "calculated_amount": amt,
            "is_percentage": False,
        })
        total_deductions += amt

    net = gross + total_allowances - total_deductions
    # iter381 — a one-off slip is still payroll: campus statutory lines apply
    # unless HR explicitly opts out (e.g. a reimbursement that isn't earnings).
    stat = {"items": [], "employee_deductions": 0.0, "pay_additions": 0.0,
            "employer_cost": 0.0, "withheld_liability": 0.0}
    if not data.get("skip_statutory"):
        stat = apply_statutory_lines(await compliance_lines_for(loc_id),
                                     {"statutory_overrides": data.get("statutory_overrides") or {}}, gross,
                                     period=period)
        line_items.extend(stat["items"])
        total_deductions += stat["employee_deductions"]
        total_allowances += stat["pay_additions"]
        net = gross + total_allowances - total_deductions
    payslip = {
        "id": f"ps_{uuid.uuid4().hex[:8]}",
        "salary_id": None,             # null = manual one-off, not tied to a salary record
        "is_manual": True,
        "staff_id": staff_id,
        "staff_name": staff.get("name", ""),
        "department": staff.get("department", ""),
        "location_id": staff.get("location_id") or current_user.get("active_campus_id"),
        "period": period,
        "period_requested": requested_period if requested_period != period else None,
        "period_start": p_start.isoformat(),
        "period_end": p_end.isoformat(),
        "pay_frequency": freq,
        "working_days": working_days,
        "days_worked": days_worked,
        "pto_days": (ts or {}).get("pto_days") or 0,
        "hours_worked": (ts or {}).get("hours_worked"),
        "unpaid_leave_days": unpaid_days,
        "payroll_location_id": loc_id or None,
        "gross_salary": gross,
        "allowances": total_allowances,
        "deductions": total_deductions,
        "net_salary": net,
        "employer_contributions": stat["employer_cost"],
        "statutory_withheld": stat["withheld_liability"],
        "total_cost": round(gross + total_allowances + stat["employer_cost"], 2),
        "currency": (data.get("currency") or "UGX")[:8],
        "line_items": line_items,
        "notes": (data.get("notes") or "")[:500],
        "status": "draft",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
        "created_by_name": current_user.get("name", ""),
    }
    await db.hr_payslips.insert_one(payslip)
    payslip.pop("_id", None)
    await _audit(
        current_user["id"], "create", "manual_payslip", payslip["id"],
        {"staff_id": staff_id, "period": period, "period_requested": requested_period,
         "net": net, "currency": payslip["currency"]},
    )
    return payslip


@router.post("/payslips/backfill-periods")
async def backfill_payslip_periods(data: dict = None, current_user: dict = Depends(require_admin)):
    """iter354 — move historical payslips onto the campus pay cycle and fill in
    the day breakdown they were missing.

    Payslips created before the pay-cycle work (and every manual payslip) were
    labelled with a plain month and carried no working-days / days-worked
    figures, so a fortnightly campus printed slips claiming to cover a whole
    month. This recomputes, per payslip, the canonical period that contains its
    original window and fills period_start/period_end, working_days,
    days_worked, pto_days and unpaid_leave_days.

    The original label is preserved as `legacy_period` so nothing is lost.

    Body: { dry_run?: bool = true, location_id?: str, include_paid?: bool = true }
    """
    data = data or {}
    dry_run = data.get("dry_run", True)
    query = {}
    if data.get("location_id"):
        query["$or"] = [{"payroll_location_id": data["location_id"]}, {"location_id": data["location_id"]}]
    if data.get("include_paid") is False:
        query["status"] = {"$ne": "paid"}

    settings_cache: dict = {}
    changes = []
    scanned = 0
    async for ps in db.hr_payslips.find(query, {"_id": 0}):
        scanned += 1
        loc = ps.get("payroll_location_id") or ps.get("location_id") or ""
        if loc not in settings_cache:
            settings_cache[loc] = await db.hr_settings.find_one({"location_id": loc}, {"_id": 0}) or {}
        st = settings_cache[loc]
        freq = _normalize_freq(st.get("pay_frequency"))
        anchor = _cycle_anchor_iso(st)
        old_period = ps.get("period") or ""
        old_start, _old_end = _period_bounds(old_period)
        canonical = _period_containing(freq, anchor, old_start)
        p_start, p_end = _period_bounds(canonical)
        unpaid_days, working_days = await _unpaid_leave_days_in_period(ps.get("staff_id") or "", canonical)
        ts = await db.hr_timesheets.find_one(
            {"staff_id": ps.get("staff_id"), "period": canonical, "status": {"$in": ["approved", "submitted"]}},
            {"_id": 0, "days_worked": 1, "hours_worked": 1, "pto_days": 1},
        )
        days_worked = (ts or {}).get("days_worked")
        if days_worked is None:
            days_worked = ps.get("days_worked")
        if days_worked is None:
            days_worked = max(0, working_days - unpaid_days)
        update = {
            "period": canonical,
            "period_start": p_start.isoformat(),
            "period_end": p_end.isoformat(),
            "pay_frequency": freq,
            "working_days": working_days,
            "days_worked": days_worked,
            "unpaid_leave_days": ps.get("unpaid_leave_days") if ps.get("unpaid_leave_days") is not None else unpaid_days,
            "pto_days": ps.get("pto_days") or (ts or {}).get("pto_days") or 0,
            "period_backfilled_at": datetime.now(timezone.utc).isoformat(),
        }
        needs = (
            canonical != old_period
            or ps.get("period_start") != update["period_start"]
            or ps.get("working_days") != working_days
            or ps.get("days_worked") != days_worked
        )
        if not needs:
            continue
        changes.append({
            "payslip_id": ps.get("id"),
            "staff_name": ps.get("staff_name"),
            "status": ps.get("status"),
            "old_period": old_period,
            "new_period": canonical,
            "covers": f"{p_start.isoformat()} → {p_end.isoformat()}",
            "working_days": working_days,
            "days_worked": days_worked,
            "relabelled": canonical != old_period,
        })
        if not dry_run:
            if old_period and not ps.get("legacy_period"):
                update["legacy_period"] = old_period
            await db.hr_payslips.update_one({"id": ps["id"]}, {"$set": update})

    if not dry_run:
        await _audit(current_user["id"], "backfill", "hr_payslips", "periods",
                     {"scanned": scanned, "updated": len(changes)})
    return {
        "dry_run": bool(dry_run),
        "scanned": scanned,
        "changed": len(changes),
        "relabelled": sum(1 for c in changes if c["relabelled"]),
        "changes": changes[:500],
    }


async def _unpaid_leave_days_in_period(staff_id: str, period: str) -> tuple:
    """Return (unpaid_days, working_days_in_period) for ANY period label.

    iter354 — this used to parse `YYYY-MM` only, so on a weekly/fortnightly
    campus it silently returned (0, 0): payslips came out with 0 working days
    and no unpaid-leave proration. `_period_bounds` handles both shapes.
    """
    first, last = _period_bounds(period)
    if not first or not last or last < first:
        return (0.0, 0)
    # Count working days in the period
    working = 0
    d = first
    while d <= last:
        if d.weekday() < 5:
            working += 1
        d += td(days=1)
    # Tally approved unpaid leave days that overlap the period
    unpaid_total = 0.0
    async for lr in db.hr_leave_requests.find({
        "staff_id": staff_id,
        "status": "approved",
        "start_date": {"$lte": last.isoformat()},
        "end_date": {"$gte": first.isoformat()},
    }, {"_id": 0}):
        # Resolve whether this leave_type is paid (campus-overridable)
        lt_id = lr.get("leave_type")
        is_paid = True
        if lt_id == "unpaid":
            is_paid = False
        else:
            loc_id = lr.get("location_id")
            settings = await db.hr_settings.find_one({"location_id": loc_id}, {"_id": 0, "leave_types": 1}) if loc_id else None
            types = (settings or {}).get("leave_types") or DEFAULT_LEAVE_TYPES
            t = next((t for t in types if t.get("id") == lt_id), None)
            if t and t.get("paid") is False:
                is_paid = False
        if is_paid:
            continue
        # Days within the period (business days only)
        try:
            sd = dt_date.fromisoformat(lr["start_date"][:10])
            ed = dt_date.fromisoformat(lr["end_date"][:10])
        except Exception:
            continue
        sd = max(sd, first); ed = min(ed, last)
        if ed < sd:
            continue
        biz = 0
        d = sd
        while d <= ed:
            if d.weekday() < 5:
                biz += 1
            d += td(days=1)
        if lr.get("half_day") and lr.get("days") == 0.5 and biz == 1:
            unpaid_total += 0.5
        else:
            unpaid_total += biz
    return (unpaid_total, working)


async def _generate_payslips_for(period: str, location_id: str, current_user: dict, days_worked_override: dict = None, pto_days_override: dict = None, hours_worked_override: dict = None) -> dict:
    """Shared helper: generate missing payslips for a period + optional location.
    Applies automatic unpaid-leave proration: gross is reduced by (unpaid_days / working_days)
    and a transparent line-item 'Unpaid leave proration' is added so payslip math is auditable.

    New optional dicts:
    - days_worked_override: {staff_id: days} — override with an explicit day count
      (from an approved timesheet or manager input). Prorates gross by
      days_worked/working_days.
    - pto_days_override: {staff_id: days} — paid time off (does NOT reduce gross,
      informational only, printed on payslip).

    Bi-weekly / weekly: when `period` is a multi-pay window
    (e.g. '2026-02-09_2026-02-22 (W07)'), the salary's base_salary is treated
    as a MONTHLY figure and pro-rated to the pay frequency via `_proration_factor`.
    """
    days_worked_override = days_worked_override or {}
    pto_days_override = pto_days_override or {}
    hours_worked_override = hours_worked_override or {}
    is_multi_pay = _period_is_multi_pay(period)
    query = {"status": "active"}
    if location_id:
        query["location_id"] = location_id
    salaries = await db.hr_salaries.find(query, {"_id": 0}).to_list(500)
    # Approved timesheets for the period — used to know which days were
    # actually worked so holiday credit can stack correctly (iter 316).
    ts_by_staff = {}
    async for _ts in db.hr_timesheets.find({"period": period, "status": "approved"}, {"_id": 0}):
        ts_by_staff[_ts["staff_id"]] = _ts
    compliance_cache: dict = {}
    generated = []
    for sal in salaries:
        existing = await db.hr_payslips.find_one({"salary_id": sal["id"], "period": period})
        if existing:
            continue
        # Iter 336 — per-salary wage_type overrides the monthly-proration
        # path. Daily/hourly/weekly/biweekly rates are multiplied by the
        # units actually worked in this period instead of scaled by
        # 12/26 etc. `_compute_base_gross` returns a human explanation
        # that we surface as a line-item detail.
        monthly_base = float(sal.get("base_salary", 0) or 0)
        wage_type = (sal.get("wage_type") or "salary").lower()
        # Peek at unpaid-leave-adjusted working days first so daily/hourly
        # calcs can use `working_days - unpaid_days` when no explicit
        # override is provided.
        unpaid_days_peek, working_days_peek = await _unpaid_leave_days_in_period(sal["staff_id"], period)
        override_days = days_worked_override.get(sal["staff_id"])
        # Optional per-staff hours override — populated by timesheets when
        # they carry `hours_worked` (see hr_timesheets fetch above). Left None
        # otherwise; `_compute_base_gross` falls back to days × 8h.
        hours_override = hours_worked_override.get(sal["staff_id"])
        eff_days = override_days if override_days is not None else max(0, working_days_peek - unpaid_days_peek)
        hol = await _holiday_credit(sal, period, ts_by_staff.get(sal["staff_id"]))
        hours_for_calc = hours_override
        days_for_calc = eff_days if wage_type in {"daily", "hourly"} else None
        if wage_type == "hourly" and hol["hours"]:
            hours_for_calc = (hours_override if hours_override is not None else float(eff_days) * 8.0) + hol["hours"]
        elif wage_type == "daily" and hol["days"]:
            days_for_calc = float(eff_days) + hol["days"]
        base_gross, wage_details = _compute_base_gross(
            sal, period, working_days_peek, days_for_calc, hours_for_calc
        )
        if hol["note"]:
            wage_details += f" — incl. {hol['note']}"
        deductions = 0
        allowances = 0
        items = []
        # Iter 336: for daily/hourly wage types we prefer the direct
        # rate × units math computed above. Skipping the unpaid-leave
        # proration + shortfall block avoids double-counting since the
        # base_gross ALREADY reflects days_worked.
        skip_days_proration = wage_type in {"daily", "hourly"}
        # ---- Unpaid leave proration (existing) ----
        unpaid_days, working_days = unpaid_days_peek, working_days_peek
        proration_amount = 0.0
        effective_gross = base_gross
        if not skip_days_proration and unpaid_days > 0 and working_days > 0 and base_gross > 0:
            proration_amount = round(base_gross * (unpaid_days / working_days), 2)
            effective_gross = max(0.0, base_gross - proration_amount)
            items.append({
                "name": "Unpaid leave proration",
                "type": "deduction",
                "amount": proration_amount,
                "is_percentage": False,
                "calculated_amount": proration_amount,
                "auto_generated": True,
                "details": f"{unpaid_days} unpaid day(s) ÷ {working_days} working days",
            })
            deductions += proration_amount

        # ---- Manual days_worked override (from timesheet or director) ----
        override_days = days_worked_override.get(sal["staff_id"])
        pto_days = pto_days_override.get(sal["staff_id"])
        if not skip_days_proration and override_days is not None and working_days > 0 and base_gross > 0:
            # Recompute gross based on actual days worked
            wd_after_unpaid = max(0, working_days - unpaid_days)
            days_worked_val = float(override_days)
            if wd_after_unpaid > 0 and days_worked_val < wd_after_unpaid:
                short_days = wd_after_unpaid - days_worked_val
                short_amount = round(effective_gross * (short_days / wd_after_unpaid), 2)
                effective_gross = max(0.0, effective_gross - short_amount)
                items.append({
                    "name": "Days-worked adjustment",
                    "type": "deduction",
                    "amount": short_amount,
                    "is_percentage": False,
                    "calculated_amount": short_amount,
                    "auto_generated": True,
                    "details": f"{days_worked_val} of {wd_after_unpaid} days worked ({short_days} day(s) short)",
                })
                deductions += short_amount

        gross = effective_gross  # Allowances / % deductions compute against the post-proration gross
        for li in (sal.get("line_items") or []):
            amt = float(li.get("amount", 0))
            if li.get("is_percentage"):
                amt = gross * amt / 100
            if li.get("type") == "deduction":
                deductions += amt
                items.append({**li, "calculated_amount": amt, "source": "salary", "scope": "employee"})
            else:
                allowances += amt
                items.append({**li, "calculated_amount": amt, "source": "salary", "scope": "employee"})
        # iter381 — campus statutory lines (PAYE, NSSF, employer contributions)
        # apply to everyone, with the employee's own override honoured.
        sal_loc = sal.get("location_id") or location_id or ""
        if sal_loc not in compliance_cache:
            compliance_cache[sal_loc] = await compliance_lines_for(sal_loc)
        stat = apply_statutory_lines(compliance_cache[sal_loc], sal, gross, period=period)
        # Lock an employer-covered instalment to this collection cycle, so the
        # gesture lasts one cycle and then reverts to the employee.
        for s_key, s_cycle in (stat.get("cycle_stamps") or {}).items():
            await db.hr_salaries.update_one(
                {"id": sal["id"]},
                {"$set": {f"statutory_overrides.{s_key}.employer_pays_cycle": s_cycle}})
            sal.setdefault("statutory_overrides", {}).setdefault(s_key, {})["employer_pays_cycle"] = s_cycle
        deductions += stat["employee_deductions"]
        allowances += stat["pay_additions"]
        items.extend(stat["items"])
        # iter419 — stock a staff member lost through negligence comes off this
        # pay, in instalments if it is bigger than what is left of it. Nothing
        # is marked until the payslip below is actually saved.
        loss_lines, loss_apps = await pending_loss_lines(
            sal["staff_id"], max(0.0, base_gross + allowances - deductions))
        for line in loss_lines:
            deductions += float(line["amount"])
        items.extend(loss_lines)
        # Net is computed against original base for transparency: base + allowances - deductions
        # (deductions already includes the unpaid-leave proration + days-worked adjustment)
        net = base_gross + allowances - deductions
        payslip = {
            "id": f"ps_{uuid.uuid4().hex[:8]}",
            "salary_id": sal["id"],
            "staff_id": sal["staff_id"],
            "staff_name": sal.get("staff_name", ""),
            "department": sal.get("department", ""),
            "location_id": sal.get("location_id", ""),
            "period": period,
            "gross_salary": base_gross,
            "allowances": allowances,
            "deductions": deductions,
            "net_salary": net,
            "unpaid_leave_days": unpaid_days,
            "working_days": working_days,
            "days_worked": override_days if override_days is not None else (max(0, working_days - unpaid_days)),
            "hours_worked": hours_override,
            "holiday_credit": hol,
            "pto_days": pto_days if pto_days is not None else 0,
            "unpaid_leave_proration": proration_amount,
            "currency": sal.get("currency", "UGX"),
            # iter381 — employer side of payroll: what the org pays on top of
            # the salary (NSSF employer, insurance) and the real cost of
            # employing this person.
            "employer_contributions": stat["employer_cost"],
            "statutory_withheld": stat["withheld_liability"],
            "total_cost": round(base_gross + allowances + stat["employer_cost"], 2),
            # iter 336 — persist wage_type + human breakdown so the PDF /
            # portal payslip view can display the same explainer as the
            # generation-time preview table.
            "wage_type": wage_type,
            "wage_details": wage_details,
            "line_items": items,
            "status": "draft",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_by": current_user["id"],
        }
        await db.hr_payslips.insert_one(payslip)
        if loss_apps:
            await mark_loss_deductions(loss_apps, payslip["id"], period)
        payslip.pop("_id", None)
        generated.append(payslip)
    await _audit(current_user["id"], "create", "payslips", period, {"count": len(generated)})
    return {"generated": len(generated), "payslips": generated}


@router.post("/payslips/generate-payday")
async def generate_payday_payslips(current_user: dict = Depends(require_director)):
    """Generate payslips for every campus whose payday falls today, honouring
    each campus's `pay_frequency` (monthly / bi-weekly / weekly). A month can
    contain 2 or 3 bi-weekly paydays; each landing on today triggers its own
    period. After successful generation, `next_pay_date` is rolled forward on
    the campus HR settings so the next cron/manual run picks up the following
    payday automatically."""
    today = datetime.now(timezone.utc).date()
    today_iso = today.strftime("%Y-%m-%d")
    settings = await db.hr_settings.find({"hr_enabled": True}, {"_id": 0}).to_list(200)
    all_generated: list = []
    total_count = 0
    fired_periods: list = []
    for s in settings:
        loc_id = s.get("location_id", "")
        if not loc_id:
            continue
        freq = s.get("pay_frequency") or "monthly"
        # Prefer the stored next_pay_date; fall back to legacy day-of-month.
        anchor = s.get("next_pay_date") or ""
        if not anchor and s.get("pay_day"):
            try:
                anchor = today.replace(day=int(s["pay_day"])).isoformat()
            except Exception:
                anchor = ""
        # All paydays in this month for this campus (snapped to payday_weekday if set)
        paydays = _paydays_for_frequency(freq, anchor, today, payday_weekday=s.get("payday_weekday"))
        if today not in paydays:
            continue
        period = _period_label(freq, today, _cycle_anchor_iso(s))
        res = await _generate_payslips_for(period, loc_id, current_user)
        total_count += res["generated"]
        all_generated.extend(res["payslips"])
        fired_periods.append({"location_id": loc_id, "period": period, "frequency": freq})
        # Roll next_pay_date forward so the next scheduled tick picks it up.
        next_pd = _next_payday_after(freq, today, payday_weekday=s.get("payday_weekday"))
        await db.hr_settings.update_one(
            {"location_id": loc_id},
            {"$set": {"next_pay_date": next_pd.isoformat()}},
        )
    if not fired_periods:
        return {"generated": 0, "payslips": [], "message": f"No campuses have payday today ({today_iso})", "date": today_iso}
    return {
        "generated": total_count,
        "payslips": all_generated,
        "date": today_iso,
        "campuses_fired": fired_periods,
    }


@router.post("/payslips/pay-batch")
async def pay_batch_payslips(data: dict, current_user: dict = Depends(require_director)):
    """Mark a batch of approved payslips as PAID in one go (bi-weekly / monthly payday).
    Body: {payslip_ids: [...] }  OR  {period: 'YYYY-MM', location_id?}
    Each marked-paid payslip contributes to a single aggregated daily expense line."""
    ids = data.get("payslip_ids") or []
    if not ids:
        # Build from period + optional location
        period = data.get("period")
        if not period:
            raise HTTPException(status_code=400, detail="Provide payslip_ids or period")
        query = {"period": period, "status": "approved"}
        if data.get("location_id"):
            query["location_id"] = data["location_id"]
        approved = await db.hr_payslips.find(query, {"_id": 0, "id": 1}).to_list(500)
        ids = [p["id"] for p in approved]
    if not ids:
        return {"paid_count": 0, "message": "No approved payslips matched"}
    paid_count = 0
    aggregated_total = 0
    finance_warnings = []
    blocked = []
    for pid in ids:
        payslip = await db.hr_payslips.find_one({"id": pid, "status": {"$ne": "paid"}}, {"_id": 0})
        if not payslip:
            continue
        # iter382 — a batch must not become a way around the second signature.
        try:
            await _require_dual_approval(payslip)
        except HTTPException as ex:
            blocked.append({"payslip_id": pid, "staff_name": payslip.get("staff_name"), "reason": ex.detail})
            continue
        reason = await _aggregate_payroll_expense(payslip, current_user)
        if reason:
            finance_warnings.append({"payslip_id": pid, "staff_name": payslip.get("staff_name"), "reason": reason})
        # iter-split-payroll: fan the paid amount out to department cost centres
        # so per-department P&L takes its share. Reads splits from the staff's
        # salary record; writes rows to `expense_allocations` (structured
        # dimension distinct from the aggregate expense ledger entry).
        try:
            sal = await db.hr_salaries.find_one(
                {"staff_id": payslip.get("staff_id"), "status": "active"},
                {"_id": 0, "department_splits": 1, "department_ids": 1},
            ) or {}
            splits = sal.get("department_splits") or []
            net = float(payslip.get("net_salary") or 0)
            if splits and net > 0:
                today_iso = datetime.now(timezone.utc).isoformat()[:10]
                loc_id = payslip.get("payroll_location_id") or payslip.get("location_id") or ""
                for s in splits:
                    dept_id = s.get("department_id")
                    pct = float(s.get("pct") or 0)
                    if not dept_id or pct <= 0:
                        continue
                    await db.expense_allocations.insert_one({
                        "id": f"alloc_{uuid.uuid4().hex[:8]}",
                        "source": "payslip",
                        "payslip_id": pid,
                        "staff_id": payslip.get("staff_id"),
                        "department_id": dept_id,
                        "location_id": loc_id,
                        "amount": round(net * pct / 100.0, 2),
                        "currency": payslip.get("currency", "UGX"),
                        "pct": pct,
                        "date": today_iso,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    })
        except Exception as ex:
            logger.error(f"Payroll split alloc failed for {pid}: {ex}")
        await db.hr_payslips.update_one({"id": pid}, {"$set": {
            "status": "paid",
            "paid_at": datetime.now(timezone.utc).isoformat(),
            "paid_by": current_user["id"],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }})
        paid_count += 1
        aggregated_total += float(payslip.get("net_salary") or 0)
        await _email_payslip({**payslip, "status": "paid"})
    await _audit(current_user["id"], "pay-batch", "hr_payslips", f"{paid_count} payslips", {"total": aggregated_total})
    msg = (f"{paid_count} paid · {len(finance_warnings)} could not post to finance"
           if finance_warnings else f"{paid_count} paid and posted to finance")
    if blocked:
        msg += f" · {len(blocked)} skipped — second approval missing"
    return {"paid_count": paid_count, "total_paid": aggregated_total,
            "posted_to_finance": paid_count - len(finance_warnings),
            "finance_warnings": finance_warnings,
            "blocked": blocked,
            "message": msg}


@router.get("/payslips/{payslip_id}/allocations")
async def payslip_allocations(payslip_id: str, current_user: dict = Depends(require_director)):
    """List the department-split expense allocations produced when this
    payslip was marked paid. Powers the "This payslip contributed X to
    HR, Y to Social Work" info-strip on the payslip detail dialog.
    """
    p = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0, "id": 1, "status": 1, "net_salary": 1, "currency": 1})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    allocations = await db.expense_allocations.find({"payslip_id": payslip_id}, {"_id": 0}).to_list(50)
    # Enrich with department names for the UI
    dept_ids = list({a.get("department_id") for a in allocations if a.get("department_id")})
    depts = {}
    if dept_ids:
        async for d in db.departments.find({"id": {"$in": dept_ids}}, {"_id": 0, "id": 1, "name": 1, "color": 1}):
            depts[d["id"]] = d
    return {
        "payslip": p,
        "allocations": [
            {**a, "department_name": depts.get(a.get("department_id"), {}).get("name"),
             "department_color": depts.get(a.get("department_id"), {}).get("color")}
            for a in allocations
        ],
    }


@router.delete("/payslips/{payslip_id}")
async def delete_payslip(payslip_id: str, current_user: dict = Depends(require_director)):
    """Delete a payslip. Only DRAFTS may be deleted — approved/paid payslips
    are audit-locked. Reverses any linked expense allocations for safety
    (draft payslips never post to the ledger, so nothing to undo there)."""
    p = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if (p.get("status") or "").lower() != "draft":
        raise HTTPException(
            status_code=400,
            detail="Only draft payslips can be deleted. Approved or paid payslips must be voided via edit.",
        )
    await db.hr_payslips.delete_one({"id": payslip_id})
    # Any negligence charge taken on this payslip is owed again (iter419).
    restored = await unmark_loss_deductions(payslip_id)
    await _audit(current_user["id"], "delete", "payslip", payslip_id, {"period": p.get("period"), "staff_id": p.get("staff_id")})
    return {"deleted": True, "id": payslip_id, "stock_losses_reopened": restored}


@router.post("/payslips/recompute-statutory")
async def recompute_statutory_lines(data: dict, current_user: dict = Depends(require_director)):
    """Re-apply the campus compliance lines to DRAFT payslips.

    Needed whenever an employee is switched on/off a statutory line, or a line
    is changed from "everyone" to opt-in — the drafts already in flight would
    otherwise keep the old deduction. Approved and paid payslips are never
    touched; regenerate those through the normal flow instead.
    """
    q: dict = {"status": "draft"}
    if data.get("period"):
        q["period"] = data["period"]
    drafts = await db.hr_payslips.find(q, {"_id": 0}).to_list(2000)
    compliance_cache: dict = {}
    changed, unchanged = 0, 0
    for ps in drafts:
        sal = await db.hr_salaries.find_one({"id": ps.get("salary_id")}, {"_id": 0}) or {}
        loc = sal.get("location_id") or ps.get("location_id") or ""
        if loc not in compliance_cache:
            compliance_cache[loc] = await compliance_lines_for(loc)
        items = ps.get("line_items") or []
        # Peel the previous statutory rows off, keeping the salary's own ones.
        old_ded = sum(float(li.get("calculated_amount") or li.get("amount") or 0) for li in items
                      if li.get("source") == "statutory" and (li.get("type") or "") == "deduction")
        old_add = sum(float(li.get("calculated_amount") or li.get("amount") or 0) for li in items
                      if li.get("source") == "statutory"
                      and ((li.get("type") == "allowance")
                           or (li.get("type") == EMPLOYER_TYPE and (li.get("mode") or "employer_cost") == "add_to_pay")))
        kept = [li for li in items if li.get("source") != "statutory"]
        gross = float(ps.get("gross_salary") or 0)
        stat = apply_statutory_lines(compliance_cache[loc], sal, gross, period=ps.get("period"))
        deductions = round(float(ps.get("deductions") or 0) - old_ded + stat["employee_deductions"], 2)
        allowances = round(float(ps.get("allowances") or 0) - old_add + stat["pay_additions"], 2)
        update = {
            "line_items": kept + stat["items"],
            "deductions": deductions,
            "allowances": allowances,
            "net_salary": round(gross + allowances - deductions, 2),
            "employer_contributions": stat["employer_cost"],
            "statutory_withheld": stat["withheld_liability"],
            "total_cost": round(gross + allowances + stat["employer_cost"], 2),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "updated_by": current_user["id"],
        }
        if (round(float(ps.get("employer_contributions") or 0), 2) == update["employer_contributions"]
                and round(float(ps.get("deductions") or 0), 2) == deductions
                and round(float(ps.get("allowances") or 0), 2) == allowances):
            unchanged += 1
            continue
        await db.hr_payslips.update_one({"id": ps["id"]}, {"$set": update})
        changed += 1
    await _audit(current_user["id"], "update", "payslips", data.get("period") or "all-drafts",
                 {"recomputed": changed})
    return {"drafts": len(drafts), "updated": changed, "unchanged": unchanged}


@router.put("/payslips/{payslip_id}")
async def update_payslip(payslip_id: str, data: dict, current_user: dict = Depends(require_director)):
    """Update a payslip. Director+ can edit any field (gross, allowances, deductions,
    line_items, notes, status). Every change is recorded to `edit_history` (audit trail).

    When status transitions to 'paid', the system aggregates the payment into a SINGLE
    daily payroll expense line for the location (no individual staff names exposed)."""
    existing = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Payslip not found")
    allowed = {"status", "notes", "approved_by", "paid_at", "paid_by",
               "gross_salary", "allowances", "deductions", "net_salary",
               "line_items", "currency", "period",
               "paid_from_account_id", "payroll_location_id"}
    update = {k: v for k, v in data.items() if k in allowed}
    # If line_items provided, recompute allowances/deductions/net from them
    if "line_items" in update and isinstance(update["line_items"], list):
        total_allw = 0.0
        total_ded = 0.0
        for li in update["line_items"]:
            amt = float(li.get("calculated_amount", li.get("amount", 0)) or 0)
            t = (li.get("type") or "").lower()
            if t == "deduction":
                total_ded += amt
            elif t == EMPLOYER_TYPE:
                # Employer money only touches take-home when it is paid out
                # with the salary; otherwise it is employer cost, not pay.
                if (li.get("mode") or "employer_cost") == "add_to_pay":
                    total_allw += amt
            elif t in ("allowance", "addition", "bonus", "reimbursement"):
                total_allw += amt
        update["allowances"] = round(total_allw, 2)
        update["deductions"] = round(total_ded, 2)
        gross = float(update.get("gross_salary", existing.get("gross_salary", 0)) or 0)
        update["net_salary"] = round(gross + total_allw - total_ded, 2)
        update.update(employer_totals(update["line_items"]))
        update["total_cost"] = round(gross + total_allw + update["employer_contributions"], 2)
    elif any(k in update for k in ("gross_salary", "allowances", "deductions")):
        gross = float(update.get("gross_salary", existing.get("gross_salary", 0)) or 0)
        allw = float(update.get("allowances", existing.get("allowances", 0)) or 0)
        ded = float(update.get("deductions", existing.get("deductions", 0)) or 0)
        update["net_salary"] = round(gross + allw - ded, 2)
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    update["updated_by"] = current_user["id"]
    update["updated_by_name"] = current_user.get("name", "")
    if data.get("status") == "approved" and existing.get("status") != "approved":
        update["approved_by"] = current_user["id"]
        update["approved_at"] = datetime.now(timezone.utc).isoformat()
    # iter382 — second signature. Each approval is one person; the same person
    # clicking twice is not two approvals.
    if data.get("status") == "approved":
        approvals = list(existing.get("approvals") or [])
        if not any(a.get("user_id") == current_user["id"] for a in approvals):
            approvals.append({
                "user_id": current_user["id"],
                "name": current_user.get("name", ""),
                "role": current_user.get("role", ""),
                "at": datetime.now(timezone.utc).isoformat(),
            })
        update["approvals"] = approvals
        if len(approvals) >= 2:
            update["second_approved_by"] = approvals[1]["user_id"]
            update["second_approved_by_name"] = approvals[1].get("name", "")
            update["second_approved_at"] = approvals[1]["at"]
    if data.get("status") == "paid" and existing.get("status") != "paid":
        await _require_dual_approval(existing)
        update["paid_by"] = current_user["id"]
        update["paid_by_name"] = current_user.get("name", "")
        update["paid_at"] = datetime.now(timezone.utc).isoformat()
        # Aggregate into a daily payroll expense for the location (no staff names)
        await _aggregate_payroll_expense({**existing, **update}, current_user)
    elif existing.get("status") == "paid" and any(k in update for k in ("paid_from_account_id", "payroll_location_id", "net_salary", "gross_salary", "allowances", "deductions")):
        # Already-paid payslip is being edited — re-aggregate so the ledger
        # reflects the new totals or the new account/location tagging.
        await _aggregate_payroll_expense({**existing, **update}, current_user)
    # Build diff-based audit entry
    diff = {k: {"old": existing.get(k), "new": v} for k, v in update.items() if existing.get(k) != v and k not in ("updated_at", "updated_by", "updated_by_name")}
    audit_entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "by": current_user["id"],
        "by_name": current_user.get("name", ""),
        "changes": diff,
        "reason": (data.get("reason") or "")[:200],
    }
    await db.hr_payslips.update_one(
        {"id": payslip_id},
        {"$set": update, "$push": {"edit_history": audit_entry}},
    )
    await _audit(current_user["id"], "update", "payslip", payslip_id, {"changes": list(diff.keys())})
    fresh = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0})
    if data.get("status") == "paid" and existing.get("status") != "paid":
        await _email_payslip(fresh)
        fresh = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0})
    return fresh


async def _require_dual_approval(payslip: dict) -> None:
    """Two different people must sign off before money moves (iter382).

    Switchable per campus (`hr_settings.dual_approval`), on by default — a
    single person being able to raise and pay a payslip is the classic payroll
    fraud hole.
    """
    loc = payslip.get("payroll_location_id") or payslip.get("location_id") or ""
    settings = await db.hr_settings.find_one({"location_id": loc}, {"_id": 0, "dual_approval": 1}) or {}
    if settings.get("dual_approval") is False:
        return
    approvals = payslip.get("approvals") or []
    if payslip.get("approved_by") and not approvals:
        # Payslips approved before iter382 carry one signature in the old field.
        approvals = [{"user_id": payslip["approved_by"]}]
    if len({a.get("user_id") for a in approvals if a.get("user_id")}) >= 2:
        return
    who = ", ".join(a.get("name") or "someone" for a in approvals) or "nobody yet"
    raise HTTPException(
        status_code=400,
        detail=(f"This payslip needs a second approval before it can be paid "
                f"(approved so far by: {who}). Have another manager press Approve, "
                "or switch off dual approval in HR → Settings."),
    )


async def _email_payslip(payslip: dict) -> None:
    """Email the staff member their payslip PDF once it is paid (iter382).

    Controlled per campus by `hr_settings.email_payslips` (on by default).
    Never raises — a mail failure must not undo a payment.
    """
    pid = payslip.get("id")
    loc = payslip.get("payroll_location_id") or payslip.get("location_id") or ""
    settings = await db.hr_settings.find_one({"location_id": loc}, {"_id": 0, "email_payslips": 1}) or {}
    if settings.get("email_payslips") is False:
        return
    staff = await db.users.find_one({"id": payslip.get("staff_id")}, {"_id": 0, "email": 1, "name": 1}) or {}
    email = (staff.get("email") or "").strip()
    if not email:
        await db.hr_payslips.update_one({"id": pid}, {"$set": {"payslip_email_error": "Staff member has no email address"}})
        return
    try:
        from email_helpers import send_notification_email
        pdf = await _generate_payslip_pdf_bytes(pid)
        period = payslip.get("period") or ""
        body = (
            f"<p>Hi {staff.get('name') or ''},</p>"
            f"<p>Your payslip for <strong>{period}</strong> has been paid. "
            f"Net pay: <strong>{payslip.get('currency') or 'UGX'} "
            f"{float(payslip.get('net_salary') or 0):,.2f}</strong>.</p>"
            "<p>The full payslip is attached as a PDF.</p>"
        )
        ok = await send_notification_email(
            email, f"Payslip — {period}", body,
            attachments=[{"filename": f"payslip-{period}.pdf", "content": pdf,
                          "content_type": "application/pdf"}],
        )
        await db.hr_payslips.update_one({"id": pid}, {"$set": {
            "payslip_emailed_at": datetime.now(timezone.utc).isoformat() if ok else None,
            "payslip_email_error": "" if ok else "Email was not accepted — check Settings → Email (provider, sender address and credentials)",
        }})
    except Exception as ex:
        logger.error(f"payslip email failed for {pid}: {ex}")
        await db.hr_payslips.update_one({"id": pid}, {"$set": {"payslip_email_error": str(ex)[:200]}})


async def _aggregate_payroll_expense(payslip: dict, current_user: dict) -> Optional[str]:
    """Post the payslip to the ledger (Dr Salaries & Wages / Cr Bank),
    idempotent by payslip id.

    Returns None on success and a plain-English reason when it could NOT post.
    The reason is stamped on the payslip (`finance_post_error`) and handed back
    to the caller — a payslip must never read "paid" while the ledger silently
    has nothing in it.
    """
    from routers.finance.postings import post_payroll_payslip, LedgerSetupError
    pid = payslip.get("id")
    try:
        je = await post_payroll_payslip(payslip, current_user)
    except LedgerSetupError as ex:
        reason = str(ex)
    except Exception as ex:
        logger.error(f"[finance] payroll JE post failed for {pid}: {ex}")
        reason = f"Could not post to the ledger: {ex}"
    else:
        if je is None:
            reason = "Net pay is zero — nothing to post"
        else:
            await db.hr_payslips.update_one({"id": pid}, {
                "$set": {"finance_posted": True, "finance_je_id": je.get("id")},
                "$unset": {"finance_post_error": ""},
            })
            return None
    await db.hr_payslips.update_one({"id": pid}, {"$set": {
        "finance_posted": False, "finance_post_error": reason[:300],
    }})
    logger.warning(f"[finance] payslip {pid} not posted: {reason}")
    return reason


@router.get("/payslips/unposted")
async def unposted_payslips(current_user: dict = Depends(require_director)):
    """Paid payslips with nothing in the ledger — what the HR banner reads."""
    scope = await get_campus_filter(current_user)
    q = {"status": "paid", **(scope or {})}
    rows = await db.hr_payslips.find(q, {
        "_id": 0, "id": 1, "staff_name": 1, "period": 1, "net_salary": 1, "currency": 1,
        "paid_at": 1, "finance_post_error": 1, "location_id": 1, "payroll_location_id": 1,
    }).sort("paid_at", -1).to_list(500)
    out = []
    for p in rows:
        je = await db.finance_journal_entries.find_one(
            {"idempotency_key": f"payslip:{p['id']}", "voided": {"$ne": True}}, {"_id": 0, "id": 1})
        if je:
            continue
        out.append({**p, "reason": p.get("finance_post_error") or "Never posted to the ledger"})
    return {"payslips": out, "count": len(out),
            "total": round(sum(float(p.get("net_salary") or 0) for p in out), 2)}


@router.get("/payroll/posting-report")
async def payroll_posting_report(
    limit_periods: int = Query(12, le=60),
    current_user: dict = Depends(require_director),
):
    """Each payday's net total next to what actually reached the ledger.

    Any difference is a real gap — a paid payslip whose journal entry never
    posted (or was deleted) — so it is listed by name rather than netted away.
    """
    scope = await get_campus_filter(current_user)
    rows = await db.hr_payslips.find({"status": "paid", **(scope or {})}, {
        "_id": 0, "id": 1, "staff_name": 1, "period": 1, "net_salary": 1,
        "currency": 1, "paid_at": 1, "finance_post_error": 1,
    }).to_list(5000)

    periods: dict = {}
    for p in rows:
        key = p.get("period") or "Unknown period"
        b = periods.setdefault(key, {
            "period": key, "staff_count": 0, "paid_total": 0.0,
            "posted_total": 0.0, "unposted": [], "currency": p.get("currency") or "UGX",
            "last_paid_at": None,
        })
        net = float(p.get("net_salary") or 0)
        b["staff_count"] += 1
        b["paid_total"] += net
        if p.get("paid_at") and (not b["last_paid_at"] or p["paid_at"] > b["last_paid_at"]):
            b["last_paid_at"] = p["paid_at"]
        je = await db.finance_journal_entries.find_one(
            {"idempotency_key": f"payslip:{p['id']}"}, {"_id": 0, "id": 1, "total": 1, "lines": 1})
        if je:
            # iter382 — the payroll JE now also carries withheld tax and
            # employer contributions, so its TOTAL is bigger than take-home.
            # Compare like with like: the cash actually paid out is the "Net
            # pay" credit line. Older two-line entries fall back to the total.
            net_line = sum(float(l.get("credit") or 0) for l in (je.get("lines") or [])
                           if (l.get("memo") or "") == "Net pay")
            b["posted_total"] += net_line or float(je.get("total") or 0)
        else:
            b["unposted"].append({
                "payslip_id": p["id"], "staff_name": p.get("staff_name"), "net_salary": net,
                "reason": p.get("finance_post_error") or "No journal entry in the ledger",
            })

    out = []
    for b in periods.values():
        b["paid_total"] = round(b["paid_total"], 2)
        b["posted_total"] = round(b["posted_total"], 2)
        b["gap"] = round(b["paid_total"] - b["posted_total"], 2)
        b["balanced"] = abs(b["gap"]) < 0.01
        out.append(b)
    out.sort(key=lambda x: x.get("last_paid_at") or x["period"], reverse=True)
    out = out[:limit_periods]
    return {
        "periods": out,
        "totals": {
            "paid": round(sum(b["paid_total"] for b in out), 2),
            "posted": round(sum(b["posted_total"] for b in out), 2),
            "gap": round(sum(b["gap"] for b in out), 2),
            "unposted_count": sum(len(b["unposted"]) for b in out),
        },
    }


@router.post("/payslips/post-to-finance")
async def post_payslips_to_finance(data: dict = None, current_user: dict = Depends(require_director)):
    """Post every paid payslip that never reached the ledger. Idempotent —
    anything already posted is skipped by the JE idempotency key.
    Body (optional): {payslip_ids: [...]}"""
    data = data or {}
    ids = data.get("payslip_ids") or []
    if ids:
        rows = await db.hr_payslips.find({"id": {"$in": ids}, "status": "paid"}, {"_id": 0}).to_list(500)
    else:
        scope = await get_campus_filter(current_user)
        rows = await db.hr_payslips.find({"status": "paid", **(scope or {})}, {"_id": 0}).to_list(500)
    posted, failed = 0, []
    for p in rows:
        existing = await db.finance_journal_entries.find_one(
            {"idempotency_key": f"payslip:{p['id']}", "voided": {"$ne": True}}, {"_id": 0, "id": 1})
        if existing:
            continue
        reason = await _aggregate_payroll_expense(p, current_user)
        if reason:
            failed.append({"payslip_id": p["id"], "staff_name": p.get("staff_name"), "reason": reason})
        else:
            posted += 1
    await _audit(current_user["id"], "post-to-finance", "hr_payslips", f"{posted} payslips",
                 {"posted": posted, "failed": len(failed)})
    return {"posted": posted, "failed": failed}


# ========== PAYROLL LEDGER REPAIR (iter219) ==========
# One-click backfill for HR processes that never made it to the ledger.
# Two categories of missing/broken postings this fixes:
#   (A) Payroll aggregate expense docs exist but have NO active journal
#       entry (or their JE was reversed and never re-posted).  This is the
#       pre-iter210b payslip → these payslips WERE aggregated at Finance
#       level but never hit Accounting.
#   (B) Paid payslips whose (location, paid_at date) has NO aggregate
#       expense doc at all — the pre-fix code path skipped aggregation
#       entirely.  These are reconstructed as fresh daily aggregates.
#   (C) JEs that WERE posted but landed in a SALES journal are handed off
#       to the existing `/financial/repair-wrong-journal` migrator.

@router.post("/repair-payslip-journals")
async def repair_payslip_journals(data: dict = None, current_user: dict = Depends(require_admin)):
    """One-click repair for payroll postings missing from Accounting.

    Body (all optional): {
      apply: bool = false            → default is dry-run preview
      include_wrong_journal: true    → also delegate to /financial/repair-wrong-journal
    }
    Idempotent; safe to run multiple times.
    """
    data = data or {}
    apply = bool(data.get("apply"))
    include_wrong_journal = bool(data.get("include_wrong_journal", True))
    from routers.financial import _post_to_accounting

    # ── Pass A: existing payroll expenses missing an active JE ───────────
    pass_a_fixes: list = []
    async for exp in db.expenses.find({"source": "hr_payroll_aggregate"}, {"_id": 0}):
        active_je = await db.accounting_entries.find_one(
            {"auto_generated_from": "payroll", "source_id": exp["id"], "is_reversed": {"$ne": True}, "status": "posted"},
            {"_id": 0, "id": 1},
        )
        if active_je:
            continue
        pass_a_fixes.append({
            "expense_id": exp["id"],
            "location_id": exp.get("location_id"),
            "amount": exp.get("amount"),
            "period": exp.get("payroll_period"),
            "staff_count": exp.get("payroll_count"),
            "action": "post_missing_je",
        })
        if apply:
            try:
                await _post_to_accounting("payroll", exp, current_user)
                # Verify the JE was actually created (may be silently skipped if
                # the location has no Wages/Salaries or Cash account in its CoA).
                je_check = await db.accounting_entries.find_one(
                    {"auto_generated_from": "payroll", "source_id": exp["id"],
                     "is_reversed": {"$ne": True}, "status": "posted"},
                    {"_id": 0, "id": 1},
                )
                if not je_check:
                    pass_a_fixes[-1]["skipped"] = "no_wages_or_cash_account_in_chart_of_accounts"
            except Exception as ex:
                logger.error(f"Repair pass-A post failed for {exp['id']}: {ex}")
                pass_a_fixes[-1]["error"] = str(ex)[:200]

    # ── Pass B: paid payslips with no aggregate at all ───────────────────
    # Group paid payslips by (payroll_location_id | location_id, paid_at date).
    # For each group, check if a payroll_{loc}_{date} expense exists; if not,
    # reconstruct it and post the JE.
    pass_b_fixes: list = []
    paid_payslips = await db.hr_payslips.find(
        {"status": "paid"},
        {"_id": 0, "id": 1, "staff_id": 1, "period": 1, "net_salary": 1, "currency": 1,
         "paid_at": 1, "paid_from_account_id": 1, "payroll_location_id": 1, "location_id": 1},
    ).to_list(50000)
    # Group into (loc, date)
    groups: dict = {}
    for p in paid_payslips:
        loc_id = p.get("payroll_location_id") or p.get("location_id")
        if not loc_id:
            continue
        paid_at = (p.get("paid_at") or "")[:10]
        if not paid_at:
            continue
        key = (loc_id, paid_at)
        g = groups.setdefault(key, {
            "loc_id": loc_id, "paid_at": paid_at, "count": 0, "total": 0.0,
            "currency": p.get("currency") or "UGX", "period": p.get("period", ""),
            "paid_from": p.get("paid_from_account_id"), "payslip_ids": [],
        })
        g["count"] += 1
        g["total"] += float(p.get("net_salary") or 0)
        g["payslip_ids"].append(p["id"])
        # Prefer any explicit paid_from_account_id from the group
        if not g["paid_from"] and p.get("paid_from_account_id"):
            g["paid_from"] = p["paid_from_account_id"]

    for (loc_id, paid_at), g in groups.items():
        expense_id = f"payroll_{loc_id}_{paid_at}"
        existing_exp = await db.expenses.find_one({"id": expense_id}, {"_id": 0})
        if existing_exp:
            continue  # Pass A already covers it if the JE is missing
        pass_b_fixes.append({
            "expense_id": expense_id,
            "location_id": loc_id,
            "paid_at": paid_at,
            "period": g["period"],
            "staff_count": g["count"],
            "amount": round(g["total"], 2),
            "payslip_ids": g["payslip_ids"],
            "action": "reconstruct_expense_and_je",
        })
        if apply:
            # Determine paid_from — fall back to the store's default if not set
            paid_from = g["paid_from"]
            if not paid_from:
                store_setting = await db.store_settings.find_one(
                    {"location_id": loc_id}, {"_id": 0, "default_cash_account_id": 1}
                ) or {}
                paid_from = store_setting.get("default_cash_account_id") or ""
            expense_doc = {
                "id": expense_id,
                "title": "Payroll (Wages & Salaries)",
                "amount": round(g["total"], 2),
                "currency": g["currency"],
                "category": "Wages & Salaries",
                "department": "HR",
                "budget_category": "Wages & Salaries",
                "date": paid_at,
                "notes": f"Payroll for {g['count']} staff, period {g['period']} (retroactive repair)",
                "location_id": loc_id,
                "paid_from_account_id": paid_from,
                "status": "approved",
                "source": "hr_payroll_aggregate",
                "payroll_count": g["count"],
                "payroll_period": g["period"],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "created_by": current_user["id"],
                "retroactive_repair": True,
                "repaired_at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                await db.expenses.insert_one(expense_doc)
                await _post_to_accounting("payroll", expense_doc, current_user)
                je_check = await db.accounting_entries.find_one(
                    {"auto_generated_from": "payroll", "source_id": expense_id,
                     "is_reversed": {"$ne": True}, "status": "posted"},
                    {"_id": 0, "id": 1},
                )
                if not je_check:
                    pass_b_fixes[-1]["skipped"] = "no_wages_or_cash_account_in_chart_of_accounts"
            except Exception as ex:
                logger.error(f"Repair pass-B failed for {expense_id}: {ex}")
                pass_b_fixes[-1]["error"] = str(ex)[:200]

    # ── Pass C: delegate to existing wrong-journal repair for payroll ────
    pass_c_result = None
    if include_wrong_journal:
        if apply:
            from routers.financial import repair_wrong_journal
            pass_c_result = await repair_wrong_journal(current_user)
        else:
            # Dry-run — just count the eligible entries
            sales_journal_ids = [j["id"] async for j in db.accounting_journals.find(
                {"kind": "sales"}, {"_id": 0, "id": 1}
            )]
            eligible = 0
            if sales_journal_ids:
                eligible = await db.accounting_entries.count_documents({
                    "journal_id": {"$in": sales_journal_ids},
                    "auto_generated_from": "payroll",
                })
            pass_c_result = {"scanned": eligible, "message": "would re-tag payroll JEs from sales to GL"}

    if apply:
        await _audit(current_user["id"], "repair", "payslip_journals", None, {
            "pass_a": len(pass_a_fixes),
            "pass_b": len(pass_b_fixes),
            "pass_c": pass_c_result,
        })
        logger.warning(
            f"HR PAYSLIP JOURNAL REPAIR by {current_user.get('email','?')} — "
            f"pass_a={len(pass_a_fixes)} pass_b={len(pass_b_fixes)} pass_c={pass_c_result}"
        )

    # Diagnostics — total state summary so the operator can compare
    # (aggregate expense total) vs (posted JE debit total) vs (paid payslip total).
    total_paid_payslips = await db.hr_payslips.count_documents({"status": "paid"})
    payslip_sum_agg = await db.hr_payslips.aggregate([
        {"$match": {"status": "paid"}},
        {"$group": {"_id": None, "total": {"$sum": "$net_salary"}}},
    ]).to_list(1)
    total_paid_sum = float((payslip_sum_agg or [{}])[0].get("total") or 0)
    total_aggregate_expenses = await db.expenses.count_documents({"source": "hr_payroll_aggregate"})
    expense_sum_agg = await db.expenses.aggregate([
        {"$match": {"source": "hr_payroll_aggregate"}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}},
    ]).to_list(1)
    total_expense_sum = float((expense_sum_agg or [{}])[0].get("total") or 0)
    total_active_jes = await db.accounting_entries.count_documents({
        "auto_generated_from": "payroll",
        "is_reversed": {"$ne": True},
        "status": "posted",
    })
    je_sum_agg = await db.accounting_entries.aggregate([
        {"$match": {"auto_generated_from": "payroll", "is_reversed": {"$ne": True}, "status": "posted"}},
        {"$group": {"_id": None, "total": {"$sum": "$total_debit"}}},
    ]).to_list(1)
    total_je_sum = float((je_sum_agg or [{}])[0].get("total") or 0)

    return {
        "dry_run": not apply,
        "pass_a_missing_je": {
            "count": len(pass_a_fixes),
            "sample": pass_a_fixes[:10],
            "total_amount": round(sum(f.get("amount") or 0 for f in pass_a_fixes), 2),
            "skipped_no_accounts": sum(1 for f in pass_a_fixes if f.get("skipped") == "no_wages_or_cash_account_in_chart_of_accounts"),
        },
        "pass_b_reconstruct": {
            "count": len(pass_b_fixes),
            "sample": pass_b_fixes[:10],
            "total_amount": round(sum(f.get("amount") or 0 for f in pass_b_fixes), 2),
            "skipped_no_accounts": sum(1 for f in pass_b_fixes if f.get("skipped") == "no_wages_or_cash_account_in_chart_of_accounts"),
        },
        "pass_c_wrong_journal": pass_c_result,
        "locations_missing_accounts": sorted(list({
            f.get("location_id") for f in (pass_a_fixes + pass_b_fixes)
            if f.get("skipped") == "no_wages_or_cash_account_in_chart_of_accounts" and f.get("location_id")
        })),
        "diagnostics": {
            "paid_payslips": total_paid_payslips,
            "paid_payslips_total_ugx": round(total_paid_sum, 2),
            "aggregate_expenses": total_aggregate_expenses,
            "aggregate_expenses_total_ugx": round(total_expense_sum, 2),
            "active_payroll_jes": total_active_jes,
            "active_payroll_jes_total_ugx": round(total_je_sum, 2),
            "in_sync": abs(total_expense_sum - total_je_sum) < 0.01 and total_aggregate_expenses > 0,
        },
        "message": (
            "Dry-run — POST again with {\"apply\": true} to persist changes."
            if not apply else
            "Applied.  Trial Balance & Chart-Account balances should now reflect all paid payslips."
        ),
    }


# ========== DANGER ZONE: HR MODULE RESET (iter225) ==========
# Admin-only nuclear button to wipe HR data. Two axes:
#   scope       = 'payslips' | 'all'
#   campus_scope= 'active'   | 'all'    (all requires system_admin)
#   ledger      = 'reverse'  | 'delete' (how to unwind payroll postings)
#
# Reverse: creates offsetting JEs (auditable, keeps ledger history)
# Delete : hard-removes the payroll expense + JE (no trail)
#
# Requires body { confirm: 'RESET-HR' } to actually apply. Otherwise dry-run.

HR_ALL_COLLECTIONS = [
    "hr_payslips",
    "hr_salaries",
    "hr_salary_history",
    "hr_contracts",
    "hr_contract_templates",
    "hr_doc_requests",
    "hr_timesheets",
    "hr_time_off",
    "hr_leave_requests",
    "hr_reimbursements",
    "hr_attendance",
]


@router.delete("/reset")
async def reset_hr_module(
    scope: str = "payslips",
    campus_scope: str = "active",
    ledger: str = "reverse",
    confirm: str = "",
    current_user: dict = Depends(require_admin),
):
    """DANGER: Reset HR data. Admin-only.

    Query params:
      scope        - 'payslips' (default) or 'all'
      campus_scope - 'active' (default) or 'all' (system_admin only)
      ledger       - 'reverse' (default: post offsetting JEs) or 'delete' (hard delete)
      confirm      - must equal 'RESET-HR' to actually delete; otherwise returns a dry-run count.
    """
    if scope not in {"payslips", "all"}:
        raise HTTPException(status_code=400, detail="scope must be 'payslips' or 'all'")
    if campus_scope not in {"active", "all"}:
        raise HTTPException(status_code=400, detail="campus_scope must be 'active' or 'all'")
    if ledger not in {"reverse", "delete"}:
        raise HTTPException(status_code=400, detail="ledger must be 'reverse' or 'delete'")

    # Build campus scope filter
    role = (current_user.get("role") or "").lower()
    if campus_scope == "all":
        if role != "system_admin":
            raise HTTPException(status_code=403, detail="Only system_admin can reset across all campuses")
        loc_filter: dict = {}
        payslips_filter: dict = {}
        loc_ids_for_expenses: list = []  # empty means all
    else:
        active = current_user.get("active_campus_id") or ""
        if not active:
            raise HTTPException(status_code=400, detail="No active campus set")
        loc_filter = {"location_id": active}
        # iter-hr-reset-fix: payslips can be stamped with either `location_id`
        # (draft, from salary record) or `payroll_location_id` (once paid, set
        # by pay-batch). The old reset only checked `location_id`, so any
        # payslip that was paid against a different payroll location was
        # invisible to the reset preview + delete. Match either field now.
        payslips_filter = {"$or": [
            {"location_id": active},
            {"payroll_location_id": active},
        ]}
        loc_ids_for_expenses = [active]

    apply_changes = (confirm or "").strip() == "RESET-HR"

    def _filter_for(coll_name: str) -> dict:
        return payslips_filter if coll_name == "hr_payslips" else loc_filter

    # ── Preview: count what would be affected ────────────────────────────
    counts: dict = {}
    if scope == "payslips":
        counts["hr_payslips"] = await db.hr_payslips.count_documents(payslips_filter)
    else:
        for coll in HR_ALL_COLLECTIONS:
            try:
                counts[coll] = await db[coll].count_documents(_filter_for(coll))
            except Exception:
                counts[coll] = 0

    # Payroll aggregate expenses & JEs affected
    exp_query: dict = {"source": "hr_payroll_aggregate"}
    if loc_ids_for_expenses:
        exp_query["location_id"] = {"$in": loc_ids_for_expenses}
    payroll_expenses = await db.expenses.count_documents(exp_query)
    # Related JEs — find by source_id in matching expenses
    exp_ids = [e["id"] async for e in db.expenses.find(exp_query, {"_id": 0, "id": 1})]
    je_query: dict = {"auto_generated_from": "payroll", "source_id": {"$in": exp_ids}, "is_reversed": {"$ne": True}} if exp_ids else {"_no_match": True}
    payroll_jes = await db.accounting_entries.count_documents(je_query) if exp_ids else 0

    counts["payroll_expenses"] = payroll_expenses
    counts["payroll_journal_entries"] = payroll_jes

    if not apply_changes:
        return {
            "dry_run": True,
            "scope": scope,
            "campus_scope": campus_scope,
            "ledger": ledger,
            "counts": counts,
            "message": "Preview only. To apply, POST/DELETE again with confirm=RESET-HR",
        }

    # ── APPLY ────────────────────────────────────────────────────────────
    result: dict = {
        "dry_run": False,
        "scope": scope,
        "campus_scope": campus_scope,
        "ledger": ledger,
        "deleted": {},
        "ledger_unwound": {"reversed_jes": 0, "deleted_jes": 0, "deleted_expenses": 0},
    }

    # 1) Unwind payroll ledger postings first (so we can still find them)
    if exp_ids:
        if ledger == "reverse":
            try:
                from routers.financial import _reverse_auto_posted_je
                for eid in exp_ids:
                    try:
                        await _reverse_auto_posted_je("payroll", eid, current_user)
                        result["ledger_unwound"]["reversed_jes"] += 1
                    except Exception as ex:
                        logger.warning(f"Reverse JE failed for expense {eid}: {ex}")
            except Exception as ex:
                logger.error(f"Ledger reverse import failed: {ex}")
        else:  # delete
            del_jes = await db.accounting_entries.delete_many({
                "auto_generated_from": "payroll",
                "source_id": {"$in": exp_ids},
            })
            result["ledger_unwound"]["deleted_jes"] = del_jes.deleted_count

        # Delete or archive the payroll expenses themselves
        # Route through recycle bin for auditability
        async for exp in db.expenses.find(exp_query, {"_id": 0}):
            exp["_deleted_from"] = "expenses"
            exp["deleted_at"] = datetime.now(timezone.utc).isoformat()
            exp["deleted_by"] = current_user["id"]
            exp["_hr_reset"] = True
            try:
                await db.deleted_items.insert_one(exp)
            except Exception:
                pass
        del_exp = await db.expenses.delete_many(exp_query)
        result["ledger_unwound"]["deleted_expenses"] = del_exp.deleted_count

    # 2) Delete HR collection docs (payslips only, or everything)
    collections_to_wipe = ["hr_payslips"] if scope == "payslips" else HR_ALL_COLLECTIONS
    for coll in collections_to_wipe:
        try:
            filt = _filter_for(coll)
            # Recycle bin dump before delete so admins can recover if needed
            async for doc in db[coll].find(filt, {"_id": 0}):
                doc["_deleted_from"] = coll
                doc["deleted_at"] = datetime.now(timezone.utc).isoformat()
                doc["deleted_by"] = current_user["id"]
                doc["_hr_reset"] = True
                try:
                    await db.deleted_items.insert_one(doc)
                except Exception:
                    pass
            r = await db[coll].delete_many(filt)
            result["deleted"][coll] = r.deleted_count
        except Exception as ex:
            logger.error(f"HR reset failed to wipe {coll}: {ex}")
            result["deleted"][coll] = f"error: {ex}"

    await _audit(
        current_user["id"], "reset", "hr_module", None,
        {"scope": scope, "campus_scope": campus_scope, "ledger": ledger, "result": result["deleted"]},
    )
    logger.warning(
        f"HR MODULE RESET by {current_user.get('email','?')} — scope={scope} "
        f"campus_scope={campus_scope} ledger={ledger} result={result}"
    )
    return result


# ========== CONTRACT TEMPLATES ==========

@router.get("/contracts/templates")
async def list_contract_templates(location_id: Optional[str] = None, current_user: dict = Depends(require_hr)):
    query = {}
    if location_id:
        query["location_id"] = location_id
    return await db.hr_contract_templates.find(query, {"_id": 0}).sort("name", 1).to_list(100)


@router.post("/contracts/templates")
async def create_contract_template(data: dict, current_user: dict = Depends(require_director)):
    doc = {
        "id": f"ct_{uuid.uuid4().hex[:8]}",
        "name": data.get("name", "Employment Contract"),
        "content": data.get("content", ""),  # HTML/Markdown template with {{variables}}
        "location_id": data.get("location_id") or current_user.get("active_campus_id", ""),
        "variables": data.get("variables", ["staff_name", "role", "start_date", "salary", "department"]),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
    }
    await db.hr_contract_templates.insert_one(doc)
    doc.pop("_id", None)
    return doc


@router.put("/contracts/templates/{template_id}")
async def update_contract_template(template_id: str, data: dict, current_user: dict = Depends(require_director)):
    allowed = {"name", "content", "variables"}
    update = {k: v for k, v in data.items() if k in allowed}
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.hr_contract_templates.update_one({"id": template_id}, {"$set": update})
    return await db.hr_contract_templates.find_one({"id": template_id}, {"_id": 0})


@router.delete("/contracts/templates/{template_id}")
async def delete_contract_template(template_id: str, current_user: dict = Depends(require_director)):
    await db.hr_contract_templates.delete_one({"id": template_id})
    return {"message": "Template deleted"}


# ========== ISSUED CONTRACTS ==========

@router.post("/contracts/issue")
async def issue_contract(data: dict, current_user: dict = Depends(require_director)):
    """Issue a contract to a staff member from a template."""
    template_id = data.get("template_id")
    staff_id = data.get("staff_id")
    if not template_id or not staff_id:
        raise HTTPException(status_code=400, detail="template_id and staff_id required")
    template = await db.hr_contract_templates.find_one({"id": template_id}, {"_id": 0})
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    staff = await db.users.find_one({"id": staff_id}, {"_id": 0, "password_hash": 0})
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
    # Replace variables in template content
    content = template.get("content", "")
    replacements = {"staff_name": staff.get("name", ""), "role": staff.get("role", ""), "department": staff.get("department", ""), "email": staff.get("email", ""), "start_date": data.get("start_date", datetime.now(timezone.utc).isoformat()[:10]), "salary": str(data.get("salary", "")), **data.get("custom_vars", {})}
    for k, v in replacements.items():
        content = content.replace(f"{{{{{k}}}}}", str(v))
    doc = {
        "id": f"con_{uuid.uuid4().hex[:8]}",
        "template_id": template_id,
        "template_name": template.get("name", ""),
        "staff_id": staff_id,
        "staff_name": staff.get("name", ""),
        "content": content,
        "location_id": template.get("location_id") or staff.get("location_id", ""),
        "status": "pending_signature",  # pending_signature, signed, expired
        "issued_at": datetime.now(timezone.utc).isoformat(),
        "issued_by": current_user["id"],
    }
    await db.hr_contracts.insert_one(doc)
    doc.pop("_id", None)
    # Send email notification
    try:
        from email_helpers import send_notification_email
        if staff.get("email"):
            await send_notification_email(staff["email"], f"Contract: {template.get('name', 'Employment Contract')}", f"<h2>Contract Issued</h2><p>Hi {staff.get('name', '')},</p><p>A contract has been issued to you. Please review and sign.</p>")
    except Exception as e:
        logger.warning(f"Contract email failed: {e}")
    return doc


@router.get("/contracts")
async def list_contracts(staff_id: Optional[str] = None, current_user: dict = Depends(require_hr)):
    query = {}
    if staff_id:
        query["staff_id"] = staff_id
    campus = await get_campus_filter(current_user)
    if campus:
        query.update(campus)
    return await db.hr_contracts.find(query, {"_id": 0}).sort("issued_at", -1).to_list(200)


# ========== HR DOCUMENT REQUESTS ==========

@router.post("/document-requests")
async def create_hr_doc_request(data: dict, current_user: dict = Depends(require_hr)):
    staff_id = data.get("staff_id")
    doc_types = data.get("doc_types", ["resume", "id_document"])
    if not staff_id:
        raise HTTPException(status_code=400, detail="staff_id required")
    staff = await db.users.find_one({"id": staff_id}, {"_id": 0, "name": 1, "email": 1})
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
    doc = {
        "id": f"hrdoc_{uuid.uuid4().hex[:8]}",
        "staff_id": staff_id,
        "staff_name": staff.get("name", ""),
        "doc_types": doc_types,
        "message": data.get("message", "Please submit the following documents."),
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
    }
    await db.hr_doc_requests.insert_one(doc)
    doc.pop("_id", None)
    try:
        from email_helpers import send_notification_email
        if staff.get("email"):
            docs_list = ", ".join(doc_types)
            await send_notification_email(staff["email"], "Document Request — 58:12 Global", f"<h2>Document Request</h2><p>Hi {staff.get('name', '')},</p><p>Please submit the following documents: <strong>{docs_list}</strong></p><p>{data.get('message', '')}</p>")
    except Exception as e:
        logger.warning(f"HR doc request email failed: {e}")
    return doc


@router.get("/document-requests")
async def list_hr_doc_requests(staff_id: Optional[str] = None, current_user: dict = Depends(require_hr)):
    query = {}
    if staff_id:
        query["staff_id"] = staff_id
    return await db.hr_doc_requests.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)


# ========== SPONSORED/SUPPORTED CHILDREN TRACKING ==========

@router.get("/sponsored-children")
async def get_sponsored_children_stats(location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    query = {"is_sponsored": True}
    if location_id:
        query["location_id"] = location_id
    else:
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    sponsored = await db.children.count_documents(query)
    total = await db.children.count_documents({k: v for k, v in query.items() if k != "is_sponsored"})
    return {"sponsored": sponsored, "total": total, "percentage": round(sponsored / max(total, 1) * 100, 1)}



@router.post("/payslips/auto-generate")
async def auto_generate_payslips(current_user: dict = Depends(require_director)):
    """Auto-generate payslips for all campuses whose next scheduled payday has
    arrived (today or earlier), honouring each campus's `pay_frequency`. Runs
    idempotently — a payslip is only created when one doesn't already exist for
    that (salary_id, period). After each successful campus run, `next_pay_date`
    is advanced to the following payday."""
    today = datetime.now(timezone.utc).date()
    generated_total = 0
    fired = []
    campuses = await db.hr_settings.find({"hr_enabled": True}, {"_id": 0}).to_list(50)
    for campus_settings in campuses:
        loc_id = campus_settings.get("location_id", "")
        freq = campus_settings.get("pay_frequency") or "monthly"
        anchor = campus_settings.get("next_pay_date") or ""
        if not anchor and campus_settings.get("pay_day"):
            try:
                anchor = today.replace(day=int(campus_settings["pay_day"])).isoformat()
            except Exception:
                anchor = ""
        try:
            anchor_date = dt_date.fromisoformat(anchor) if anchor else None
        except Exception:
            anchor_date = None
        if anchor_date is None or anchor_date > today:
            continue
        # Process every payday from the anchor forward up to today so a missed
        # cron day still catches up.
        cursor = anchor_date
        payday_weekday = campus_settings.get("payday_weekday")
        while cursor <= today:
            period = _period_label(freq, cursor, _cycle_anchor_iso(campus_settings))
            res = await _generate_payslips_for(period, loc_id, current_user)
            generated_total += res["generated"]
            fired.append({"location_id": loc_id, "period": period, "date": cursor.isoformat(), "count": res["generated"]})
            cursor = _next_payday_after(freq, cursor, payday_weekday=payday_weekday)
        # Store the first payday that is strictly in the future.
        await db.hr_settings.update_one(
            {"location_id": loc_id},
            {"$set": {"next_pay_date": cursor.isoformat()}},
        )
    return {"message": f"Auto-generated {generated_total} payslips", "count": generated_total, "fired": fired}


# ========== LEAVE / TIME-OFF MANAGEMENT (Odoo-style) ==========

# Default leave types per campus (can be overridden in hr_settings)
DEFAULT_LEAVE_TYPES = [
    {"id": "annual", "name": "Annual Leave", "default_days": 21, "paid": True, "color": "#3b82f6"},
    {"id": "sick", "name": "Sick Leave", "default_days": 10, "paid": True, "color": "#f97316"},
    {"id": "unpaid", "name": "Unpaid Leave", "default_days": 0, "paid": False, "color": "#6b7280"},
    {"id": "maternity", "name": "Maternity Leave", "default_days": 60, "paid": True, "color": "#ec4899"},
    {"id": "paternity", "name": "Paternity Leave", "default_days": 7, "paid": True, "color": "#0ea5e9"},
    {"id": "bereavement", "name": "Bereavement", "default_days": 5, "paid": True, "color": "#6366f1"},
]


def _count_business_days(start_iso: str, end_iso: str) -> int:
    """Count business days (Mon-Fri) between two YYYY-MM-DD dates inclusive."""
    # dt_date / td are already imported at module level
    try:
        sd = dt_date.fromisoformat(start_iso[:10])
        ed = dt_date.fromisoformat(end_iso[:10])
    except Exception:
        return 0
    if ed < sd:
        return 0
    n = 0
    d = sd
    while d <= ed:
        if d.weekday() < 5:  # 0..4 = Mon..Fri
            n += 1
        d += td(days=1)
    return n


@router.get("/leave/types")
async def list_leave_types(location_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Return leave types (campus-overridable). Falls back to defaults.
    Open to any authenticated user so staff on the portal can see the list
    when filing their own request — HR-only used to be too tight."""
    loc = location_id or current_user.get("active_campus_id") or current_user.get("location_id")
    settings = await db.hr_settings.find_one({"location_id": loc}, {"_id": 0, "leave_types": 1}) if loc else None
    if settings and settings.get("leave_types"):
        return settings["leave_types"]
    return DEFAULT_LEAVE_TYPES


@router.put("/leave/types")
async def set_leave_types(data: dict, current_user: dict = Depends(require_director)):
    """Set leave types for a campus. Body: { location_id, leave_types: [...] }"""
    loc = data.get("location_id") or current_user.get("active_campus_id")
    if not loc:
        raise HTTPException(status_code=400, detail="location_id required")
    await db.hr_settings.update_one(
        {"location_id": loc},
        {"$set": {"leave_types": data.get("leave_types") or []}},
        upsert=True,
    )
    return {"updated": True}


@router.get("/leave/balance")
async def leave_balance(staff_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Get leave balance for a staff member.
    - Without staff_id: returns the current user's balance.
    - With staff_id: HR/director access required."""
    target_id = staff_id or current_user["id"]
    if staff_id and target_id != current_user["id"]:
        if not _require_hr_access(current_user):
            raise HTTPException(status_code=403, detail="HR access required to view other users' balances")
    user = await db.users.find_one({"id": target_id}, {"_id": 0, "id": 1, "name": 1, "location_id": 1})
    if not user:
        raise HTTPException(status_code=404, detail="Staff not found")
    types = await list_leave_types(location_id=user.get("location_id"), current_user=current_user)
    # Aggregate approved leave usage in the current calendar year
    year = datetime.now(timezone.utc).year
    year_start = f"{year}-01-01"
    year_end = f"{year}-12-31"
    used_by_type = {}
    async for lr in db.hr_leave_requests.find({
        "staff_id": target_id,
        "status": "approved",
        "start_date": {"$lte": year_end},
        "end_date": {"$gte": year_start},
    }, {"_id": 0}):
        used_by_type[lr.get("leave_type")] = used_by_type.get(lr.get("leave_type"), 0) + (lr.get("days") or 0)
    # Per-user allocation override stored on the user record
    user_allocations = (await db.users.find_one({"id": target_id}, {"_id": 0, "leave_allocations": 1})) or {}
    overrides = user_allocations.get("leave_allocations") or {}
    return {
        "staff_id": target_id,
        "staff_name": user.get("name"),
        "year": year,
        "balances": [
            {
                "type": t["id"],
                "name": t["name"],
                "allocated": int(overrides.get(t["id"], t.get("default_days") or 0)),
                "used": int(used_by_type.get(t["id"], 0)),
                "remaining": int(overrides.get(t["id"], t.get("default_days") or 0)) - int(used_by_type.get(t["id"], 0)),
                "paid": t.get("paid", True),
                "color": t.get("color", "#6b7280"),
            }
            for t in types
        ],
    }


@router.put("/leave/allocation/{staff_id}")
async def set_leave_allocation(staff_id: str, data: dict, current_user: dict = Depends(require_director)):
    """Override a staff member's annual allocation per leave type.
    Body: { allocations: {annual: 25, sick: 12, ...} }"""
    allocations = data.get("allocations") or {}
    if not isinstance(allocations, dict):
        raise HTTPException(status_code=400, detail="allocations must be an object")
    await db.users.update_one({"id": staff_id}, {"$set": {"leave_allocations": {k: int(v) for k, v in allocations.items()}}})
    return {"updated": True}


@router.get("/leave/requests")
async def list_leave_requests(status: Optional[str] = None, staff_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """List leave requests. Non-HR users only see their own; HR sees campus-scoped."""
    query = {}
    if status:
        query["status"] = status
    if staff_id:
        query["staff_id"] = staff_id
    if not _require_hr_access(current_user):
        # Non-HR: only their own
        query["staff_id"] = current_user["id"]
    else:
        # HR scoped to campus
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    return await db.hr_leave_requests.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)


@router.post("/leave/requests")
async def create_leave_request(data: dict, current_user: dict = Depends(get_current_user)):
    """Submit a leave request.
    Body: { leave_type, start_date, end_date, half_day?: bool, notes? }"""
    leave_type = (data.get("leave_type") or "").strip()
    start_date = (data.get("start_date") or "").strip()[:10]
    end_date = (data.get("end_date") or "").strip()[:10]
    if not leave_type or not start_date or not end_date:
        raise HTTPException(status_code=400, detail="leave_type, start_date, end_date required")
    if end_date < start_date:
        raise HTTPException(status_code=400, detail="end_date must be ≥ start_date")
    half_day = bool(data.get("half_day"))
    days = _count_business_days(start_date, end_date)
    if days == 0:
        raise HTTPException(status_code=400, detail="No business days in the selected range")
    if half_day and start_date == end_date:
        days = 0.5
    # Optional staff_id override (HR booking on someone's behalf)
    staff_id = data.get("staff_id") or current_user["id"]
    if staff_id != current_user["id"] and not _require_hr_access(current_user):
        raise HTTPException(status_code=403, detail="Cannot file leave for another user")
    staff = await db.users.find_one({"id": staff_id}, {"_id": 0, "name": 1, "role": 1, "department": 1, "location_id": 1, "email": 1})
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
    doc = {
        "id": f"lvr_{uuid.uuid4().hex[:10]}",
        "staff_id": staff_id,
        "staff_name": staff.get("name"),
        "department": staff.get("department"),
        "location_id": staff.get("location_id"),
        "leave_type": leave_type,
        "start_date": start_date,
        "end_date": end_date,
        "half_day": half_day,
        "days": days,
        "notes": (data.get("notes") or "")[:500],
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user["id"],
    }
    await db.hr_leave_requests.insert_one(doc)
    doc.pop("_id", None)
    # Notify approver chain — manager+ at the requester's location gets a bell
    # ping so they can approve without a browser refresh. Owner won't get a
    # duplicate copy when HR files on their own behalf.
    try:
        from routers.notifications import create_notification
        approver_q = {
            "role": {"$in": ["Manager", "Coordinator", "Director", "Regional Director",
                             "Executive Director", "Adviser", "HR", "admin", "system_admin"]},
            "id": {"$ne": current_user["id"]},
        }
        if staff.get("location_id"):
            approver_q["$or"] = [
                {"location_id": staff["location_id"]},
                {"location_ids": staff["location_id"]},
                {"role": {"$in": ["admin", "system_admin", "Executive Director", "Adviser"]}},
            ]
        approvers = await db.users.find(approver_q, {"_id": 0, "id": 1}).to_list(50)
        title = f"Time-off request from {staff.get('name','a team member')}"
        msg = f"{leave_type} · {start_date}" + (f" – {end_date}" if end_date != start_date else "") + f" ({days} day{'s' if days != 1 else ''})"
        for a in approvers:
            try:
                await create_notification(title, msg, a["id"], "warning", f"/hr?tab=leave&request={doc['id']}")
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"Leave request notify failed: {e}")
    return doc


@router.put("/leave/requests/{request_id}")
async def update_leave_request(request_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Approve/decline/cancel a leave request.
    Body: { status: 'approved'|'declined'|'cancelled', decision_note?: '' }"""
    lr = await db.hr_leave_requests.find_one({"id": request_id}, {"_id": 0})
    if not lr:
        raise HTTPException(status_code=404, detail="Request not found")
    status = (data.get("status") or "").strip()
    if status not in {"approved", "declined", "cancelled", "pending"}:
        raise HTTPException(status_code=400, detail="Invalid status")
    # Cancel is allowed by the requester if still pending; approve/decline requires HR
    if status == "cancelled" and lr["staff_id"] == current_user["id"]:
        pass
    elif not _require_hr_access(current_user):
        raise HTTPException(status_code=403, detail="HR access required to change status")
    if lr.get("status") in {"approved", "declined"} and status != "cancelled":
        raise HTTPException(status_code=400, detail="Request is already finalized")
    update = {
        "status": status,
        "decision_at": datetime.now(timezone.utc).isoformat(),
        "decision_by": current_user["id"],
        "decision_by_name": current_user.get("name", ""),
        "decision_note": (data.get("decision_note") or "")[:500],
    }
    await db.hr_leave_requests.update_one({"id": request_id}, {"$set": update})
    # iter344c — Approval Delegation: on approve, if the requester carries
    # an `approval_delegate_to` on their profile OR passed one in when
    # filing, stamp it on their user row for the leave window. Managers
    # who are away won't ghost approvals — the /hr/pending-count query
    # routes their pending items to the delegate automatically.
    if status == "approved":
        try:
            delegate_id = (lr.get("approval_delegate_to") or "").strip()
            if delegate_id:
                await db.users.update_one(
                    {"id": lr["staff_id"]},
                    {"$set": {
                        "approval_delegate_to": delegate_id,
                        "approval_delegate_from": lr.get("start_date"),
                        "approval_delegate_until": lr.get("end_date"),
                        "approval_delegate_leave_id": request_id,
                    }},
                )
                # Poke the delegate so they know the ball is in their court.
                try:
                    from routers.notifications import create_notification
                    who = lr.get("staff_name") or "A manager"
                    await create_notification(
                        "Approval delegation active",
                        f"{who} is on leave {lr.get('start_date')} – {lr.get('end_date')}. Their approvals now route to you.",
                        delegate_id, "info", "/hr?tab=leave",
                    )
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"Approval delegation stamp failed: {e}")
    return await db.hr_leave_requests.find_one({"id": request_id}, {"_id": 0})


@router.delete("/leave/requests/{request_id}")
async def delete_leave_request(request_id: str, current_user: dict = Depends(get_current_user)):
    lr = await db.hr_leave_requests.find_one({"id": request_id}, {"_id": 0})
    if not lr:
        raise HTTPException(status_code=404, detail="Request not found")
    # Only owner (still pending) or HR may delete
    if lr["staff_id"] != current_user["id"] and not _require_hr_access(current_user):
        raise HTTPException(status_code=403, detail="Not permitted")
    if lr.get("status") == "approved" and not _require_hr_access(current_user):
        raise HTTPException(status_code=400, detail="Cannot delete an approved request — cancel it instead")
    await db.hr_leave_requests.delete_one({"id": request_id})
    return {"deleted": True}


@router.get("/leave/calendar")
async def leave_calendar(month: Optional[str] = None, current_user: dict = Depends(require_hr)):
    """Approved leaves for the given YYYY-MM (or current month). Useful for an HR planning view."""
    now = datetime.now(timezone.utc)
    target = month or now.strftime("%Y-%m")
    start = f"{target}-01"
    # Next month start
    y, m = map(int, target.split("-"))
    nm = m + 1; ny = y
    if nm > 12:
        nm = 1; ny = y + 1
    nstart = f"{ny:04d}-{nm:02d}-01"
    query = {"status": "approved", "start_date": {"$lt": nstart}, "end_date": {"$gte": start}}
    campus = await get_campus_filter(current_user)
    if campus:
        query.update(campus)
    return await db.hr_leave_requests.find(query, {"_id": 0}).sort("start_date", 1).to_list(500)



# ========== EMPLOYEE EXPENSE REIMBURSEMENT (Odoo-style) ==========

EXPENSE_CATEGORIES = ["travel", "meals", "supplies", "training", "fuel", "accommodation", "other"]


@router.get("/expenses")
async def list_employee_expenses(status: Optional[str] = None, staff_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """Employee expense submissions. Non-HR users see only their own."""
    query = {}
    if status:
        query["status"] = status
    if staff_id:
        query["staff_id"] = staff_id
    if not _require_hr_access(current_user):
        query["staff_id"] = current_user["id"]
    else:
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    return await db.hr_employee_expenses.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)


@router.post("/expenses")
async def create_employee_expense(data: dict, current_user: dict = Depends(get_current_user)):
    """Submit a new employee expense.
    Body: { title, amount, currency?, category, date, receipt_url?, notes? }"""
    title = (data.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title required")
    try:
        amount = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="amount must be numeric")
    if amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be positive")
    category = (data.get("category") or "other").strip().lower()
    if category not in EXPENSE_CATEGORIES:
        category = "other"
    doc = {
        "id": f"eex_{uuid.uuid4().hex[:10]}",
        "staff_id": current_user["id"],
        "staff_name": current_user.get("name", ""),
        "department": current_user.get("department", ""),
        "location_id": current_user.get("location_id") or current_user.get("active_campus_id"),
        "title": title[:200],
        "amount": amount,
        "currency": (data.get("currency") or "UGX").upper()[:5],
        "category": category,
        "date": (data.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d"))[:10],
        "receipt_url": (data.get("receipt_url") or "").strip()[:500] or None,
        "notes": (data.get("notes") or "")[:500],
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.hr_employee_expenses.insert_one(doc)
    doc.pop("_id", None)
    # Cross-module: auto-spawn approval request if amount >= configured threshold
    try:
        await _maybe_spawn_reimbursement_approval(doc, current_user)
    except Exception as e:
        logger.warning(f"Auto approval-request spawn skipped: {e}")
    return doc


async def _maybe_spawn_reimbursement_approval(expense: dict, current_user: dict):
    """If a workflow with kind='expense' (or named after reimbursement) exists for this location
    and the amount exceeds the campus's approval threshold (default 100 in expense's currency),
    automatically submit an approval_request and link it on the expense."""
    threshold_amount = 100.0
    try:
        settings = await db.hr_settings.find_one({"location_id": expense.get("location_id")}, {"_id": 0, "reimbursement_approval_threshold": 1})
        if settings and settings.get("reimbursement_approval_threshold") is not None:
            threshold_amount = float(settings["reimbursement_approval_threshold"])
    except Exception:
        pass
    if float(expense.get("amount") or 0) < threshold_amount:
        return
    wf = await db.approval_workflows.find_one({
        "kind": "expense",
        "active": True,
        "$or": [{"location_id": expense.get("location_id")}, {"location_id": None}],
    }, {"_id": 0})
    if not wf:
        return
    steps = wf.get("steps") or []
    now = datetime.now(timezone.utc).isoformat()
    step_states = [{"step_index": i, "status": "pending", "approvals": [], "started_at": (now if i == 0 else None)} for i, _ in enumerate(steps)]
    req = {
        "id": f"areq_{uuid.uuid4().hex[:10]}",
        "workflow_id": wf["id"],
        "workflow_name": wf.get("name"),
        "workflow_snapshot": {"steps": steps, "kind": wf.get("kind")},
        "subject_kind": "expense",
        "subject_id": expense["id"],
        "title": f"Reimbursement: {expense.get('title','')}",
        "summary": f"{expense.get('staff_name')} requested {expense.get('currency')} {expense.get('amount')} — {expense.get('category')}",
        "amount": expense.get("amount"),
        "currency": expense.get("currency"),
        "metadata": {"expense_id": expense["id"]},
        "status": "in_progress",
        "current_step": 0,
        "step_states": step_states,
        "submitted_by": expense["staff_id"],
        "submitted_by_name": expense.get("staff_name", ""),
        "location_id": expense.get("location_id"),
        "auto_generated": True,
        "created_at": now,
    }
    await db.approval_requests.insert_one(req)
    # Link back on the expense
    await db.hr_employee_expenses.update_one({"id": expense["id"]}, {"$set": {"approval_request_id": req["id"]}})


@router.put("/expenses/{expense_id}")
async def update_employee_expense(expense_id: str, data: dict, current_user: dict = Depends(get_current_user)):
    """Edit (owner, only while pending) OR approve/reject/reimburse (HR/director).
    Body for owner edit: { title?, amount?, category?, date?, receipt_url?, notes? }
    Body for status change: { status: 'approved'|'rejected'|'reimbursed', decision_note? }"""
    exp = await db.hr_employee_expenses.find_one({"id": expense_id}, {"_id": 0})
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found")
    is_owner = exp["staff_id"] == current_user["id"]
    is_hr = _require_hr_access(current_user)
    # Status change branch
    if "status" in data:
        if not is_hr:
            raise HTTPException(status_code=403, detail="HR access required to change status")
        new_status = data["status"]
        if new_status not in {"approved", "rejected", "reimbursed", "pending"}:
            raise HTTPException(status_code=400, detail="Invalid status")
        if exp.get("status") == "reimbursed" and new_status != "reimbursed":
            raise HTTPException(status_code=400, detail="Cannot change a reimbursed expense")
        update = {
            "status": new_status,
            "decision_at": datetime.now(timezone.utc).isoformat(),
            "decision_by": current_user["id"],
            "decision_by_name": current_user.get("name", ""),
            "decision_note": (data.get("decision_note") or "")[:500],
        }
        if new_status == "reimbursed":
            update["reimbursed_at"] = update["decision_at"]
        await db.hr_employee_expenses.update_one({"id": expense_id}, {"$set": update})
        return await db.hr_employee_expenses.find_one({"id": expense_id}, {"_id": 0})
    # Owner edit branch
    if not is_owner:
        raise HTTPException(status_code=403, detail="Only the owner can edit")
    if exp.get("status") != "pending":
        raise HTTPException(status_code=400, detail="Can only edit pending expenses")
    allowed = {"title", "amount", "category", "date", "receipt_url", "notes", "currency"}
    update = {k: v for k, v in data.items() if k in allowed}
    if "amount" in update:
        try:
            update["amount"] = float(update["amount"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="amount must be numeric")
        if update["amount"] <= 0:
            raise HTTPException(status_code=400, detail="amount must be positive")
    if "category" in update and update["category"] not in EXPENSE_CATEGORIES:
        update["category"] = "other"
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.hr_employee_expenses.update_one({"id": expense_id}, {"$set": update})
    return await db.hr_employee_expenses.find_one({"id": expense_id}, {"_id": 0})


@router.delete("/expenses/{expense_id}")
async def delete_employee_expense(expense_id: str, current_user: dict = Depends(get_current_user)):
    exp = await db.hr_employee_expenses.find_one({"id": expense_id}, {"_id": 0})
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found")
    is_owner = exp["staff_id"] == current_user["id"]
    is_hr = _require_hr_access(current_user)
    if not (is_owner or is_hr):
        raise HTTPException(status_code=403, detail="Not permitted")
    if exp.get("status") in {"approved", "reimbursed"} and not is_hr:
        raise HTTPException(status_code=400, detail="Cannot delete approved/reimbursed expenses")
    await db.hr_employee_expenses.delete_one({"id": expense_id})
    return {"deleted": True}


@router.get("/expenses/summary")
async def employee_expenses_summary(period: Optional[str] = None, current_user: dict = Depends(require_hr)):
    """Reimbursement summary for a period (YYYY-MM, defaults to current month).
    Returns totals + by-staff and by-category breakdowns."""
    period = period or datetime.now(timezone.utc).strftime("%Y-%m")
    start = f"{period}-01"
    y, m = map(int, period.split("-"))
    nm_y, nm_m = (y, m + 1) if m < 12 else (y + 1, 1)
    end = f"{nm_y:04d}-{nm_m:02d}-01"
    query = {"date": {"$gte": start, "$lt": end}}
    campus = await get_campus_filter(current_user)
    if campus:
        query.update(campus)
    rows = await db.hr_employee_expenses.find(query, {"_id": 0}).to_list(2000)
    by_status = {}
    by_category = {}
    by_staff = {}
    for r in rows:
        s = r.get("status", "pending")
        by_status[s] = by_status.get(s, 0) + float(r.get("amount") or 0)
        c = r.get("category", "other")
        by_category[c] = by_category.get(c, 0) + float(r.get("amount") or 0)
        k = r.get("staff_id")
        if k:
            by_staff.setdefault(k, {"staff_name": r.get("staff_name"), "total": 0, "count": 0})
            by_staff[k]["total"] += float(r.get("amount") or 0)
            by_staff[k]["count"] += 1
    return {
        "period": period,
        "total": sum(by_status.values()),
        "by_status": by_status,
        "by_category": by_category,
        "by_staff": list(by_staff.values()),
        "count": len(rows),
    }



async def _current_period_for_location(location_id: str) -> Optional[str]:
    """Return the canonical period label containing today for the given
    location's HR settings — used by kiosk autofill to know which
    timesheet a clock-in belongs on.

    Falls back to `YYYY-MM` when no HR settings exist.
    """
    today = datetime.now(timezone.utc).date()
    if not location_id:
        return today.strftime("%Y-%m")
    s = await db.hr_settings.find_one({"location_id": location_id}, {"_id": 0}) or {}
    return _period_containing(s.get("pay_frequency"), _cycle_anchor_iso(s), today)


async def sync_kiosk_to_timesheet(staff_id: str, action: str, when_iso: str, location_id: Optional[str] = None) -> Optional[dict]:
    """Called from the kiosk check-in/out flow to keep hourly staff timesheets
    fresh without them touching the app.

    - action='checkin'  → append an OPEN entry to today's timesheet
      (or create the timesheet if this is the first punch of the period).
    - action='checkout' → close the most-recent open entry with the given
      timestamp, recompute the total hours + days, save.

    Returns the touched timesheet doc, or None when the person isn't on
    payroll (no active hr_salaries).
    """
    sal = await db.hr_salaries.find_one(
        {"staff_id": staff_id, "status": "active"},
        {"_id": 0, "location_id": 1, "staff_name": 1, "department": 1},
    )
    if not sal:
        return None  # not on payroll — do nothing
    loc = location_id or sal.get("location_id") or ""
    period = await _current_period_for_location(loc)
    if not period:
        return None
    ts = await db.hr_timesheets.find_one(
        {"staff_id": staff_id, "period": period, "status": {"$in": ["draft", "submitted", "rejected"]}},
        {"_id": 0},
    )
    entries = list((ts or {}).get("entries") or [])
    if action == "checkin":
        # Guard against a runaway open entry — if the last one has no
        # checkout AND is within the last 12h, keep it; otherwise close it
        # auto-truncated at 8h so we don't double-open.
        if entries and not entries[-1].get("check_out_time"):
            try:
                prev = datetime.fromisoformat(entries[-1]["check_in_time"].replace("Z", "+00:00"))
                gap = (datetime.now(timezone.utc) - prev).total_seconds() / 3600.0
                if gap > 12:
                    entries[-1]["check_out_time"] = (prev + td(hours=8)).isoformat()
                    entries[-1]["auto_closed"] = True
            except Exception:
                pass
        entries.append({
            "check_in_time": when_iso,
            "check_out_time": None,
            "source": "kiosk",
        })
    elif action == "checkout":
        # Close the most recent open entry.
        target = None
        for e in reversed(entries):
            if not e.get("check_out_time"):
                target = e
                break
        if target is None:
            # Unpaired checkout — record it as a zero-length punch so HR can spot it.
            entries.append({"check_in_time": when_iso, "check_out_time": when_iso, "source": "kiosk", "unpaired": True})
        else:
            target["check_out_time"] = when_iso
    else:
        return ts

    # Recompute rollup — total hours + days that have any punch.
    total_min = 0
    days_seen = set()
    for e in entries:
        if e.get("check_in_time"):
            days_seen.add(e["check_in_time"][:10])
        if e.get("check_in_time") and e.get("check_out_time"):
            try:
                ci = datetime.fromisoformat(e["check_in_time"].replace("Z", "+00:00"))
                co = datetime.fromisoformat(e["check_out_time"].replace("Z", "+00:00"))
                mins = max(0, int((co - ci).total_seconds() / 60))
                total_min += mins
            except Exception:
                continue
    hours = round(total_min / 60.0, 2)
    days_worked = len(days_seen)

    doc = ts or {
        "id": f"ts_{uuid.uuid4().hex[:10]}",
        "staff_id": staff_id,
        "staff_name": sal.get("staff_name", ""),
        "department": sal.get("department", ""),
        "location_id": loc,
        "period": period,
        "pto_days": 0,
        "notes": "",
        "status": "draft",   # kiosk-driven sheets start as drafts, HR reviews at period-end
        "source": "kiosk_autofill",
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "submitted_by": staff_id,
        "submitted_by_name": sal.get("staff_name", ""),
    }
    doc["entries"] = entries
    doc["days_worked"] = float(days_worked)
    doc["hours_worked"] = hours
    doc["updated_at"] = datetime.now(timezone.utc).isoformat()

    if ts:
        await db.hr_timesheets.update_one({"id": doc["id"]}, {"$set": doc})
    else:
        await db.hr_timesheets.insert_one(doc)
    doc.pop("_id", None)
    return doc


# ========== ATTENDANCE / CLOCK-IN-OUT (Odoo-style) ==========

@router.post("/attendance/clock-in")
async def attendance_clock_in(data: dict = None, current_user: dict = Depends(get_current_user)):
    """Clock the current user in. Idempotent: returns the active entry if one already exists.
    Optional body: { notes?, location_id? }"""
    data = data or {}
    open_entry = await db.hr_attendance.find_one({
        "staff_id": current_user["id"],
        "check_out_time": None,
    }, {"_id": 0})
    if open_entry:
        return {"already_clocked_in": True, "entry": open_entry}
    now = datetime.now(timezone.utc)
    entry = {
        "id": f"att_{uuid.uuid4().hex[:10]}",
        "staff_id": current_user["id"],
        "staff_name": current_user.get("name", ""),
        "department": current_user.get("department", ""),
        "location_id": data.get("location_id") or current_user.get("active_campus_id") or current_user.get("location_id"),
        "check_in_time": now.isoformat(),
        "check_out_time": None,
        "duration_minutes": None,
        "notes": (data.get("notes") or "")[:300],
        "date": now.strftime("%Y-%m-%d"),
        "auto_closed": False,
    }
    await db.hr_attendance.insert_one(entry)
    entry.pop("_id", None)
    return {"already_clocked_in": False, "entry": entry}


@router.post("/attendance/clock-out")
async def attendance_clock_out(data: dict = None, current_user: dict = Depends(get_current_user)):
    """Close the user's open attendance entry. Returns 400 if no open entry exists."""
    data = data or {}
    open_entry = await db.hr_attendance.find_one({
        "staff_id": current_user["id"],
        "check_out_time": None,
    }, {"_id": 0})
    if not open_entry:
        raise HTTPException(status_code=400, detail="No active clock-in")
    now = datetime.now(timezone.utc)
    try:
        check_in = datetime.fromisoformat(open_entry["check_in_time"].replace("Z", "+00:00"))
        duration = int((now - check_in).total_seconds() / 60)
    except Exception:
        duration = 0
    update = {
        "check_out_time": now.isoformat(),
        "duration_minutes": max(0, duration),
    }
    if data.get("notes"):
        update["notes"] = ((open_entry.get("notes") or "") + " · " + data["notes"][:300]).strip(" ·")
    await db.hr_attendance.update_one({"id": open_entry["id"]}, {"$set": update})
    return await db.hr_attendance.find_one({"id": open_entry["id"]}, {"_id": 0})


@router.get("/attendance/me/active")
async def attendance_active(current_user: dict = Depends(get_current_user)):
    """Return the user's currently-open clock-in (or null)."""
    entry = await db.hr_attendance.find_one({
        "staff_id": current_user["id"],
        "check_out_time": None,
    }, {"_id": 0})
    return entry  # may be null


@router.get("/attendance")
async def list_attendance(
    staff_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 200,
    current_user: dict = Depends(get_current_user),
):
    """List attendance entries. Non-HR users see only their own."""
    query = {}
    if staff_id and _require_hr_access(current_user):
        query["staff_id"] = staff_id
    elif not _require_hr_access(current_user):
        query["staff_id"] = current_user["id"]
    else:
        campus = await get_campus_filter(current_user)
        if campus:
            query.update(campus)
    if date_from or date_to:
        date_q = {}
        if date_from:
            date_q["$gte"] = date_from[:10]
        if date_to:
            date_q["$lte"] = date_to[:10]
        query["date"] = date_q
    return await db.hr_attendance.find(query, {"_id": 0}).sort("check_in_time", -1).to_list(min(limit, 1000))


@router.put("/attendance/{entry_id}")
async def update_attendance(entry_id: str, data: dict, current_user: dict = Depends(require_director)):
    """HR/director correction of an attendance entry (e.g. forgotten clock-out).
    Body: { check_in_time?, check_out_time?, notes? }"""
    allowed = {"check_in_time", "check_out_time", "notes"}
    update = {k: v for k, v in data.items() if k in allowed}
    if "check_in_time" in update and "check_out_time" in update:
        try:
            ci = datetime.fromisoformat(update["check_in_time"].replace("Z", "+00:00"))
            co = datetime.fromisoformat(update["check_out_time"].replace("Z", "+00:00"))
            update["duration_minutes"] = max(0, int((co - ci).total_seconds() / 60))
        except Exception:
            pass
    update["edited_by"] = current_user["id"]
    update["edited_at"] = datetime.now(timezone.utc).isoformat()
    await db.hr_attendance.update_one({"id": entry_id}, {"$set": update})
    return await db.hr_attendance.find_one({"id": entry_id}, {"_id": 0})


@router.delete("/attendance/{entry_id}")
async def delete_attendance(entry_id: str, current_user: dict = Depends(require_director)):
    await db.hr_attendance.delete_one({"id": entry_id})
    return {"deleted": True}


@router.get("/attendance/summary")
async def attendance_summary(period: Optional[str] = None, current_user: dict = Depends(require_hr)):
    """Per-staff hours summary for a YYYY-MM (defaults to current). Returns: [{staff_id, name, total_minutes, days_present, entries_count}]"""
    period = period or datetime.now(timezone.utc).strftime("%Y-%m")
    start = f"{period}-01"
    y, m = map(int, period.split("-"))
    nm_y, nm_m = (y, m + 1) if m < 12 else (y + 1, 1)
    end = f"{nm_y:04d}-{nm_m:02d}-01"
    query = {"date": {"$gte": start, "$lt": end}, "check_out_time": {"$ne": None}}
    campus = await get_campus_filter(current_user)
    if campus:
        query.update(campus)
    rows = await db.hr_attendance.find(query, {"_id": 0}).to_list(5000)
    by_staff = {}
    for r in rows:
        sid = r.get("staff_id")
        if not sid:
            continue
        d = by_staff.setdefault(sid, {"staff_id": sid, "staff_name": r.get("staff_name"), "total_minutes": 0, "days_present": set(), "entries_count": 0})
        d["total_minutes"] += int(r.get("duration_minutes") or 0)
        d["days_present"].add(r.get("date"))
        d["entries_count"] += 1
    return [
        {**v, "days_present": len(v["days_present"]), "total_hours": round(v["total_minutes"] / 60, 2)}
        for v in by_staff.values()
    ]



# ========== COMPENSATION SUMMARY PDF (year-end statement) ==========

@router.get("/staff/{staff_id}/compensation-summary")
async def compensation_summary(staff_id: str, year: Optional[int] = None, format: str = "pdf", current_user: dict = Depends(get_current_user)):
    """Per-staff year-end compensation statement aggregating:
      • salary on file & history (changes within the year)
      • payslips issued & total net paid
      • leave usage by type
      • reimbursements paid
    Self-only access for the staff member; HR/director for anyone.
    `format=json` for machine consumption, otherwise returns a PDF."""
    target_id = staff_id
    if target_id != current_user["id"] and not _require_hr_access(current_user):
        raise HTTPException(status_code=403, detail="Not permitted")
    user = await db.users.find_one({"id": target_id}, {"_id": 0, "id": 1, "name": 1, "role": 1, "department": 1, "location_id": 1, "email": 1})
    if not user:
        raise HTTPException(status_code=404, detail="Staff not found")
    yr = int(year or datetime.now(timezone.utc).year)
    y_start = f"{yr}-01-01"
    y_end = f"{yr}-12-31"
    # Salary current + history
    current_salary = await db.hr_salaries.find_one({"staff_id": target_id, "status": "active"}, {"_id": 0})
    history = await db.hr_salary_history.find({
        "staff_id": target_id,
        "changed_at": {"$gte": y_start + "T00:00:00", "$lte": y_end + "T23:59:59"},
    }, {"_id": 0}).sort("changed_at", 1).to_list(100)
    # Payslips
    payslips = await db.hr_payslips.find({
        "staff_id": target_id,
        "period": {"$gte": f"{yr}-01", "$lte": f"{yr}-12"},
    }, {"_id": 0}).sort("period", 1).to_list(50)
    total_net = sum(float(p.get("net_salary") or 0) for p in payslips)
    total_gross = sum(float(p.get("gross_salary") or 0) for p in payslips)
    total_deductions = sum(float(p.get("deductions") or 0) for p in payslips)
    # Leave usage
    leave_used = {}
    async for lr in db.hr_leave_requests.find({
        "staff_id": target_id,
        "status": "approved",
        "start_date": {"$lte": y_end},
        "end_date": {"$gte": y_start},
    }, {"_id": 0}):
        leave_used[lr.get("leave_type")] = leave_used.get(lr.get("leave_type"), 0) + (lr.get("days") or 0)
    # Reimbursements
    reimbursed = await db.hr_employee_expenses.find({
        "staff_id": target_id,
        "status": "reimbursed",
        "date": {"$gte": y_start, "$lte": y_end},
    }, {"_id": 0}).sort("date", 1).to_list(500)
    total_reimbursed = sum(float(r.get("amount") or 0) for r in reimbursed)
    summary = {
        "staff": user,
        "year": yr,
        "current_salary": current_salary,
        "salary_history": history,
        "payslips": payslips,
        "totals": {
            "gross_paid": total_gross,
            "deductions": total_deductions,
            "net_paid": total_net,
            "reimbursed": total_reimbursed,
            "total_compensation": total_net + total_reimbursed,
        },
        "leave_used": leave_used,
        "reimbursements": reimbursed,
    }
    if format == "json":
        return summary
    # ---- Render PDF ----
    rows_payslips = "".join(
        f"<tr><td>{p.get('period')}</td><td>{p.get('currency','UGX')} {float(p.get('gross_salary') or 0):,.2f}</td>"
        f"<td>{float(p.get('deductions') or 0):,.2f}</td>"
        f"<td style='font-weight:700'>{float(p.get('net_salary') or 0):,.2f}</td>"
        f"<td>{p.get('status','')}</td></tr>"
        for p in payslips
    ) or "<tr><td colspan='5' style='text-align:center;color:#64748b;padding:14px'>No payslips for this year.</td></tr>"
    rows_history = "".join(
        f"<tr><td>{h.get('changed_at','')[:10]}</td><td>{h.get('changed_by_name','')}</td><td>{', '.join(h.get('changes',{}).keys())}</td><td>{h.get('reason','') or '—'}</td></tr>"
        for h in history
    ) or "<tr><td colspan='4' style='text-align:center;color:#64748b;padding:10px'>No salary changes this year.</td></tr>"
    rows_leave = "".join(
        f"<tr><td>{lt}</td><td>{days}</td></tr>" for lt, days in leave_used.items()
    ) or "<tr><td colspan='2' style='text-align:center;color:#64748b;padding:10px'>No leave taken this year.</td></tr>"
    rows_reim = "".join(
        f"<tr><td>{r.get('date','')}</td><td>{r.get('title','')}</td><td>{r.get('category','')}</td>"
        f"<td style='text-align:right'>{r.get('currency','UGX')} {float(r.get('amount') or 0):,.2f}</td></tr>"
        for r in reimbursed
    ) or "<tr><td colspan='4' style='text-align:center;color:#64748b;padding:10px'>No reimbursements paid.</td></tr>"
    cur_sal_text = (
        f"{current_salary.get('currency','UGX')} {float(current_salary.get('base_salary') or 0):,.2f} / {current_salary.get('pay_frequency','monthly')}"
        if current_salary else "No active salary on file"
    )
    html = f"""<!DOCTYPE html><html><head><meta charset='utf-8'>
<style>
  body {{ font-family: Arial, sans-serif; padding: 20mm; color: #1a1a2e; font-size: 11px; }}
  h1 {{ font-size: 20px; margin: 0; }}
  .accent {{ color: #48a9c5; }}
  .head {{ display:flex; justify-content:space-between; border-bottom:2px solid #1a1a2e; padding-bottom:8px; align-items:flex-start; }}
  .logo {{ height: 36px; }}
  h2 {{ font-size: 13px; margin: 20px 0 6px 0; padding-bottom: 4px; border-bottom: 1px solid #e2e8f0; color:#1a1a2e; }}
  .totals {{ background:#f5f7f9; padding:12px; border-radius:6px; margin:10px 0; display:grid; grid-template-columns:repeat(2,1fr); gap:4px 16px; }}
  .totals .label {{ color:#64748b; }}
  .totals .v {{ text-align:right; font-weight:600; }}
  .totals .grand {{ grid-column:1/3; border-top:1px solid #cbd5e1; padding-top:6px; margin-top:4px; display:flex; justify-content:space-between; font-size:13px; }}
  table {{ width:100%; border-collapse:collapse; font-size:10px; margin-top:6px; }}
  th {{ background:#1a1a2e; color:#fff; padding:5px; text-align:left; }}
  td {{ padding:4px 5px; border-bottom:1px solid #e2e8f0; }}
  .meta {{ font-size:10px; color:#64748b; }}
</style></head><body>
  <div class='head'>
    <div>
      <img src='https://i0.wp.com/5812-global.org/wp-content/uploads/2021/12/rgb_global_h.png?w=400&ssl=1' class='logo' />
      <p class='meta' style='margin:4px 0 0 0'>58:12 Global · Confidential HR Document</p>
    </div>
    <div style='text-align:right'>
      <h1>Compensation Summary <span class='accent'>{yr}</span></h1>
      <p class='meta' style='margin:2px 0 0 0'>Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</p>
    </div>
  </div>
  <div style='margin-top:14px'>
    <p style='margin:0; font-size:14px; font-weight:700'>{user.get('name','')}</p>
    <p class='meta'>{user.get('role','')} · {user.get('department','') or '—'}{' · ' + user.get('email') if user.get('email') else ''}</p>
    <p class='meta'>Current salary: <strong>{cur_sal_text}</strong></p>
  </div>

  <div class='totals'>
    <div class='label'>Gross paid (year)</div><div class='v'>{total_gross:,.2f}</div>
    <div class='label'>Deductions</div><div class='v' style='color:#b45309'>−{total_deductions:,.2f}</div>
    <div class='label'>Net salary paid</div><div class='v'>{total_net:,.2f}</div>
    <div class='label'>Reimbursements paid</div><div class='v'>{total_reimbursed:,.2f}</div>
    <div class='grand'><span>Total compensation</span><span>{(total_net + total_reimbursed):,.2f}</span></div>
  </div>

  <h2>Payslips</h2>
  <table>
    <thead><tr><th>Period</th><th>Gross</th><th>Deductions</th><th>Net</th><th>Status</th></tr></thead>
    <tbody>{rows_payslips}</tbody>
  </table>

  <h2>Salary Changes</h2>
  <table>
    <thead><tr><th>Date</th><th>Approved by</th><th>Fields</th><th>Reason</th></tr></thead>
    <tbody>{rows_history}</tbody>
  </table>

  <h2>Leave Taken (approved)</h2>
  <table>
    <thead><tr><th>Type</th><th>Days</th></tr></thead>
    <tbody>{rows_leave}</tbody>
  </table>

  <h2>Reimbursements Paid</h2>
  <table>
    <thead><tr><th>Date</th><th>Title</th><th>Category</th><th style='text-align:right'>Amount</th></tr></thead>
    <tbody>{rows_reim}</tbody>
  </table>

  <p class='meta' style='margin-top:20mm; text-align:center'>This is an automatically generated statement. For corrections contact HR.</p>
</body></html>"""
    # Use WeasyPrint (already a dependency)
    from weasyprint import HTML
    from starlette.responses import StreamingResponse
    import io
    try:
        pdf = HTML(string=html).write_pdf()
    except Exception as e:
        logger.error(f"Compensation PDF render failed: {e}")
        raise HTTPException(status_code=500, detail="PDF generation failed")
    safe_name = (user.get('name') or 'staff').replace(' ', '_')[:30]
    return StreamingResponse(
        io.BytesIO(pdf),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="compensation-{safe_name}-{yr}.pdf"'},
    )



@router.put("/timesheets/{ts_id}/entries/{index}")
async def edit_timesheet_punch(ts_id: str, index: int, data: dict, current_user: dict = Depends(require_director)):
    """Iter 339 — edit a single kiosk punch on a timesheet.

    Body: { check_in_time?: ISO, check_out_time?: ISO, reason: str (required) }

    Records an audit entry under `punch_corrections[]` with the before/after
    payload so campuses can trace who fixed what. Rolls up `hours_worked`
    and `days_worked` from the updated entries so the payslip picks up the
    corrected total automatically.
    """
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="reason is required for a punch correction")
    ts = await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    entries = list(ts.get("entries") or [])
    if index < 0 or index >= len(entries):
        raise HTTPException(status_code=400, detail=f"entry index {index} out of range (0..{len(entries) - 1})")
    before = dict(entries[index])
    e = dict(before)
    # Only allow the two timestamps to be edited — everything else on a
    # punch is derived. `null` is respected so directors can re-open a
    # bad checkout.
    if "check_in_time" in data:
        e["check_in_time"] = data["check_in_time"]
    if "check_out_time" in data:
        e["check_out_time"] = data["check_out_time"]
    # Sanity-check ordering.
    if e.get("check_in_time") and e.get("check_out_time"):
        try:
            ci = datetime.fromisoformat(str(e["check_in_time"]).replace("Z", "+00:00"))
            co = datetime.fromisoformat(str(e["check_out_time"]).replace("Z", "+00:00"))
            if co < ci:
                raise HTTPException(status_code=400, detail="check_out_time must be at/after check_in_time")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="Timestamps must be ISO-8601 strings")
    e["corrected"] = True
    entries[index] = e

    # Recompute rollup (mirrors sync_kiosk_to_timesheet math).
    total_min = 0
    days_seen = set()
    for x in entries:
        if x.get("check_in_time"):
            days_seen.add(str(x["check_in_time"])[:10])
        if x.get("check_in_time") and x.get("check_out_time"):
            try:
                ci = datetime.fromisoformat(str(x["check_in_time"]).replace("Z", "+00:00"))
                co = datetime.fromisoformat(str(x["check_out_time"]).replace("Z", "+00:00"))
                total_min += max(0, int((co - ci).total_seconds() / 60))
            except Exception:
                continue
    corrections = list(ts.get("punch_corrections") or [])
    corrections.append({
        "index": index,
        "before": before,
        "after": e,
        "reason": reason[:500],
        "by": current_user["id"],
        "by_name": current_user.get("name", ""),
        "at": datetime.now(timezone.utc).isoformat(),
        "op": "edit",
    })
    await db.hr_timesheets.update_one(
        {"id": ts_id},
        {"$set": {
            "entries": entries,
            "hours_worked": round(total_min / 60.0, 2),
            "days_worked": float(len(days_seen)),
            "punch_corrections": corrections[-50:],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }},
    )
    await _audit(current_user["id"], "correct_punch", "timesheet", ts_id, {"index": index, "reason": reason})
    return await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})


@router.delete("/timesheets/{ts_id}/entries/{index}")
async def delete_timesheet_punch(ts_id: str, index: int, reason: str = Query(...), current_user: dict = Depends(require_director)):
    """Delete a single bad punch. Required `reason` query param. Rolls up
    hours + days and stores the deletion on `punch_corrections[]`."""
    reason_clean = (reason or "").strip()
    if not reason_clean:
        raise HTTPException(status_code=400, detail="reason is required to delete a punch")
    ts = await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    entries = list(ts.get("entries") or [])
    if index < 0 or index >= len(entries):
        raise HTTPException(status_code=400, detail="entry index out of range")
    removed = entries.pop(index)
    total_min = 0
    days_seen = set()
    for x in entries:
        if x.get("check_in_time"):
            days_seen.add(str(x["check_in_time"])[:10])
        if x.get("check_in_time") and x.get("check_out_time"):
            try:
                ci = datetime.fromisoformat(str(x["check_in_time"]).replace("Z", "+00:00"))
                co = datetime.fromisoformat(str(x["check_out_time"]).replace("Z", "+00:00"))
                total_min += max(0, int((co - ci).total_seconds() / 60))
            except Exception:
                continue
    corrections = list(ts.get("punch_corrections") or [])
    corrections.append({
        "index": index,
        "before": removed,
        "after": None,
        "reason": reason_clean[:500],
        "by": current_user["id"],
        "by_name": current_user.get("name", ""),
        "at": datetime.now(timezone.utc).isoformat(),
        "op": "delete",
    })
    await db.hr_timesheets.update_one(
        {"id": ts_id},
        {"$set": {
            "entries": entries,
            "hours_worked": round(total_min / 60.0, 2),
            "days_worked": float(len(days_seen)),
            "punch_corrections": corrections[-50:],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }},
    )
    await _audit(current_user["id"], "delete_punch", "timesheet", ts_id, {"index": index, "reason": reason_clean})
    return await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})


# ========== TIMESHEETS (staff-submitted, manager-approved) ==========
# Note: attendance/summary already exists above at line 1444 and returns a
# list of {staff_id, staff_name, total_minutes, days_present, ...}. The FE
# uses that endpoint to auto-populate days_worked in the payslip generation
# UI. This section adds staff-submitted timesheets for cases where clock-in
# data is missing or insufficient (e.g. remote work, ad-hoc contracts).

@router.get("/pay-periods")
async def list_pay_periods(
    location_id: Optional[str] = None,
    past: int = 6,
    future: int = 1,
    current_user: dict = Depends(get_current_user),
):
    """iter350 — the canonical pay periods for a campus, derived from the
    admin-configured cycle (`pay_frequency`) + anchor (`period_anchor_date`,
    falling back to `next_pay_date`).

    Every timesheet / payslip surface picks its period from here so the kiosk,
    the paper sheet and payroll always agree.
    Response: { frequency, anchor, current, periods: [{period, start, end, label, is_current}] }
    """
    loc = location_id or current_user.get("active_campus_id") or current_user.get("location_id") or ""
    s = await db.hr_settings.find_one({"location_id": loc}, {"_id": 0}) or {} if loc else {}
    freq = _normalize_freq(s.get("pay_frequency"))
    anchor = _cycle_anchor_iso(s)
    today = datetime.now(timezone.utc).date()
    past = max(0, min(int(past or 0), 24))
    future = max(0, min(int(future or 0), 6))
    step = _cycle_step_days(freq)

    dates: List[dt_date] = []
    if step is None:
        cursor = today.replace(day=1)
        for _ in range(past):
            prev_end = cursor - td(days=1)
            dates.insert(0, prev_end.replace(day=1))
            cursor = prev_end.replace(day=1)
        dates.append(today.replace(day=1))
        nxt = today.replace(day=1)
        for _ in range(future):
            nxt = (nxt.replace(day=28) + td(days=7)).replace(day=1)
            dates.append(nxt)
    else:
        base = today - td(days=step * past)
        for i in range(past + future + 1):
            dates.append(base + td(days=step * i))

    # `current` is the period payroll is WORKING ON, which is what every
    # generator should open on. On a monthly cycle that is last month until the
    # last five days of this one.
    current = _period_in_hand(freq, anchor, today)
    periods = []
    seen = set()
    for d in dates:
        p = _period_containing(freq, anchor, d)
        if p in seen:
            continue
        seen.add(p)
        start, end = _period_bounds(p)
        periods.append({
            "period": p,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "label": (start.strftime("%b %Y") if step is None
                      else f"{start.strftime('%d %b')} – {end.strftime('%d %b %Y')}"),
            "is_current": p == current,
        })
    return {
        "frequency": freq,
        "anchor": anchor,
        "current": current,
        "periods": periods,
    }


@router.get("/timesheets")
async def list_timesheets(period: Optional[str] = None, staff_id: Optional[str] = None, status: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """List timesheets scoped by role (iter214):
    - Staff → own only
    - Director/HR → limited to their location_ids
    - Admin → all"""
    q = {}
    if period:
        q["period"] = period
    if staff_id:
        q["staff_id"] = staff_id
    if status:
        q["status"] = status
    q.update(_hr_scope(current_user))
    return await db.hr_timesheets.find(q, {"_id": 0}).sort("submitted_at", -1).to_list(500)


@router.post("/timesheets")
async def submit_timesheet(data: dict, current_user: dict = Depends(get_current_user)):
    """Submit a timesheet for a pay period. Body:
    { period: 'YYYY-MM' | 'YYYY-Www', days_worked: int, pto_days?: int, notes?,
      location_id?, staff_id? (director+/admin only — submit on behalf of another user),
      entries?: [{date, hours?, day_worked?}] (optional daily breakdown) }"""
    period = (data.get("period") or "").strip()
    if not period:
        raise HTTPException(status_code=400, detail="period required")
    days_worked = float(data.get("days_worked") or 0)
    if days_worked < 0 or days_worked > 100:
        raise HTTPException(status_code=400, detail="days_worked out of range")
    # iter 337 — hours_worked for hourly staff so payslips can compute
    # rate × hours instead of days×8h fallback. Optional.
    hours_worked = data.get("hours_worked")
    if hours_worked is not None:
        try:
            hours_worked = float(hours_worked)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="hours_worked must be a number")
        if hours_worked < 0 or hours_worked > 1000:
            raise HTTPException(status_code=400, detail="hours_worked out of range")
    # On-behalf submission — director+ can create timesheets for staff who
    # don't use the app (iter214). Regular staff always submit for themselves.
    on_behalf_of = (data.get("staff_id") or "").strip()
    if on_behalf_of and on_behalf_of != current_user["id"]:
        if not _is_hr_or_above(current_user):
            raise HTTPException(status_code=403, detail="Only director+/HR/admin can create timesheets on behalf of others")
        target = await db.users.find_one({"id": on_behalf_of}, {"_id": 0, "id": 1, "name": 1, "department": 1, "location_id": 1, "location_ids": 1, "active_campus_id": 1})
        if not target:
            raise HTTPException(status_code=404, detail="Target staff not found")
        # Directors can only target their own location(s)
        role = (current_user.get("role") or "").lower()
        if role not in {"admin", "system_admin"}:
            allowed_locs = set(current_user.get("location_ids") or [])
            if current_user.get("active_campus_id"):
                allowed_locs.add(current_user["active_campus_id"])
            tgt_locs = set(target.get("location_ids") or [])
            if target.get("location_id"):
                tgt_locs.add(target["location_id"])
            if not allowed_locs.intersection(tgt_locs):
                raise HTTPException(status_code=403, detail="Target staff is outside your assigned locations")
        staff_id = on_behalf_of
        staff_name = target.get("name", "")
        department = target.get("department", "")
        default_loc = target.get("location_id") or (target.get("location_ids") or [""])[0]
    else:
        staff_id = current_user["id"]
        staff_name = current_user.get("name", "")
        department = current_user.get("department", "")
        default_loc = current_user.get("active_campus_id") or current_user.get("location_id") or ""
    existing = await db.hr_timesheets.find_one({"staff_id": staff_id, "period": period, "status": {"$in": ["draft", "submitted", "rejected"]}})
    doc = {
        "id": existing["id"] if existing else f"ts_{uuid.uuid4().hex[:10]}",
        "staff_id": staff_id,
        "staff_name": staff_name,
        "department": department,
        "location_id": data.get("location_id") or default_loc,
        "period": period,
        "days_worked": days_worked,
        "hours_worked": hours_worked,
        "pto_days": float(data.get("pto_days") or 0),
        "entries": data.get("entries") or [],  # optional daily breakdown (iter214)
        "notes": (data.get("notes") or "")[:1000],
        "status": "submitted",
        "submitted_by": current_user["id"],
        "submitted_by_name": current_user.get("name", ""),
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    }
    if existing:
        await db.hr_timesheets.update_one({"id": doc["id"]}, {"$set": doc})
    else:
        await db.hr_timesheets.insert_one(doc)
    doc.pop("_id", None)
    await _audit(current_user["id"], "submit" if not existing else "resubmit", "timesheet", doc["id"], {"period": period, "days_worked": days_worked})
    return doc


@router.put("/timesheets/{ts_id}/approve")
async def approve_timesheet(ts_id: str, data: dict = None, current_user: dict = Depends(require_director)):
    ts = await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    if ts.get("status") == "approved":
        return ts
    await db.hr_timesheets.update_one({"id": ts_id}, {"$set": {
        "status": "approved",
        "approved_by": current_user["id"],
        "approved_by_name": current_user.get("name", ""),
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "review_notes": ((data or {}).get("notes") or "")[:500],
    }})
    await _audit(current_user["id"], "approve", "timesheet", ts_id, {"staff_id": ts["staff_id"], "period": ts["period"]})
    return await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})


@router.put("/timesheets/{ts_id}/reject")
async def reject_timesheet(ts_id: str, data: dict = None, current_user: dict = Depends(require_director)):
    ts = await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    await db.hr_timesheets.update_one({"id": ts_id}, {"$set": {
        "status": "rejected",
        "rejected_by": current_user["id"],
        "rejected_at": datetime.now(timezone.utc).isoformat(),
        "review_notes": ((data or {}).get("reason") or "Please revise")[:500],
    }})
    return await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})


@router.delete("/timesheets/{ts_id}")
async def delete_timesheet(ts_id: str, current_user: dict = Depends(get_current_user)):
    ts = await db.hr_timesheets.find_one({"id": ts_id}, {"_id": 0})
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    # Staff can only delete their own drafts / rejected
    role = (current_user.get("role") or "").lower()
    is_hr = role in {"admin", "system_admin", "hr", "director", "executive director"}
    if not is_hr:
        if ts["staff_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Not your timesheet")
        if ts.get("status") == "approved":
            raise HTTPException(status_code=400, detail="Approved timesheets cannot be deleted — contact HR")
    await db.hr_timesheets.delete_one({"id": ts_id})
    return {"deleted": True}


# ========== TIME-OFF REQUESTS (iter214) ==========
# Users request PTO; director+ approves.  Window rule: request date must be
# within ±7 days of the requested PTO date (either advance notice OR
# retroactive grace).  Admins can override with `admin_override=True`.

@router.get("/time-off")
async def list_time_off(status: Optional[str] = None, staff_id: Optional[str] = None, current_user: dict = Depends(get_current_user)):
    """List PTO requests, scoped by role (same as timesheets)."""
    q = {}
    if status:
        q["status"] = status
    if staff_id:
        q["staff_id"] = staff_id
    q.update(_hr_scope(current_user))
    return await db.hr_time_off.find(q, {"_id": 0}).sort("submitted_at", -1).to_list(500)


@router.post("/time-off")
async def request_time_off(data: dict, current_user: dict = Depends(get_current_user)):
    """Request paid time-off. Body:
    { start_date: 'YYYY-MM-DD', end_date: 'YYYY-MM-DD', reason?, admin_override?, staff_id? }

    Window rule: without admin_override, the requested date must be within
    ±7 days of today (advance notice OR retroactive grace).  Admin can
    override in emergencies."""
    from datetime import date, timedelta
    start_date = (data.get("start_date") or "").strip()
    end_date = (data.get("end_date") or start_date).strip()
    if not start_date:
        raise HTTPException(status_code=400, detail="start_date required (YYYY-MM-DD)")
    try:
        sd = date.fromisoformat(start_date)
        ed = date.fromisoformat(end_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format — use YYYY-MM-DD")
    if ed < sd:
        raise HTTPException(status_code=400, detail="end_date must be on or after start_date")
    admin_override = bool(data.get("admin_override"))
    is_admin = (current_user.get("role") or "").lower() in {"admin", "system_admin"}
    if admin_override and not is_admin:
        raise HTTPException(status_code=403, detail="Only admins can use admin_override")
    # ±7-day window check unless overridden
    if not admin_override:
        today = date.today()
        # Fail if EITHER endpoint is more than 7 days away in either direction
        for check_date in (sd, ed):
            delta_days = abs((check_date - today).days)
            if delta_days > 7:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Time-off request for {check_date.isoformat()} is {delta_days} days from today. "
                        f"Must be within 7 days (advance notice or retroactive grace). "
                        f"Contact an admin for an override in emergencies."
                    ),
                )
    # On-behalf submission — director+ can request PTO for their location staff
    on_behalf_of = (data.get("staff_id") or "").strip()
    if on_behalf_of and on_behalf_of != current_user["id"]:
        if not _is_hr_or_above(current_user):
            raise HTTPException(status_code=403, detail="Only director+/HR/admin can request PTO on behalf of others")
        target = await db.users.find_one({"id": on_behalf_of}, {"_id": 0, "id": 1, "name": 1, "location_id": 1, "location_ids": 1})
        if not target:
            raise HTTPException(status_code=404, detail="Target staff not found")
        if not is_admin:
            allowed_locs = set(current_user.get("location_ids") or [])
            if current_user.get("active_campus_id"):
                allowed_locs.add(current_user["active_campus_id"])
            tgt_locs = set(target.get("location_ids") or [])
            if target.get("location_id"):
                tgt_locs.add(target["location_id"])
            if not allowed_locs.intersection(tgt_locs):
                raise HTTPException(status_code=403, detail="Target staff is outside your assigned locations")
        staff_id = on_behalf_of
        staff_name = target.get("name", "")
        default_loc = target.get("location_id") or (target.get("location_ids") or [""])[0]
    else:
        staff_id = current_user["id"]
        staff_name = current_user.get("name", "")
        default_loc = current_user.get("active_campus_id") or current_user.get("location_id") or ""
    days = (ed - sd).days + 1
    doc = {
        "id": f"pto_{uuid.uuid4().hex[:10]}",
        "staff_id": staff_id,
        "staff_name": staff_name,
        "location_id": default_loc,
        "start_date": start_date,
        "end_date": end_date,
        "days": days,
        "reason": (data.get("reason") or "")[:500],
        "admin_override": admin_override,
        "status": "pending",
        "submitted_by": current_user["id"],
        "submitted_by_name": current_user.get("name", ""),
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    }
    await db.hr_time_off.insert_one(doc)
    doc.pop("_id", None)
    await _audit(current_user["id"], "request", "time_off", doc["id"], {"staff_id": staff_id, "days": days})
    return doc


@router.put("/time-off/{pto_id}/approve")
async def approve_time_off(pto_id: str, data: dict = None, current_user: dict = Depends(require_director)):
    pto = await db.hr_time_off.find_one({"id": pto_id}, {"_id": 0})
    if not pto:
        raise HTTPException(status_code=404, detail="Time-off request not found")
    if pto.get("status") == "approved":
        return pto
    await db.hr_time_off.update_one({"id": pto_id}, {"$set": {
        "status": "approved",
        "approved_by": current_user["id"],
        "approved_by_name": current_user.get("name", ""),
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "review_notes": ((data or {}).get("notes") or "")[:500],
    }})
    await _audit(current_user["id"], "approve", "time_off", pto_id, {"staff_id": pto["staff_id"], "days": pto.get("days")})
    return await db.hr_time_off.find_one({"id": pto_id}, {"_id": 0})


@router.put("/time-off/{pto_id}/reject")
async def reject_time_off(pto_id: str, data: dict = None, current_user: dict = Depends(require_director)):
    pto = await db.hr_time_off.find_one({"id": pto_id}, {"_id": 0})
    if not pto:
        raise HTTPException(status_code=404, detail="Time-off request not found")
    await db.hr_time_off.update_one({"id": pto_id}, {"$set": {
        "status": "rejected",
        "rejected_by": current_user["id"],
        "rejected_at": datetime.now(timezone.utc).isoformat(),
        "review_notes": ((data or {}).get("reason") or "")[:500],
    }})
    await _audit(current_user["id"], "reject", "time_off", pto_id, {"staff_id": pto["staff_id"]})
    return await db.hr_time_off.find_one({"id": pto_id}, {"_id": 0})


@router.delete("/time-off/{pto_id}")
async def delete_time_off(pto_id: str, current_user: dict = Depends(get_current_user)):
    pto = await db.hr_time_off.find_one({"id": pto_id}, {"_id": 0})
    if not pto:
        raise HTTPException(status_code=404, detail="Time-off request not found")
    if not _is_hr_or_above(current_user) and pto["staff_id"] != current_user["id"]:
        raise HTTPException(status_code=403, detail="Not your request")
    if pto.get("status") == "approved" and not _is_hr_or_above(current_user):
        raise HTTPException(status_code=400, detail="Approved PTO cannot be deleted — contact HR")
    await db.hr_time_off.delete_one({"id": pto_id})
    return {"deleted": True}


# ========== MY PAYSLIPS (staff self-service) ==========

@router.get("/payslips/mine")
async def my_payslips(limit: int = 50, current_user: dict = Depends(get_current_user)):
    """Return payslips for the currently authenticated user (self-service)."""
    return await db.hr_payslips.find({"staff_id": current_user["id"]}, {"_id": 0}).sort("period", -1).limit(limit).to_list(limit)


# ========== PAYSLIP EDIT + AUDIT TRAIL (iter209b) ==========

@router.get("/payslips/{payslip_id}/history")
async def get_payslip_history(payslip_id: str, current_user: dict = Depends(require_hr)):
    """Fetch the edit history (audit trail) for a payslip."""
    p = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0, "edit_history": 1, "created_at": 1, "created_by_name": 1})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    return {
        "created_at": p.get("created_at"),
        "created_by_name": p.get("created_by_name"),
        "history": p.get("edit_history") or [],
    }


# ========== PAYSLIP BULK EXPORT (ZIP of PDFs + CSV) ==========

@router.get("/payslips/export.csv")
async def export_payslips_csv(
    period: Optional[str] = None,
    location_id: Optional[str] = None,
    current_user: dict = Depends(require_director),
):
    """Director+ can export all payslips for a given period (YYYY-MM) as CSV."""
    from fastapi.responses import Response
    import csv
    import io
    q: dict = {}
    if period:
        q["period"] = _period_query(period)
    if location_id:
        q["location_id"] = location_id
    docs = await db.hr_payslips.find(q, {"_id": 0}).sort([("period", -1), ("staff_name", 1)]).to_list(2000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Period", "Staff Name", "Department", "Location", "Currency",
        "Gross", "Allowances", "Deductions", "Net", "Status", "Paid At", "Notes", "Payslip ID",
    ])
    for p in docs:
        writer.writerow([
            p.get("period", ""), p.get("staff_name", ""), p.get("department", ""), p.get("location_id", ""),
            p.get("currency", ""),
            p.get("gross_salary", 0), p.get("allowances", 0), p.get("deductions", 0), p.get("net_salary", 0),
            p.get("status", ""), p.get("paid_at", ""), (p.get("notes") or "")[:200], p.get("id", ""),
        ])
    csv_data = buf.getvalue()
    fname = f"payslips_{period or 'all'}.csv"
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )


@router.get("/payslips/export.zip")
async def export_payslips_zip(
    period: Optional[str] = None,
    location_id: Optional[str] = None,
    current_user: dict = Depends(require_director),
):
    """Director+ can bundle every payslip PDF for a period into a single ZIP."""
    from fastapi.responses import Response
    import io
    import zipfile
    q: dict = {}
    if period:
        q["period"] = _period_query(period)
    if location_id:
        q["location_id"] = location_id
    docs = await db.hr_payslips.find(q, {"_id": 0, "id": 1, "staff_name": 1, "period": 1}).to_list(2000)
    if not docs:
        raise HTTPException(status_code=404, detail="No payslips found for the given filters")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in docs:
            try:
                pdf_bytes = await _generate_payslip_pdf_bytes(p["id"])
                safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in (p.get("staff_name") or "unknown"))
                fname = f"{p.get('period','')}_{safe_name}_{p['id']}.pdf"
                z.writestr(fname, pdf_bytes)
            except Exception as e:
                logger.warning(f"Skipping payslip {p.get('id')} in ZIP export: {e}")
    zip_bytes = buf.getvalue()
    zip_name = f"payslips_{period or 'all'}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={zip_name}"},
    )


@router.get("/payslips/print.pdf")
async def print_payslips_pdf(
    period: Optional[str] = None,
    location_id: Optional[str] = None,
    unsigned_only: bool = False,
    current_user: dict = Depends(require_director),
):
    """Every slip for the month as one PDF, ready to go straight to the printer.

    Two pages per person in staff-name order, so the stack comes off the office
    printer already paired — the employee copy on top of the one they sign.
    """
    from fastapi.responses import Response
    from pypdf import PdfWriter

    q: dict = {}
    if period:
        # HR picks a month, but a slip's period may be a weekly label like
        # "2026-11-24_2026-12-07 (W48-W49)". A month picks up everything that
        # starts inside it.
        q["period"] = _period_query(period)
    if location_id:
        q["location_id"] = location_id
    elif (scope := _hr_scope(current_user)):
        q.update(scope)
    if unsigned_only:
        q["signed_copy"] = {"$in": [None, []]}
    docs = await db.hr_payslips.find(q, {"_id": 0, "id": 1, "staff_name": 1}).sort("staff_name", 1).to_list(500)
    if not docs:
        raise HTTPException(status_code=404, detail="No payslips to print for that month")
    if not period and len(docs) > 60:
        raise HTTPException(
            status_code=400,
            detail=f"There are {len(docs)} payslips in all — pick a month before printing")

    # Four at a time: a slip takes a couple of hundred milliseconds to render and
    # a whole campus in series was taking the best part of a minute.
    gate = asyncio.Semaphore(4)

    async def _one(d: dict):
        async with gate:
            try:
                return d, await _generate_payslip_pdf_bytes(d["id"])
            except Exception as e:
                logger.warning(f"Payslip {d.get('id')} left out of the print run: {e}")
                return d, None

    rendered = await asyncio.gather(*[_one(d) for d in docs])
    writer = PdfWriter()
    skipped = []
    for d, pdf_bytes in rendered:
        if pdf_bytes is None:
            skipped.append(d.get("staff_name") or d["id"])
            continue
        writer.append(io.BytesIO(pdf_bytes))
    if len(skipped) == len(docs):
        raise HTTPException(status_code=500, detail="None of the payslips would render")
    out = io.BytesIO()
    writer.write(out)
    await _audit(current_user["id"], "print", "payslip_batch", period or "all",
                 {"slips": len(docs) - len(skipped), "skipped": skipped})
    return Response(
        content=out.getvalue(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="payslips_{period or "all"}.pdf"',
            "X-Slips-Printed": str(len(docs) - len(skipped)),
            "X-Slips-Skipped": ",".join(skipped)[:200],
            "Access-Control-Expose-Headers": "X-Slips-Printed, X-Slips-Skipped",
        },
    )


@router.post("/payslips/{payslip_id}/signed-copy")
async def upload_signed_payslip(
    payslip_id: str,
    file: UploadFile = File(...),
    current_user: dict = Depends(require_hr_view),
):
    """Put the scan of the signed office copy back on the payslip.

    Several scans can sit on one slip — a phone photo per page is as common as a
    single PDF — and the newest one is what the file shows as complete.
    """
    p = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0, "id": 1, "staff_name": 1, "period": 1})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    allowed = {"application/pdf", "image/jpeg", "image/png", "image/webp", "image/heic"}
    if (file.content_type or "") not in allowed:
        raise HTTPException(status_code=400, detail="Scan it as a PDF or a photo (JPG, PNG, WEBP or HEIC)")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="That file came through empty")
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="That scan is over 20MB — scan it again at a lower quality")

    ext = (file.filename or "scan").rsplit(".", 1)[-1][:6].lower() or "pdf"
    from upload_helper import save_upload
    url = await save_upload(f"payslip-signed/{payslip_id}", f"{uuid.uuid4().hex[:10]}.{ext}",
                            data, file.content_type or "application/octet-stream")

    entry = {
        "id": f"psc_{uuid.uuid4().hex[:10]}",
        "url": url,
        "filename": file.filename or f"signed.{ext}",
        "content_type": file.content_type,
        "bytes": len(data),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "uploaded_by": current_user["id"],
        "uploaded_by_name": current_user.get("name", ""),
    }
    await db.hr_payslips.update_one(
        {"id": payslip_id},
        {"$push": {"signed_copy": entry},
         "$set": {"signed_at": entry["uploaded_at"], "signed_by_name": entry["uploaded_by_name"]}},
    )
    await _audit(current_user["id"], "upload", "payslip_signed_copy", payslip_id,
                 {"staff": p.get("staff_name"), "period": p.get("period")})
    return {"signed_copy": entry}


@router.delete("/payslips/{payslip_id}/signed-copy/{scan_id}")
async def remove_signed_payslip(payslip_id: str, scan_id: str,
                                current_user: dict = Depends(require_hr_view)):
    """Take a scan off again — wrong slip, wrong page, unreadable."""
    res = await db.hr_payslips.update_one({"id": payslip_id}, {"$pull": {"signed_copy": {"id": scan_id}}})
    if not res.matched_count:
        raise HTTPException(status_code=404, detail="Payslip not found")
    remaining = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0, "signed_copy": 1})
    if not (remaining.get("signed_copy") or []):
        await db.hr_payslips.update_one({"id": payslip_id}, {"$unset": {"signed_at": "", "signed_by_name": ""}})
    await _audit(current_user["id"], "delete", "payslip_signed_copy", payslip_id, {"scan": scan_id})
    return {"removed": scan_id}


@router.get("/payslips/{payslip_id}/mine")
async def get_my_payslip(payslip_id: str, current_user: dict = Depends(get_current_user)):
    """Staff can fetch only their own payslip."""
    p = await db.hr_payslips.find_one({"id": payslip_id, "staff_id": current_user["id"]}, {"_id": 0})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    return p



# ========== PAYSLIP PDF EXPORT ==========

def _period_query(period: str):
    """A month from the picker also matches weekly period labels inside it."""
    import re as _re
    if _re.fullmatch(r"\d{4}-\d{2}", period or ""):
        return {"$regex": f"^{_re.escape(period)}"}
    return period


async def _generate_payslip_pdf_bytes(payslip_id: str, fx: dict = None) -> bytes:
    """Render a payslip to PDF bytes.  Used by both the per-payslip endpoint
    and the director+ bulk-ZIP export.  Raises HTTPException if not found.

    iter375 — pass `fx` (from `routers.finance.fx.resolve_fx`) to print the slip
    in another currency at the rate saved in Settings → Exchange rates.
    """
    p = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    loc_name = ""
    if p.get("location_id"):
        loc = await db.locations.find_one({"id": p["location_id"]}, {"_id": 0, "name": 1})
        if loc:
            loc_name = loc.get("name") or ""
    cur = p.get("currency") or "UGX"
    fx = fx or {}
    fx_rate = fx["rate"] if fx.get("active") else 1.0
    if fx.get("active"):
        cur = fx["code"]
    def fmt(x): return f"{cur} {(float(x or 0) * fx_rate):,.2f}"
    line_rows = ""
    employer_rows = ""
    for li in (p.get("line_items") or []):
        amt = li.get("calculated_amount", li.get("amount", 0)) or 0
        raw_details = li.get("details")
        if isinstance(raw_details, dict):
            # A stock-loss charge carries its story as a dict — the staff
            # member's own copy must read it out in words, not print a dict
            # (iter420).
            detail_text = raw_details.get("note") or ""
        else:
            detail_text = str(raw_details or "")
        details = f" <span class='meta'>({detail_text})</span>" if detail_text and len(detail_text) < 60 else ""
        note_row = ""
        if detail_text and not details:
            note_row = (f"<tr><td colspan='2' class='meta' style='padding-top:0;border-bottom:1px solid #e2e8f0'>"
                        f"{detail_text}</td></tr>")
        if li.get("type") == "employer_contribution":
            mode_note = "paid with salary" if (li.get("mode") or "employer_cost") == "add_to_pay" else "employer cost"
            employer_rows += (f"<tr><td>{li.get('name','')}{details} <span class='meta'>· {mode_note}</span></td>"
                              f"<td style='text-align:right'>{(float(amt) * fx_rate):,.2f}</td></tr>")
            if (li.get("mode") or "employer_cost") == "add_to_pay":
                line_rows += (f"<tr><td>{li.get('name','')}{details}</td>"
                              f"<td style='text-align:right;color:#047857'>+{(float(amt) * fx_rate):,.2f}</td></tr>")
            continue
        sign = "&minus;" if li.get("type") == "deduction" else "+"
        color = "#b45309" if li.get("type") == "deduction" else "#047857"
        line_rows += f"<tr><td>{li.get('name','')}{details}</td><td style='text-align:right;color:{color}'>{sign}{(float(amt) * fx_rate):,.2f}</td></tr>" + note_row
    if not line_rows:
        line_rows = "<tr><td colspan='2' style='text-align:center;color:#94a3b8'>No adjustments</td></tr>"
    # Iter 335: parse the canonical period string into a human "Covers work
    # from <start> to <end> (N weeks)" line so paper matches the on-screen
    # explainer added in iter 334.
    period_str = p.get("period", "") or ""
    coverage_line = ""
    # iter354 — one code path: the stored window wins (manual slips now carry
    # period_start/period_end derived from the campus pay cycle), otherwise the
    # window is parsed back out of the canonical period label.
    try:
        if p.get("period_start") and p.get("period_end"):
            _s = dt_date.fromisoformat(str(p["period_start"])[:10])
            _e = dt_date.fromisoformat(str(p["period_end"])[:10])
        else:
            _s, _e = _period_bounds(period_str)
        _days = (_e - _s).days + 1
        if _days >= 28 and _s.day == 1 and (_e + td(days=1)).day == 1:
            _label = "1 month"
        elif _days <= 7:
            _label = "1 week"
        elif _days % 7 == 0:
            _label = f"{_days // 7} weeks"
        else:
            _label = f"{_days} days"
        coverage_line = (
            f"<p class='meta' style='margin:4px 0 0 0'>"
            f"Covers work from <strong>{_s.strftime('%b %-d, %Y')}</strong> "
            f"to <strong>{_e.strftime('%b %-d, %Y')}</strong> "
            f"({_label})</p>"
        )
    except Exception:
        coverage_line = ""
    paid_note = ""
    if p.get("status") == "paid" and p.get("paid_at"):
        paid_note = f"<p class='meta' style='text-align:center;margin-top:14mm'>Paid on {p['paid_at'][:10]}</p>"
    # iter381 — the employer side: what the organisation pays on top of the
    # salary, and what this person really costs. Hidden when there is none.
    employer_block = ""
    employer_cost = float(p.get("employer_contributions") or 0)
    if employer_rows:
        total_cost = float(p.get("total_cost") or 0) or (
            float(p.get("gross_salary") or 0) + float(p.get("allowances") or 0) + employer_cost)
        employer_block = f"""
  <h2>Employer contributions</h2>
  <table>
    <thead><tr><th>Description</th><th style='text-align:right'>Amount</th></tr></thead>
    <tbody>{employer_rows}</tbody>
  </table>
  <div class='summary'>
    <div class='row'><span>Employer contributions (not paid to staff)</span><span>{fmt(employer_cost)}</span></div>
    <div class='row'><span>Total cost of employment</span><span><strong>{fmt(total_cost)}</strong></span></div>
  </div>"""
    settings_doc = await db.settings.find_one({"_key": "global"}, {"_id": 0, "logo_url": 1, "org_name": 1}) or {}
    org_name = settings_doc.get("org_name") or "58:12 Global"
    logo_html = (f"<img src='{settings_doc['logo_url']}' class='logo' />" if settings_doc.get("logo_url")
                 else f"<div style='font-size:17px;font-weight:700'>{org_name}</div>")

    css = f"""<style>
@page {{ size: A4; margin: 16mm; }}
body {{ font-family: -apple-system, 'Helvetica Neue', Arial, sans-serif; color:#0f172a; }}
.head {{ display:flex; justify-content:space-between; align-items:flex-start; padding-bottom:10px; border-bottom:2px solid #0f172a; }}
.logo {{ height:38px; }}
h1 {{ font-size:22px; margin:0; }}
h2 {{ font-size:13px; margin:16px 0 6px 0; text-transform:uppercase; letter-spacing:0.4px; color:#334155; border-bottom:1px solid #e2e8f0; padding-bottom:4px; }}
table {{ width:100%; border-collapse:collapse; font-size:11.5px; }}
th, td {{ padding:6px 8px; border-bottom:1px solid #e2e8f0; text-align:left; }}
th {{ font-size:10.5px; color:#64748b; background:#f8fafc; }}
.meta {{ font-size:10px; color:#64748b; }}
.grid {{ display:grid; grid-template-columns:1fr 1fr; gap:6px 20px; font-size:11px; margin-top:8px; }}
.grid .k {{ color:#64748b; }}
.summary {{ margin-top:14px; padding:10px 12px; background:#f1f5f9; border-radius:6px; }}
.row {{ display:flex; justify-content:space-between; padding:3px 0; font-size:12px; }}
.total {{ display:flex; justify-content:space-between; padding:8px 0 0; margin-top:8px; border-top:2px solid #0f172a; font-size:16px; font-weight:700; }}
.status {{ display:inline-block; padding:2px 8px; border-radius:99px; font-size:10px; font-weight:600; text-transform:uppercase; background:#e2e8f0; color:#0f172a; }}
.status.paid {{ background:#dcfce7; color:#166534; }}
.status.draft {{ background:#fef3c7; color:#92400e; }}
.copy {{ page-break-after: always; }}
.copy:last-child {{ page-break-after: auto; }}
.copytag {{ display:inline-block; padding:2px 8px; border-radius:4px; font-size:10px; font-weight:700;
            text-transform:uppercase; letter-spacing:0.6px; border:1px solid #0f172a; }}
.sign {{ margin-top:8mm; }}
.sign table {{ font-size:11px; }}
.sign td {{ border-bottom:none; padding:10px 8px 2px 0; vertical-align:bottom; }}
.sign .line {{ border-bottom:1px solid #0f172a; height:14mm; }}
.sign .cap {{ font-size:9.5px; color:#64748b; padding-top:2px; }}
</style>"""

    def _slip(copy_label: str, sign_block: str, note: str) -> str:
        return f"""<div class='copy'>
  <div class='head'>
    <div>
      {logo_html}
      <p class='meta' style='margin:6px 0 0 0'>{org_name} &middot; Payslip</p>
      <p style='margin:6px 0 0 0'><span class='copytag'>{copy_label}</span></p>
    </div>
    <div style='text-align:right'>
      <h1>Payslip &middot; {p.get('period','')}</h1>
      <p class='meta' style='margin:2px 0 0 0'>Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</p>
      {coverage_line}
      <p style='margin:6px 0 0 0'><span class='status {p.get("status","")}'>{p.get('status','draft')}</span></p>
    </div>
  </div>
  <div class='grid'>
    <div><span class='k'>Staff:</span> <strong>{p.get('staff_name','')}</strong></div>
    <div><span class='k'>Payslip ID:</span> {p.get('id','')}</div>
    <div><span class='k'>Department:</span> {p.get('department','') or '&mdash;'}</div>
    <div><span class='k'>Location:</span> {loc_name or p.get('location_id','') or '&mdash;'}</div>
    <div><span class='k'>Period:</span> {p.get('period','')}</div>
    <div><span class='k'>Currency:</span> {cur}</div>
    <div><span class='k'>Working days:</span> {p.get('working_days','&mdash;')}</div>
    <div><span class='k'>Days worked:</span> {p.get('days_worked','&mdash;')}</div>
    {("<div><span class='k'>Hours worked:</span> " + str(p.get('hours_worked')) + "</div>") if p.get('hours_worked') is not None else ""}
    <div><span class='k'>Unpaid leave days:</span> {p.get('unpaid_leave_days',0)}</div>
    <div><span class='k'>PTO days:</span> {p.get('pto_days',0)}</div>
    {("<div><span class='k'>Rate type:</span> " + str(p.get('wage_type','salary')).title() + "</div>") if p.get('wage_type') else ""}
  </div>
  {(f"<p class='meta' style='margin:6px 0 0 0'><strong>Wage breakdown:</strong> " + p.get('wage_details','') + "</p>") if p.get('wage_details') else ""}
  <h2>Line Items</h2>
  <table>
    <thead><tr><th>Description</th><th style='text-align:right'>Amount</th></tr></thead>
    <tbody>{line_rows}</tbody>
  </table>
  <div class='summary'>
    <div class='row'><span>Gross salary</span><span>{fmt(p.get('gross_salary'))}</span></div>
    <div class='row' style='color:#047857'><span>+ Allowances</span><span>{fmt(p.get('allowances'))}</span></div>
    <div class='row' style='color:#b45309'><span>&minus; Deductions</span><span>{fmt(p.get('deductions'))}</span></div>
    <div class='total'><span>Net Pay</span><span>{fmt(p.get('net_salary'))}</span></div>
  </div>
  {employer_block}
  {paid_note}
  {sign_block}
  <p class='meta' style='margin-top:6mm; text-align:center'>{note}</p>
</div>"""

    # Two pages, every time: one the employee keeps, one that comes back signed
    # and goes in the file. Same figures on both — only the footer and the
    # signature block differ.
    office_sign = """
  <div class='sign'>
    <h2>Signatures</h2>
    <table>
      <tr>
        <td style='width:48%'><div class='line'></div><div class='cap'>Received by (employee)</div></td>
        <td style='width:4%'></td>
        <td style='width:48%'><div class='line'></div><div class='cap'>Paid by (HR / Finance)</div></td>
      </tr>
      <tr>
        <td><div class='line' style='height:8mm'></div><div class='cap'>Date</div></td>
        <td></td>
        <td><div class='line' style='height:8mm'></div><div class='cap'>Date</div></td>
      </tr>
    </table>
  </div>"""
    html = ("<html><head><meta charset='utf-8' />" + css + "</head><body>"
            + _slip("Employee copy", "",
                    "Your copy — keep it for your records. For corrections contact HR.")
            + _slip("Office copy &middot; to be signed", office_sign,
                    f"Office copy — sign and return to HR. {org_name} payroll file.")
            + "</body></html>")

    from weasyprint import HTML
    try:
        return await asyncio.to_thread(lambda: HTML(string=html).write_pdf())
    except Exception as e:
        logger.error(f"Payslip PDF failed: {e}")
        raise HTTPException(status_code=500, detail="PDF generation failed")


@router.get("/payslips/{payslip_id}/pdf")
async def payslip_pdf(payslip_id: str, fx_target: Optional[str] = None,
                      fx_rate: Optional[float] = None,
                      current_user: dict = Depends(get_current_user)):
    """Server-rendered payslip PDF. Access: HR/Director+/Admin + the owning staff member."""
    # iter351 — HR/director access is campus-scoped; the owning staff member
    # always sees their own payslip regardless of scope.
    p = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0, "staff_id": 1, "location_id": 1, "payroll_location_id": 1})
    if not p:
        raise HTTPException(status_code=404, detail="Payslip not found")
    role = (current_user.get("role") or "").lower()
    is_hr = role in {"admin", "system_admin", "hr", "director", "executive director"}
    if p.get("staff_id") != current_user["id"]:
        if not is_hr:
            raise HTTPException(status_code=403, detail="Not your payslip")
        scope = _hr_scope(current_user)
        allowed = (scope.get("location_id") or {}).get("$in") if isinstance(scope.get("location_id"), dict) else None
        pay_loc = p.get("payroll_location_id") or p.get("location_id")
        if allowed is not None and pay_loc and pay_loc not in allowed:
            raise HTTPException(status_code=404, detail="Payslip not found")
    from routers.finance.fx import resolve_fx
    pdf = await _generate_payslip_pdf_bytes(payslip_id, fx=await resolve_fx(fx_target, fx_rate))
    p_full = await db.hr_payslips.find_one({"id": payslip_id}, {"_id": 0, "staff_name": 1, "period": 1})
    from starlette.responses import StreamingResponse
    import io
    safe_name = ((p_full or {}).get("staff_name") or "staff").replace(" ", "_")[:30]
    filename = f"payslip-{safe_name}-{(p_full or {}).get('period','')}.pdf"
    return StreamingResponse(
        io.BytesIO(pdf),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ========== ONBOARDING CHECKLIST ==========

@router.get("/onboarding/checklist")
async def onboarding_checklist(location_id: Optional[str] = None, current_user: dict = Depends(require_hr)):
    """Per-staff onboarding completeness (contract, salary, chart-account, dept, location)."""
    user_query = {"active": {"$ne": False}, "role": {"$ne": "system_admin"}}
    if location_id:
        user_query["$or"] = [{"location_id": location_id}, {"location_ids": location_id}, {"active_campus_id": location_id}]
    users = await db.users.find(user_query, {
        "_id": 0, "id": 1, "name": 1, "email": 1, "role": 1,
        "department": 1, "location_id": 1, "active_campus_id": 1, "location_ids": 1,
    }).to_list(2000)

    salaries_map = {}
    async for s in db.hr_salaries.find({"status": "active"}, {"_id": 0, "staff_id": 1, "base_salary": 1, "currency": 1, "pay_frequency": 1}):
        salaries_map[s["staff_id"]] = s

    contract_ids = set()
    async for c in db.hr_contracts.find({"status": {"$in": ["signed", "active"]}}, {"_id": 0, "staff_id": 1}):
        contract_ids.add(c["staff_id"])

    account_users = set()
    async for a in db.chart_accounts.find({"active": {"$ne": False}}, {"_id": 0, "assigned_user_ids": 1}):
        for uid in (a.get("assigned_user_ids") or []):
            account_users.add(uid)

    rows = []
    for u in users:
        checks = {
            "has_department": bool(u.get("department")),
            "has_location": bool(u.get("active_campus_id") or u.get("location_id") or (u.get("location_ids") or [])),
            "has_contract": u["id"] in contract_ids,
            "has_salary": u["id"] in salaries_map,
            "has_chart_account": u["id"] in account_users,
        }
        completion_pct = round(sum(1 for v in checks.values() if v) / len(checks) * 100)
        sal = salaries_map.get(u["id"])
        rows.append({
            "staff_id": u["id"],
            "staff_name": u.get("name", ""),
            "email": u.get("email", ""),
            "role": u.get("role", ""),
            "department": u.get("department", ""),
            "location_id": u.get("active_campus_id") or u.get("location_id") or "",
            "checks": checks,
            "completion_pct": completion_pct,
            "salary_summary": f"{sal.get('currency','UGX')} {sal.get('base_salary',0):,.0f} / {sal.get('pay_frequency','monthly')}" if sal else "",
        })
    rows.sort(key=lambda r: (r["completion_pct"], r["staff_name"].lower()))
    return {
        "total": len(rows),
        "fully_onboarded": sum(1 for r in rows if r["completion_pct"] == 100),
        "needs_attention": sum(1 for r in rows if r["completion_pct"] < 100),
        "rows": rows,
    }


# ========== STATUTORY REMITTANCE (iter381) ==========
#
# What has to be paid over to URA / NSSF / the insurer for a period, broken
# down by the person it was withheld from. Filing the return is the point —
# a total with no names behind it can't be defended.

async def _remittance_build(period_from: str, period_to: str, location_id: Optional[str],
                            status: str = "paid") -> dict:
    q: dict = {}
    if status and status != "all":
        q["status"] = status
    if period_from or period_to:
        q["period"] = {}
        if period_from:
            q["period"]["$gte"] = period_from
        if period_to:
            # '2026-03' must still catch '2026-03-09_…' windows inside it.
            q["period"]["$lte"] = period_to + "\uffff"
    if location_id:
        q["$or"] = [{"payroll_location_id": location_id}, {"location_id": location_id}]

    names = {l["id"]: l.get("name", "") async for l in db.locations.find({}, {"_id": 0, "id": 1, "name": 1})}
    lines: dict = {}
    rows = []
    currency = ""
    async for p in db.hr_payslips.find(q, {"_id": 0}):
        currency = currency or (p.get("currency") or "UGX")
        loc = p.get("payroll_location_id") or p.get("location_id") or ""
        for li in (p.get("line_items") or []):
            if li.get("source") != "statutory":
                continue
            ltype = (li.get("type") or "").lower()
            if ltype not in ("deduction", EMPLOYER_TYPE):
                continue
            if ltype == EMPLOYER_TYPE and (li.get("mode") or "employer_cost") == "add_to_pay":
                continue        # paid to the employee, nothing to remit
            amt = round(float(li.get("calculated_amount") or li.get("amount") or 0), 2)
            if amt <= 0:
                continue
            name = li.get("name") or li.get("key") or "Statutory"
            bucket = lines.setdefault(name, {
                "name": name,
                "liability_account_code": li.get("liability_account_code") or DEFAULT_LIABILITY_CODE,
                "employee_withheld": 0.0, "employer_contribution": 0.0, "total": 0.0, "staff_count": 0,
                "staff": {},
            })
            side = "employee_withheld" if ltype == "deduction" else "employer_contribution"
            bucket[side] += amt
            bucket["total"] += amt
            per = bucket["staff"].setdefault(p.get("staff_id") or p.get("id"), {
                "staff_name": p.get("staff_name") or "—", "employee_withheld": 0.0,
                "employer_contribution": 0.0, "total": 0.0,
            })
            per[side] += amt
            per["total"] += amt
            rows.append({
                "period": p.get("period") or "", "staff_name": p.get("staff_name") or "—",
                "campus": names.get(loc) or loc or "—", "line": name,
                "kind": "Employee withheld" if ltype == "deduction" else "Employer contribution",
                "amount": amt, "liability_account_code": bucket["liability_account_code"],
                "payslip_id": p.get("id"), "status": p.get("status") or "",
                "currency": p.get("currency") or "UGX",
            })
    out_lines = []
    for b in sorted(lines.values(), key=lambda x: -x["total"]):
        staff = sorted(b.pop("staff").values(), key=lambda s: -s["total"])
        out_lines.append({**{k: (round(v, 2) if isinstance(v, float) else v) for k, v in b.items()},
                          "staff_count": len(staff), "staff": staff})
    # iter382 — subtract what has already been paid over, so the report says
    # what is still OWED rather than what was ever accrued.
    paid_q: dict = {"voided": {"$ne": True}}
    if location_id:
        paid_q["location_id"] = location_id
    if period_from:
        paid_q["period_from"] = {"$gte": period_from}
    if period_to:
        paid_q["period_to"] = {"$lte": period_to + "\uffff"}
    remitted: dict = {}
    async for pay in db.payroll_remittances.find(paid_q, {"_id": 0, "lines": 1}):
        for pl in (pay.get("lines") or []):
            remitted[pl.get("name")] = remitted.get(pl.get("name"), 0) + float(pl.get("amount") or 0)
    for l in out_lines:
        l["remitted"] = round(remitted.get(l["name"], 0), 2)
        l["outstanding"] = round(l["total"] - l["remitted"], 2)
    rows.sort(key=lambda r: (r["period"], r["line"], r["staff_name"]), reverse=True)
    return {
        "lines": out_lines,
        "rows": rows,
        "total_employee": round(sum(l["employee_withheld"] for l in out_lines), 2),
        "total_employer": round(sum(l["employer_contribution"] for l in out_lines), 2),
        "total": round(sum(l["total"] for l in out_lines), 2),
        "total_remitted": round(sum(l["remitted"] for l in out_lines), 2),
        "total_outstanding": round(sum(l["outstanding"] for l in out_lines), 2),
        "currency": currency or "UGX",
        "status": status,
        "date_from": period_from or "", "date_to": period_to or "",
        "location_id": location_id or "",
    }


@router.get("/payroll/remittance")
async def payroll_remittance(
    period_from: Optional[str] = Query(None, description="Earliest period label, e.g. 2026-01"),
    period_to: Optional[str] = Query(None, description="Latest period label, e.g. 2026-06"),
    location_id: Optional[str] = None,
    status: str = Query("paid", description="paid | approved | all"),
    current_user: dict = Depends(require_director),
):
    """PAYE / NSSF / insurance owed per period, with who it came from."""
    return await _remittance_build(period_from, period_to, location_id, status)


@router.get("/payroll/remittance.csv")
async def payroll_remittance_csv(
    period_from: Optional[str] = Query(None), period_to: Optional[str] = Query(None),
    location_id: Optional[str] = None, status: str = "paid",
    current_user: dict = Depends(require_director),
):
    import csv
    import io as _io
    from starlette.responses import StreamingResponse
    data = await _remittance_build(period_from, period_to, location_id, status)
    buf = _io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Period", "Staff", "Campus", "Statutory line", "Kind", "Liability account", "Amount", "Currency", "Payslip"])
    for r in data["rows"]:
        w.writerow([r["period"], r["staff_name"], r["campus"], r["line"], r["kind"],
                    r["liability_account_code"], f"{r['amount']:.2f}", r["currency"], r["payslip_id"]])
    w.writerow([])
    w.writerow(["Employee withheld", f"{data['total_employee']:.2f}"])
    w.writerow(["Employer contributions", f"{data['total_employer']:.2f}"])
    w.writerow(["Total to remit", f"{data['total']:.2f}"])
    from routers.reports import branded_filename
    filename = await branded_filename("statutory-remittance", "csv")
    return StreamingResponse(_io.BytesIO(buf.getvalue().encode()), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/payroll/remittance.pdf")
async def payroll_remittance_pdf(
    period_from: Optional[str] = Query(None), period_to: Optional[str] = Query(None),
    location_id: Optional[str] = None, status: str = "paid",
    fx_target: Optional[str] = None, fx_rate: Optional[float] = Query(None),
    current_user: dict = Depends(require_director),
):
    from io import BytesIO
    from starlette.responses import StreamingResponse

    from routers.finance.fx import converter, resolve_fx
    from routers.reports import branded_filename, report_header_html

    data = await _remittance_build(period_from, period_to, location_id, status)
    fx = await resolve_fx(fx_target, fx_rate)
    convert = converter(fx)

    def money(v):
        return f"{convert(v):,.2f}"

    loc_name = "All campuses"
    if location_id:
        loc = await db.locations.find_one({"id": location_id}, {"_id": 0, "name": 1})
        loc_name = (loc or {}).get("name") or location_id

    summary = "".join(
        f'<tr><td><strong>{l["name"]}</strong></td><td>{l["liability_account_code"]}</td>'
        f'<td class="r">{l["staff_count"]}</td><td class="r">{money(l["employee_withheld"])}</td>'
        f'<td class="r">{money(l["employer_contribution"])}</td>'
        f'<td class="r"><strong>{money(l["total"])}</strong></td></tr>'
        + "".join(f'<tr class="sub"><td colspan="3">{s["staff_name"]}</td>'
                  f'<td class="r">{money(s["employee_withheld"])}</td>'
                  f'<td class="r">{money(s["employer_contribution"])}</td>'
                  f'<td class="r">{money(s["total"])}</td></tr>' for s in l["staff"])
        for l in data["lines"]
    ) or '<tr><td colspan="6" class="empty">Nothing withheld in this period.</td></tr>'

    header = await report_header_html("Statutory Remittance", loc_name, data, current_user, fx=fx)
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Statutory Remittance</title>
<style>
  @page {{ size: A4; margin: 14mm; }}
  body {{ font-family:'Helvetica','Arial',sans-serif; color:#0f172a; font-size:9pt; }}
  table {{ width:100%; border-collapse:collapse; }}
  th {{ text-align:left; font-size:7.5pt; text-transform:uppercase; color:#64748b; border-bottom:1px solid #cbd5e1; padding:4px; }}
  td {{ padding:4px; border-bottom:1px solid #f1f5f9; }}
  tr.sub td {{ color:#475569; font-size:8pt; padding-left:14px; }}
  .r {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .empty {{ text-align:center; color:#94a3b8; padding:14px; }}
  .totals {{ margin-top:12px; font-size:10pt; }}
  h2 {{ font-size:10pt; margin:14px 0 6px; }}
</style></head><body>
{header}
<h2>Owed per statutory line ({data["status"]} payslips)</h2>
<table><thead><tr><th>Statutory line</th><th>Liability a/c</th><th class="r">Staff</th>
<th class="r">Withheld from staff</th><th class="r">Employer contribution</th><th class="r">Total to remit</th></tr></thead>
<tbody>{summary}</tbody></table>
<div class="totals">
  <strong>Withheld from staff:</strong> {money(data["total_employee"])} &nbsp;·&nbsp;
  <strong>Employer contributions:</strong> {money(data["total_employer"])} &nbsp;·&nbsp;
  <strong>Total accrued:</strong> {money(data["total"])}<br>
  <strong>Already remitted:</strong> {money(data.get("total_remitted", 0))} &nbsp;·&nbsp;
  <strong>Still outstanding:</strong> {money(data.get("total_outstanding", data["total"]))}
</div>
</body></html>"""
    try:
        from weasyprint import HTML
        pdf_bytes = HTML(string=html).write_pdf()
    except Exception as e:
        logger.error(f"WeasyPrint failed for remittance.pdf: {e}")
        raise HTTPException(status_code=500, detail=f"PDF generation failed: {e}")
    filename = await branded_filename("statutory-remittance")
    return StreamingResponse(BytesIO(pdf_bytes), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ========== REMITTANCE PAYMENTS (iter382) ==========
#
# Paying URA / NSSF / the insurer is the other half of the liability: until it
# is recorded, 2200 Taxes Payable keeps growing and nobody can tell which
# filing has been settled.

@router.post("/payroll/remittance/pay")
async def pay_remittance(data: dict, current_user: dict = Depends(require_director)):
    """Record a remittance payment and clear the liability in the ledger.

    Body: {period_from, period_to, location_id, lines?: [name, …] (default: all
    outstanding), paid_from_account_id (required), date?, reference?, payee?, notes?}

    Posts Dr <liability account per line> / Cr <chosen bank or cash account>.
    """
    account_id = (data.get("paid_from_account_id") or "").strip()
    if not account_id:
        raise HTTPException(status_code=400, detail="Choose the bank or cash account the payment comes from")
    account = await db.finance_chart_of_accounts.find_one(
        {"id": account_id}, {"_id": 0, "id": 1, "code": 1, "name": 1, "type": 1})
    if not account or account.get("type") != "asset":
        raise HTTPException(status_code=400, detail="That is not a bank or cash account")

    period_from = (data.get("period_from") or "").strip()
    period_to = (data.get("period_to") or "").strip()
    location_id = (data.get("location_id") or "").strip() or None
    report = await _remittance_build(period_from, period_to, location_id, data.get("status") or "paid")

    wanted = {n.strip() for n in (data.get("lines") or []) if (n or "").strip()}
    pay_lines = []
    for l in report["lines"]:
        if wanted and l["name"] not in wanted:
            continue
        amount = round(float(l.get("outstanding") or 0), 2)
        if amount <= 0:
            continue
        pay_lines.append({"name": l["name"],
                          "liability_account_code": l["liability_account_code"],
                          "amount": amount})
    if not pay_lines:
        raise HTTPException(status_code=400, detail="Nothing outstanding to remit for that selection")

    total = round(sum(l["amount"] for l in pay_lines), 2)
    date = (data.get("date") or datetime.now(timezone.utc).isoformat())[:10]
    doc = {
        "id": f"rem_{uuid.uuid4().hex[:10]}",
        "date": date,
        "period_from": period_from, "period_to": period_to,
        "location_id": location_id or "",
        "lines": pay_lines,
        "total": total,
        "currency": report.get("currency") or "UGX",
        "paid_from_account_id": account["id"],
        "paid_from_account_name": f"{account['code']} · {account['name']}",
        "payee": (data.get("payee") or "").strip(),
        "reference": (data.get("reference") or "").strip(),
        "notes": (data.get("notes") or "").strip(),
        "created_by": current_user["id"],
        "created_by_name": current_user.get("name", ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    from routers.finance._common import post_journal_entry, get_account_by_code
    je_lines = []
    for l in pay_lines:
        liab = await get_account_by_code(l["liability_account_code"]) or await get_account_by_code(DEFAULT_LIABILITY_CODE)
        if not liab:
            raise HTTPException(
                status_code=400,
                detail=f"Chart of accounts has no {l['liability_account_code']} account to clear — add it in Finance → Chart of Accounts",
            )
        je_lines.append({"account_id": liab["id"], "account_code": liab["code"], "account_name": liab["name"],
                         "debit": float(l["amount"]), "credit": 0, "memo": f"Remittance — {l['name']}"})
    je_lines.append({"account_id": account["id"], "account_code": account["code"], "account_name": account["name"],
                     "debit": 0, "credit": float(total), "memo": "Statutory remittance paid"})
    je = await post_journal_entry(
        date=date,
        description=f"Statutory remittance {period_from or ''}{(' → ' + period_to) if period_to and period_to != period_from else ''}"
                    + (f" — {doc['payee']}" if doc["payee"] else ""),
        lines=je_lines,
        source="payroll_remittance",
        reference=doc["reference"] or doc["id"],
        location_id=location_id or "",
        created_by=current_user["id"],
        created_by_name=current_user.get("name"),
        idempotency_key=f"remittance:{doc['id']}",
    )
    doc["je_id"] = (je or {}).get("id")
    await db.payroll_remittances.insert_one(dict(doc))
    await _audit(current_user["id"], "remit", "payroll_remittance", doc["id"],
                 {"total": total, "lines": [l["name"] for l in pay_lines]})
    return {**doc, "message": f"{doc['currency']} {total:,.2f} recorded as remitted and cleared from the liability"}


@router.get("/payroll/remittance/payments")
async def list_remittance_payments(
    location_id: Optional[str] = None,
    limit: int = Query(50, le=200),
    current_user: dict = Depends(require_director),
):
    """Previous remittance payments — the filing history with references."""
    q: dict = {"voided": {"$ne": True}}
    if location_id:
        q["location_id"] = location_id
    rows = await db.payroll_remittances.find(q, {"_id": 0}).sort("date", -1).to_list(limit)
    return {"payments": rows, "total": round(sum(float(r.get("total") or 0) for r in rows), 2)}
