"""確定申告書の記入値（雑所得＋給与所得）と、年分ごとの規定。"""

from datetime import date

import pytest

from taxreturn.core import statement, tax_return, tax_rules
from taxreturn.core.accounts import IncomeType, Kind
from taxreturn.core.ledger import Ledger, LedgerError, SalarySlip, TransactionDraft, YearSettings

Y = 2026


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


def acc(ledger, code):
    return next(a for a in ledger.accounts() if a.code == code).id


def add(ledger, code, amount, kind=Kind.EXPENSE, cp="", ratio=100, day=date(Y, 5, 1)):
    ledger.add_transaction(TransactionDraft.single(day, kind, acc(ledger, code), amount,
                                                   counterparty=cp, business_ratio=ratio))


# ------------------------------------------------------------- 給与所得控除
@pytest.mark.parametrize("revenue, expected", [
    (0, 0),
    (650_999, 0),
    (651_000, 1_000),
    (1_899_999, 1_249_999),
    (1_920_500, 1_264_000),  # 令和7年分 手引きの設例
    (3_600_000, 2_440_000),
    (6_600_000, 4_840_000),
    (8_500_000, 6_550_000),
    (10_000_000, 8_050_000),
])
def test_salary_income_r7(revenue, expected):
    assert tax_rules.salary_income(2025, revenue) == expected


@pytest.mark.parametrize("revenue, expected", [
    (740_999, 0),  # 令和8・9年分：74万1千円未満は0円
    (741_000, 1_000),
    (2_190_999, 1_450_999),  # 74万1千円〜219万1千円未満は 収入 − 74万円
    # 219万1千円〜220万円未満は定額（令和8年分 年末調整のしかた 3ページ ⑵ハ、確定申告の手引き「給与所得」）
    (2_191_000, 1_451_000),
    (2_192_000, 1_451_000),
    (2_192_999, 1_451_000),
    (2_193_000, 1_453_000),
    (2_195_999, 1_453_000),
    (2_196_000, 1_456_000),
    (2_199_999, 1_456_000),
    (2_200_000, 1_460_000),  # 220万円からは B × 2.8 − 8万円
    (2_320_500, 1_544_000),  # 手引きの設例
    (3_000_000, 2_020_000),
])
def test_salary_income_r8(revenue, expected):
    assert tax_rules.salary_income(2026, revenue) == expected
    assert tax_rules.salary_income(2027, revenue) == expected


def test_rules_by_year():
    assert not tax_rules.rules(2030).known
    assert tax_rules.rules(2030).salary_min_deduction == 740_000


# ------------------------------------------------------------- 設定と源泉徴収票
def test_income_type_defaults_to_misc_other_and_carries_over(ledger):
    assert ledger.year_settings(Y).income_type is IncomeType.MISC_OTHER
    ledger.set_income_type(Y, IncomeType.MISC_BUSINESS)
    assert ledger.year_settings(Y).income_type is IncomeType.MISC_BUSINESS
    assert ledger.year_settings(Y + 1).income_type is IncomeType.MISC_BUSINESS
    # ほかの設定値は残る
    ledger.save_year_settings(YearSettings(Y, 0, 5000, 0, IncomeType.BUSINESS))
    ledger.set_income_type(Y, IncomeType.MISC_OTHER)
    assert ledger.year_settings(Y).closing_inventory == 5000


def test_salary_slip_crud(ledger):
    sid = ledger.add_salary_slip(SalarySlip(None, Y, "北海道大学（TA）", 300_000, 0, 0))
    ledger.add_salary_slip(SalarySlip(None, Y, "コンビニ", 500_000, 3_000, 10_000))
    assert [s.payer for s in ledger.salary_slips(Y)] == ["コンビニ", "北海道大学（TA）"]
    s = ledger.salary_slip(sid)
    ledger.update_salary_slip(SalarySlip(sid, Y, s.payer, 320_000, 0, 0))
    assert ledger.salary_slip(sid).payment == 320_000
    ledger.delete_salary_slip(sid)
    assert len(ledger.salary_slips(Y)) == 1
    assert Y in ledger.years()


def test_salary_year_listed_without_transactions(ledger):
    ledger.add_salary_slip(SalarySlip(None, 2024, "A", 100_000))
    assert 2024 in ledger.years()


@pytest.mark.parametrize("slip, msg", [
    (SalarySlip(None, Y, " ", 1000), "支払者"),
    (SalarySlip(None, Y, "A", 0), "支払金額"),
    (SalarySlip(None, Y, "A", 1000, 2000), "超えて"),
    (SalarySlip(None, Y, "A", 1000, -1), "0円以上"),
])
def test_salary_slip_validation(ledger, slip, msg):
    with pytest.raises(LedgerError, match=msg):
        ledger.add_salary_slip(slip)


def test_misc_year_hides_business_only_accounts(ledger):
    codes = {a.code for a in ledger.accounts(income_type=IncomeType.MISC_OTHER)}
    assert {"stipend", "tuition", "books", "conference"} <= codes
    assert not codes & {"household", "purchases", "wages", "outsourcing", "bad_debts"}
    codes = {a.code for a in ledger.accounts(income_type=IncomeType.BUSINESS)}
    assert {"household", "purchases", "wages"} <= codes


