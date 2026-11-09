from datetime import date

import pytest

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, TransactionDraft
from taxreturn.ui.main_window import MainWindow


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    sales = next(a.id for a in lg.accounts() if a.code == "sales")
    lg.add_transaction(TransactionDraft.single(date(2026, 5, 1), Kind.INCOME, sales, 1_000_000,
                                               counterparty="A社"))
    yield lg
    lg.close()


def test_statement_page_and_exports(qtbot, ledger, tmp_path):
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    win.set_page(win.PAGE_STATEMENT)
    page = win.statement_page
    assert win.title.text() == "収支内訳書"
    assert not win.pdf_button.isHidden() and win.add_button.isHidden()
    assert page.statement.amount("①") == 1_000_000

    page.family_spin.setValue(300_000)
    page._save_settings()
    assert ledger.year_settings(2026).family_deduction == 300_000
    assert page.statement.amount("㉑") == 700_000

    csv_path, pdf_path = tmp_path / "s.csv", tmp_path / "s.pdf"
    page.export_csv(str(csv_path))
    page.export_pdf(str(pdf_path))
    assert "700000" in csv_path.read_text(encoding="utf-8-sig")
    assert pdf_path.read_bytes()[:5] == b"%PDF-"


def test_long_subtitle_wraps_instead_of_overflowing(qtbot, ledger):
    """雑所得の年分の長い副題が、最小幅のウィンドウでも右端からはみ出さず折り返される。"""
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    win.set_page(win.PAGE_STATEMENT)
    win.resize(win.minimumSize())
    win.show()
    qtbot.waitExposed(win)
    sub = win.subtitle
    assert "通常不要" in sub.text()
    assert sub.wordWrap()
    # 副題は年分の選択欄より左に収まり、収まらない分は2行目以降に回る
    assert sub.geometry().right() < win.year_combo.geometry().left()
    assert sub.height() >= 2 * sub.fontMetrics().lineSpacing()
