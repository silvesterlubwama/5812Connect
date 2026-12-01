# iter437: a deduction can be worked out on what is left after the ones before it.
import sys

sys.path.insert(0, "/app/backend")

from routers.payroll_engine import apply_statutory_lines  # noqa: E402

GROSS = 1_000_000.0


def _lines(*lines):
    return list(lines)


def test_by_default_every_deduction_still_comes_off_the_full_gross():
    out = apply_statutory_lines(_lines(
        {"key": "paye", "name": "PAYE", "type": "deduction", "is_percentage": True, "amount": 20},
        {"key": "nssf", "name": "NSSF", "type": "deduction", "is_percentage": True, "amount": 5},
    ), {}, GROSS, "2026-11")
    assert out["employee_deductions"] == 250_000, "20% + 5% of the gross"
    assert {i["base"] for i in out["items"]} == {"gross"}


def test_a_line_can_be_worked_out_on_what_is_left_after_the_ones_before_it():
    out = apply_statutory_lines(_lines(
        {"key": "paye", "name": "PAYE", "type": "deduction", "is_percentage": True, "amount": 20,
         "order": 1},
        {"key": "sacco", "name": "SACCO savings", "type": "deduction", "is_percentage": True,
         "amount": 10, "base": "after_previous", "order": 2},
    ), {}, GROSS, "2026-11")
    sacco = next(i for i in out["items"] if i["key"] == "sacco")
    assert sacco["base_amount"] == 800_000, "10% of the 800,000 left after PAYE"
    assert sacco["calculated_amount"] == 80_000
    assert out["employee_deductions"] == 280_000
    assert "after earlier deductions" in sacco["details"]


def test_the_order_decides_what_counts_as_before():
    # Same two lines, SACCO first: it then has the whole gross to work on and
    # PAYE still takes its own 20% of gross.
    out = apply_statutory_lines(_lines(
        {"key": "paye", "name": "PAYE", "type": "deduction", "is_percentage": True, "amount": 20,
         "order": 9},
        {"key": "sacco", "name": "SACCO savings", "type": "deduction", "is_percentage": True,
         "amount": 10, "base": "after_previous", "order": 1},
    ), {}, GROSS, "2026-11")
    sacco = next(i for i in out["items"] if i["key"] == "sacco")
    assert sacco["base_amount"] == GROSS
    assert sacco["calculated_amount"] == 100_000
    assert out["employee_deductions"] == 300_000


def test_a_fixed_amount_is_not_changed_by_the_base_it_sits_on():
    out = apply_statutory_lines(_lines(
        {"key": "paye", "name": "PAYE", "type": "deduction", "is_percentage": True, "amount": 30,
         "order": 1},
        {"key": "loan", "name": "Staff loan", "type": "deduction", "amount": 50_000,
         "base": "after_previous", "order": 2},
    ), {}, GROSS, "2026-11")
    loan = next(i for i in out["items"] if i["key"] == "loan")
    assert loan["calculated_amount"] == 50_000
    assert out["employee_deductions"] == 350_000


def test_lines_without_an_order_keep_the_order_they_were_entered_in():
    out = apply_statutory_lines(_lines(
        {"key": "first", "name": "First", "type": "deduction", "is_percentage": True, "amount": 10},
        {"key": "second", "name": "Second", "type": "deduction", "is_percentage": True,
         "amount": 50, "base": "after_previous"},
    ), {}, GROSS, "2026-11")
    second = next(i for i in out["items"] if i["key"] == "second")
    assert second["base_amount"] == 900_000


def test_an_allowance_above_a_deduction_does_not_shrink_its_base():
    out = apply_statutory_lines(_lines(
        {"key": "lunch", "name": "Lunch", "type": "allowance", "amount": 100_000, "order": 1},
        {"key": "sacco", "name": "SACCO", "type": "deduction", "is_percentage": True, "amount": 10,
         "base": "after_previous", "order": 2},
    ), {}, GROSS, "2026-11")
    sacco = next(i for i in out["items"] if i["key"] == "sacco")
    assert sacco["base_amount"] == GROSS, "only deductions already taken reduce the base"
    assert out["pay_additions"] == 100_000
