from datetime import date

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from taxreturn.core.accounts import IncomeType, Kind
from taxreturn.core.ledger import Ledger, SalarySlip, TransactionDraft
from taxreturn.ui.main_window import MainWindow
from taxreturn.ui.salary_slip_dialog import SalarySlipDialog
from taxreturn.ui.transaction_dialog import TransactionDialog

Y = 2026


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    stipend = next(a.id for a in lg.accounts() if a.code == "stipend")
    tuition = next(a.id for a in lg.accounts() if a.code == "tuition")
    lg.add_transaction(TransactionDraft.single(date(Y, 4, 25), Kind.INCOME, stipend, 2_400_000,
                                               counterparty="北海道大学"))
    lg.add_transaction(TransactionDraft.single(date(Y, 4, 30), Kind.EXPENSE, tuition, 535_800,
                                               counterparty="北海道大学"))
    yield lg
    lg.close()


def open_return(qtbot, ledger) -> MainWindow:
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(Y))
    win.set_page(win.PAGE_RETURN)
    return win


def test_return_page_shows_misc_income(qtbot, ledger):
    win = open_return(qtbot, ledger)
    page = win.return_page
    assert win.title.text() == "確定申告書"
    assert not win.csv_button.isHidden() and win.add_button.isHidden()
    assert page.type_segment.value() is IncomeType.MISC_OTHER
    assert page.result.amount("ク") == 2_400_000
    assert page.result.amount("⑨") == 2_400_000 - 535_800
    assert page.slip_table.isHidden() and not page.slip_empty.isHidden()


def test_income_type_switch_is_saved(qtbot, ledger):
    win = open_return(qtbot, ledger)
    page = win.return_page
    page.type_segment.set_value(IncomeType.MISC_BUSINESS)
    assert ledger.year_settings(Y).income_type is IncomeType.MISC_BUSINESS
    assert page.result.amount("キ") == 2_400_000
    # 収支内訳書の棚卸高を保存しても所得区分は変わらない
    win.set_page(win.PAGE_STATEMENT)
    win.statement_page.closing_spin.setValue(1000)
    win.statement_page._save_settings()
    assert ledger.year_settings(Y).income_type is IncomeType.MISC_BUSINESS
    assert "通常不要" in win.subtitle.text()


def test_add_edit_delete_salary_slip(qtbot, ledger, monkeypatch):
    win = open_return(qtbot, ledger)
    page = win.return_page

    def fill(dlg: SalarySlipDialog):
        qtbot.addWidget(dlg)
        dlg.payer_edit.setText("北海道大学（TA）")
        dlg.payment_spin.setValue(1_000_000)
        dlg.withholding_spin.setValue(5_000)
        dlg._save()
        return QDialog.Accepted

    monkeypatch.setattr(SalarySlipDialog, "exec", fill)
    sid = page.add_slip()
    assert sid is not None
    assert page.result.amount("オ") == 1_000_000
    assert page.result.amount("⑥") == 260_000
    assert page.result.amount("㊾") == 5_000
    assert not page.slip_table.isHidden()

    page.slip_table.selectRow(0)
    assert page.selected_slip_id() == sid

    def edit(dlg: SalarySlipDialog):
        qtbot.addWidget(dlg)
        assert dlg.payment_spin.value() == 1_000_000
        dlg.payment_spin.setValue(800_000)
        dlg._save()
        return QDialog.Accepted

    monkeypatch.setattr(SalarySlipDialog, "exec", edit)
    page.edit_slip()
    assert page.result.salary_revenue == 800_000

    page.slip_table.selectRow(0)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    page.delete_slip()
    assert ledger.salary_slips(Y) == []


def test_slip_dialog_shows_error(qtbot, ledger):
    dlg = SalarySlipDialog(ledger, Y)
    qtbot.addWidget(dlg)
    dlg._save()
    assert not dlg.error_label.isHidden() and "支払者" in dlg.error_label.text()
    assert ledger.salary_slips(Y) == []


def test_return_exports(qtbot, ledger, tmp_path):
    ledger.add_salary_slip(SalarySlip(None, Y, "塾", 600_000, 12_000))
    win = open_return(qtbot, ledger)
    csv_path, pdf_path = tmp_path / "r.csv", tmp_path / "r.pdf"
    win.return_page.export_csv(str(csv_path))
    win.return_page.export_pdf(str(pdf_path))
    text = csv_path.read_text(encoding="utf-8-sig")
    assert "研究奨励費" in text and "塾" in text and "1864200" in text
    assert pdf_path.read_bytes()[:5] == b"%PDF-"


def test_old_business_account_kept_when_editing(qtbot, ledger):
    """雑所得の年分でも、以前に入力した事業用の科目は編集画面で消えない。"""
    purchases = next(a.id for a in ledger.accounts() if a.code == "purchases")
    tx_id = ledger.add_transaction(TransactionDraft.single(date(Y, 6, 1), Kind.EXPENSE, purchases, 1000))
    dlg = TransactionDialog(ledger, ledger.transaction(tx_id))
    qtbot.addWidget(dlg)
    assert dlg.lines.rows[0].account_combo.currentText() == "仕入金額"
