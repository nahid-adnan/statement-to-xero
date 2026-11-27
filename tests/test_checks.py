import json
from decimal import Decimal

from stx.checks import ERROR, NEEDS_ATTENTION, READY, run_checks, status_for
from stx.models import Statement, to_money


def load(samples_dir, stem):
    data = json.loads((samples_dir / "ground_truth" / f"{stem}.json").read_text())
    return Statement.from_dict(data, source_file=f"{stem}.pdf")


def codes(issues):
    return {i.code for i in issues}


def test_to_money_handles_bank_formats():
    assert to_money("1,234.50") == Decimal("1234.50")
    assert to_money("45.00 DR") == Decimal("-45.00")
    assert to_money("45.00 CR") == Decimal("45.00")
    assert to_money("(12.30)") == Decimal("-12.30")
    assert to_money(12.5) == Decimal("12.50")
    assert to_money("") is None


def test_clean_statement_passes(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-07")
    issues = run_checks(stmt)
    assert issues == []
    assert status_for(issues) == READY


def test_flipped_sign_is_caught_and_named(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-07")
    target = next(t for t in stmt.transactions if t.amount < 0)
    target.amount = -target.amount
    issues = run_checks(stmt)
    assert "SIGN_REVERSED" in codes(issues)
    assert "DOES_NOT_RECONCILE" in codes(issues)
    assert status_for(issues) == NEEDS_ATTENTION


def test_missing_row_is_caught_at_the_right_place(samples_dir):
    stmt = load(samples_dir, "tableland_cu_2026-08")
    dropped = stmt.transactions.pop(10)
    issues = run_checks(stmt)
    mismatch = [i for i in issues if i.code == "BALANCE_MISMATCH"]
    assert len(mismatch) == 1 and mismatch[0].row == 11  # the line after the gap
    assert f"{dropped.amount:,.2f}" in mismatch[0].message


def test_one_error_does_not_cascade(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-09_multipage")
    stmt.transactions[5].amount += Decimal("1.00")
    issues = [i for i in run_checks(stmt) if i.code == "BALANCE_MISMATCH"]
    assert [i.row for i in issues] == [6]


def test_missing_values_block_the_file(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-07")
    stmt.closing_balance = None
    stmt.transactions[0].amount = None
    found = codes(run_checks(stmt))
    assert {"NO_CLOSING_BALANCE", "MISSING_AMOUNT"} <= found


def test_swapped_day_month_is_flagged(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-07")
    t = stmt.transactions[2]
    t.date = t.date.replace(month=t.date.day if t.date.day <= 12 else 1, day=t.date.month)
    assert "DATE_OUTSIDE_PERIOD" in codes(run_checks(stmt))


def test_invented_amount_is_flagged_against_pdf_text(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-07")
    stmt.transactions[0].amount = Decimal("-98765.43")
    issues = run_checks(stmt, source_text="no numbers here")
    assert any(i.code == "AMOUNT_NOT_IN_SOURCE" and i.row == 1 for i in issues)


def test_duplicate_extraction_is_flagged(samples_dir):
    stmt = load(samples_dir, "coral_coast_2026-07")
    stmt.transactions.insert(4, stmt.transactions[3])
    issues = run_checks(stmt)
    assert "POSSIBLE_DUPLICATE" in codes(issues)
    assert any(i.severity == ERROR for i in issues)  # it also breaks the running balance
