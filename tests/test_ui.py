from datetime import date

import pytest
from PySide6.QtWidgets import QMessageBox

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger
from taxreturn.ui.main_window import MainWindow
from taxreturn.ui.transaction_dialog import TransactionDialog


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


def fill(dlg, *, account="消耗品費", amount=1100, ratio=100):
    dlg.date_edit.setDate(date(2026, 4, 1))
    dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData(Kind.EXPENSE.value))
    dlg.account_combo.setCurrentIndex(dlg.account_combo.findText(account))
    dlg.description_edit.setText("コピー用紙")
    dlg.counterparty_edit.setText("文具店")
    dlg.amount_spin.setValue(amount)
    dlg.ratio_spin.setValue(ratio)


def test_dialog_adds_transaction_with_evidence(qtbot, ledger, tmp_path):
    receipt = tmp_path / "r.png"
    receipt.write_bytes(b"png")
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, account="通信費", amount=5000, ratio=60)
    assert dlg.booked_label.text() == "3,000 円"
    dlg.set_evidence_file(receipt)
    dlg._save()
    tx = ledger.transaction(dlg.saved_id)
    assert (tx.account.name, tx.booked_amount, tx.evidence.original_name) == ("通信費", 3000, "r.png")


def test_depreciation_not_offered(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    names = [dlg.account_combo.itemText(i) for i in range(dlg.account_combo.count())]
    assert "減価償却費" not in names and "消耗品費" in names
    dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData(Kind.INCOME.value))
    names = [dlg.account_combo.itemText(i) for i in range(dlg.account_combo.count())]
    assert names == ["売上（収入）金額", "家事消費", "その他の収入"]


def test_duplicate_evidence_shows_error_and_keeps_dialog(qtbot, ledger, tmp_path, monkeypatch):
    receipt = tmp_path / "r.png"
    receipt.write_bytes(b"png")
    first = TransactionDialog(ledger)
    qtbot.addWidget(first)
    fill(first)
    first.set_evidence_file(receipt)
    first._save()

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    second = TransactionDialog(ledger)
    qtbot.addWidget(second)
    fill(second)
    second.set_evidence_file(receipt)
    second._save()
    assert warnings and "すでに別の取引" in warnings[0]
    assert second.result() == 0  # 閉じていない
    assert len(ledger.transactions(2026)) == 1


def test_main_window_lists_and_summarises(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    fill(dlg)
    dlg._save()
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    assert win.model.rowCount() == 1
    assert "支出合計 1,100 円" in win.summary_label.text()
    assert "証憑なし 1 件" in win.summary_label.text()