# ------------------------------------------------------------- 確定申告書
@pytest.fixture
def phd(ledger):
    """研究奨励費 年240万円＋TA・バイト、授業料などを経費にする博士学生。"""
    for m in range(1, 13):
        add(ledger, "stipend", 200_000, Kind.INCOME, cp="北海道大学", day=date(Y, m, 25))
    add(ledger, "tuition", 535_800, cp="北海道大学")
    add(ledger, "books", 40_000, cp="書店")
    add(ledger, "conference", 60_000, cp="学会")
    add(ledger, "communication", 60_000, cp="携帯会社", ratio=50)
    ledger.add_salary_slip(SalarySlip(None, Y, "北海道大学（TA）", 400_000, 0, 0))
    ledger.add_salary_slip(SalarySlip(None, Y, "塾", 600_000, 12_000, 0))
    return ledger


def test_phd_return(phd):
    r = tax_return.build(phd, Y)
    assert r.income_type is IncomeType.MISC_OTHER
    assert r.revenue == 2_400_000
    assert r.expenses == 535_800 + 40_000 + 60_000 + 30_000
    assert r.amount("ク") == 2_400_000
    assert r.amount("⑨") == 2_400_000 - 665_800
    assert r.amount("オ") == 1_000_000
    assert r.amount("⑥") == 1_000_000 - 740_000  # 令和8年分の最低保障額
    assert r.amount("⑩") == r.amount("⑨")
    assert r.total_income == r.amount("⑨") + r.amount("⑥") == r.amount("⑫")
    assert r.amount("㊾") == 12_000
    with pytest.raises(KeyError):
        r.amount("キ")
    # 第二表：給与は勤務先ごと、雑は（科目, 支払者）ごと
    assert [(d.kind, d.item, d.payer, d.revenue, d.withholding) for d in r.details] == [
        ("給与", "給料", "塾", 600_000, 12_000),  # 支払金額の大きい順
        ("給与", "給料", "北海道大学（TA）", 400_000, 0),
        ("雑（その他）", "研究奨励費", "北海道大学", 2_400_000, 0),
    ]
    assert r.warnings == [
        "第二表の「所得の内訳」には支払者の法人番号又は所在地も書きます。源泉徴収票の編集で入力してください。",
        "証憑が未添付の取引が 16 件あります。"]


def test_misc_business_uses_ki_and_8(phd):
    phd.set_income_type(Y, IncomeType.MISC_BUSINESS)
    r = tax_return.build(phd, Y)
    assert r.amount("キ") == 2_400_000 and r.amount("⑧") == r.book_income
    assert r.details[-1].kind == "雑（業務）"


def test_business_return_uses_statement(phd):
    phd.save_year_settings(YearSettings(Y, 0, 0, 100_000, IncomeType.BUSINESS))
    r = tax_return.build(phd, Y)
    st = statement.build(phd, Y)
    assert r.amount("ア") == st.amount("④")
    assert r.amount("①") == st.amount("㉑")
    assert all(d.kind == "給与" for d in r.details)


def test_misc_loss_is_zero_and_not_offset(ledger):
    add(ledger, "stipend", 100_000, Kind.INCOME, cp="大学")
    add(ledger, "tuition", 535_800, cp="大学")
    ledger.add_salary_slip(SalarySlip(None, Y, "TA", 900_000))
    r = tax_return.build(ledger, Y)
    assert r.profit == -435_800
    assert r.amount("⑨") == 0
    assert r.total_income == r.amount("⑥") == 160_000
    assert any("相殺できません" in w for w in r.warnings)


def test_family_deduction_not_used_for_misc(ledger):
    add(ledger, "stipend", 1_000_000, Kind.INCOME)
    ledger.save_year_settings(YearSettings(Y, 0, 0, 500_000, IncomeType.MISC_OTHER))
    r = tax_return.build(ledger, Y)
    assert r.amount("⑨") == 1_000_000
    assert any("専従者控除" in w for w in r.warnings)


def test_research_accounts_go_to_blank_lines_in_statement(phd):
    st = statement.build(phd, Y)
    assert st.amount("①") == 2_400_000
    blanks = {ln.label: ln.amount for ln in st.lines if ln.note == "空欄に記入"}
    assert blanks == {"授業料": 535_800, "新聞図書費": 40_000, "学会・研修費": 60_000}
    assert st.amount("⑱") == 665_800


def test_unknown_year_warns(ledger):
    add(ledger, "stipend", 10_000, Kind.INCOME, day=date(2031, 1, 1))
    r = tax_return.build(ledger, 2031)
    assert any("未収録" in w for w in r.warnings)


def test_large_misc_business_revenue_notice(ledger):
    ledger.set_income_type(Y, IncomeType.MISC_BUSINESS)
    add(ledger, "stipend", 3_000_001, Kind.INCOME)
    r = tax_return.build(ledger, Y)
    assert any("300万円" in w and f"{Y + 2}年分" in w for w in r.warnings)
