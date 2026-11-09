"""記入値の金額をクリックでコピーできること（e-Tax への転記用）。"""

from datetime import date

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QTableWidget

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, SalarySlip, TransactionDraft
from taxreturn.ui.main_window import MainWindow
from taxreturn.ui.widgets import AmountLabel

Y = 2026


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    stipend = next(a.id for a in lg.accounts() if a.code == "stipend")
    lg.add_transaction(TransactionDraft.single(date(Y, 4, 25), Kind.INCOME, stipend, 2_400_000,
                                               counterparty="北海道大学"))
    lg.add_salary_slip(SalarySlip(None, Y, "北海道大学（TA）", 123_456, 1_234, 0, ""))
    yield lg
    lg.close()


def _window(qtbot, ledger, page) -> MainWindow:
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(Y))
    win.set_page(page)
    return win


def _label(page, text: str) -> AmountLabel:
    return next(w for w in page.findChildren(AmountLabel) if w.text() == text)


def test_click_amount_copies_digits_only(qtbot, ledger):
    win = _window(qtbot, ledger, MainWindow.PAGE_RETURN)
    lb = _label(win.return_page, "¥2,400,000")
    assert lb.textInteractionFlags() & Qt.TextSelectableByMouse  # テキストとして選ぶこともできる
    QGuiApplication.clipboard().clear()
    qtbot.mouseClick(lb, Qt.LeftButton)
    assert QGuiApplication.clipboard().text() == "2400000"


def test_click_table_amount_copies_digits_only(qtbot, ledger):
    win = _window(qtbot, ledger, MainWindow.PAGE_RETURN)
    # 第二表（所得の内訳）の源泉徴収税額
    table = next(t for t in win.return_page.findChildren(QTableWidget) if t is not win.return_page.slip_table)
    row, col = next((i, j) for i in range(table.rowCount()) for j in range(table.columnCount())
                    if table.item(i, j) and table.item(i, j).text() == "¥1,234")
    QGuiApplication.clipboard().clear()
    table.cellClicked.emit(row, col)
    assert QGuiApplication.clipboard().text() == "1234"
    # 文字の列はコピーしない
    QGuiApplication.clipboard().setText("before")
    table.cellClicked.emit(row, 0)
    assert QGuiApplication.clipboard().text() == "before"


def test_statement_amount_copy(qtbot, ledger):
    win = _window(qtbot, ledger, MainWindow.PAGE_STATEMENT)
    lb = _label(win.statement_page, "¥2,400,000")
    QGuiApplication.clipboard().clear()
    qtbot.mouseClick(lb, Qt.LeftButton, pos=QPoint(2, lb.height() // 2))
    assert QGuiApplication.clipboard().text() == "2400000"
