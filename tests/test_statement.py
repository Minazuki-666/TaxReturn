import csv
from datetime import date

import pytest

from taxreturn.core import statement
from taxreturn.core.accounts import Category, Kind
from taxreturn.core.depreciation import Method
from taxreturn.core.export import safe_cell, to_html, write_csv
from taxreturn.core.ledger import AssetDraft, Ledger, LedgerError, LineDraft, TransactionDraft, YearSettings


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


def acc(ledger, code):
    return next(a for a in ledger.accounts() if a.code == code).id


def add(ledger, code, amount, kind=Kind.EXPENSE, cp="", ratio=100, desc="", day=date(2026, 5, 1)):
    ledger.add_transaction(TransactionDraft.single(day, kind, acc(ledger, code), amount,
                                                   counterparty=cp, business_ratio=ratio, description=desc))


@pytest.fixture
def sample(ledger):
    add(ledger, "sales", 3_000_000, Kind.INCOME, cp="A社")
    add(ledger, "sales", 1_000_000, Kind.INCOME, cp="B社")
    add(ledger, "household", 20_000, Kind.INCOME)
    add(ledger, "purchases", 500_000, cp="問屋")
    add(ledger, "rent", 1_200_000, cp="大家", ratio=50, desc="自宅兼事務所")
    add(ledger, "communication", 96_000, ratio=50)
    add(ledger, "supplies", 30_000)
    add(ledger, "misc", 5_000)
    ledger.add_account("研修費", Category.EXPENSE)
    add(ledger, "misc", 1, day=date(2025, 1, 1))  # 別の年分は入らない
    ledger.add_transaction(TransactionDraft.single(date(2026, 6, 1), Kind.EXPENSE,
                                                   next(a.id for a in ledger.accounts() if a.name == "研修費"), 40_000))
    ledger.add_asset(AssetDraft("ノートPC", date(2026, 4, 1), 240_000, Method.STRAIGHT, 4, quantity="1台"))
    ledger.save_year_settings(YearSettings(2026, opening_inventory=100_000, closing_inventory=80_000,
                                           family_deduction=500_000))
    return ledger


def test_page1_values(sample):
    st = statement.build(sample, 2026)
    assert st.amount("①") == 4_000_000
    assert st.amount("②") == 20_000
    assert st.amount("④") == 4_020_000
    assert st.amount("⑦") == 600_000
    assert st.amount("⑨") == 520_000
    assert st.amount("⑩") == 3_500_000
    assert st.amount("⑬") == 45_000  # 240,000 × 0.250 × 9/12
    assert st.amount("⑮") == 600_000
    # その他の経費：通信費 48,000 + 消耗品費 30,000 + 研修費 40,000 + 雑費 5,000
    assert st.amount("⑰") == 123_000
    assert st.amount("⑱") == 45_000 + 600_000 + 123_000
    assert st.amount("⑲") == 3_500_000 - 768_000
    assert st.amount("㉑") == 3_500_000 - 768_000 - 500_000


def test_form_order_and_custom_account(sample):
    st = statement.build(sample, 2026)
    labels = [ln.label for ln in st.lines if ln.section == "経費"]
    assert labels[:6] == ["給料賃金", "外注工賃", "減価償却費", "貸倒金", "地代家賃", "利子割引料"]
    assert labels.index("研修費") == labels.index("雑費") - 1
    assert labels[-2:] == ["小計", "経費計"]


def test_page2_tables(sample):
    st = statement.build(sample, 2026)
    d = st.depreciation[0]
    assert (d.name, d.acquired, d.rate, d.months, d.expensed, d.closing) == (
        "ノートPC", "2026年4月", "0.250", "9/12", 45_000, 195_000)
    assert [(r.name, r.amount) for r in st.sales] == [("A社", 3_000_000), ("B社", 1_000_000)]
    assert [(r.name, r.detail, r.amount, r.expensed) for r in st.rents] == [
        ("大家", "自宅兼事務所", 1_200_000, 600_000)]
    assert st.purchases[0].name == "問屋"


def test_opening_inventory_defaults_to_previous_closing(ledger):
    ledger.save_year_settings(YearSettings(2025, closing_inventory=70_000))
    assert ledger.year_settings(2026).opening_inventory == 70_000
    with pytest.raises(LedgerError):
        ledger.save_year_settings(YearSettings(2026, family_deduction=-1))


def test_warnings(ledger):
    ledger.add_transaction(TransactionDraft(date(2026, 3, 1), Kind.EXPENSE,
                                            [LineDraft(acc(ledger, "fixed_asset"), 300_000)]))
    st = statement.build(ledger, 2026)
    assert any("固定資産台帳" in w for w in st.warnings)
    assert any("未添付" in w for w in st.warnings)


def test_csv_export(sample, tmp_path):
    path = tmp_path / "out.csv"
    write_csv(statement.build(sample, 2026), path)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel 用の BOM
    rows = list(csv.reader(path.open(encoding="utf-8-sig")))
    assert ["所得金額", "㉑", "所得金額", "2232000", "⑲−⑳"] in rows
    assert any(r[:1] == ["ノートPC"] for r in rows)


def test_html_export(sample):
    h = to_html(statement.build(sample, 2026))
    assert "2026年分 収支内訳書" in h
    assert "2,232,000" in h
    assert "ノートPC" in h


@pytest.mark.parametrize("value, expected", [
    ("=HYPERLINK(\"http://x\")", "'=HYPERLINK(\"http://x\")"),
    ("+1+2", "'+1+2"),
    ("-2+3", "'-2+3"),
    ("@SUM(A1)", "'@SUM(A1)"),
    ("-", "-"),  # 1文字だけなら数式にならない
    ("ノートPC", "ノートPC"),
    (-1200, -1200),  # 数値はそのまま
])
def test_csv_cells_are_not_formulas(value, expected):
    assert safe_cell(value) == expected


def test_csv_export_escapes_formula_names(ledger, tmp_path):
    ledger.add_asset(AssetDraft("=cmd|'/c calc'!A1", date(2026, 4, 1), 240_000, Method.STRAIGHT, 4))
    path = tmp_path / "out.csv"
    write_csv(statement.build(ledger, 2026), path)
    rows = list(csv.reader(path.open(encoding="utf-8-sig")))
    assert any(r[:1] == ["'=cmd|'/c calc'!A1"] for r in rows)
