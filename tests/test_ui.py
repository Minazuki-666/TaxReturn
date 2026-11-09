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


def set_row(row, *, account="消耗品費", description="コピー用紙", amount=None, ratio=100):
    row.account_combo.setCurrentIndex(row.account_combo.findText(account))
    row.description_edit.setText(description)
    if amount is not None:
        row.amount_spin.setValue(amount)
    row.ratio_spin.setValue(ratio)


def fill(dlg, *, account="消耗品費", amount=1100, ratio=100, counterparty="文具店"):
    dlg.date_edit.setDate(date(2026, 4, 1))
    dlg.kind_segment.set_value(Kind.EXPENSE)
    dlg.counterparty_edit.setText(counterparty)
    dlg.total_spin.setValue(amount)
    set_row(dlg.lines.rows[0], account=account, ratio=ratio)


def test_single_line_follows_total(qtbot, ledger, tmp_path):
    receipt = tmp_path / "r.png"
    receipt.write_bytes(b"png")
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, account="通信費", amount=5000, ratio=60)
    assert dlg.lines.rows[0].amount_spin.value() == 5000
    assert dlg.lines.rows[0].amount_spin.isHidden()
    assert dlg.lines.booked_total_label.text() == "¥3,000"
    dlg.set_evidence_file(receipt)
    dlg._save()
    tx = ledger.transaction(dlg.saved_id)
    assert (tx.account_label, tx.booked_amount, tx.evidence.original_name) == ("通信費", 3000, "r.png")


def test_split_multi_item_receipt(qtbot, ledger):
    """Amazon の注文（2品目、合計 8,427円）を1取引・2明細で登録する。"""
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, amount=8427, counterparty="Amazon")
    set_row(dlg.lines.rows[0], description="プロテインシェイカー", amount=840)
    second = dlg.lines.add_line()
    assert second.amount_spin.value() == 8427 - 840  # 残りが入る
    set_row(second, description="ワイヤレスイヤホン", ratio=50)
    assert "合計と一致" in dlg.lines.status_label.text()
    dlg._save()
    tx = ledger.transaction(dlg.saved_id)
    assert tx.total == 8427
    assert [ln.amount for ln in tx.lines] == [840, 7587]
    assert tx.booked_amount == 840 + 3793


def test_mismatch_blocks_save(qtbot, ledger, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, amount=1000)
    set_row(dlg.lines.rows[0], amount=600)
    row = dlg.lines.add_line()
    row.amount_spin.setValue(300)
    assert "不足 ¥100" in dlg.lines.status_label.text()
    dlg._save()
    assert warnings and "一致しません" in warnings[0]
    assert ledger.transactions(2026) == []


def test_remove_line_returns_to_single(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, amount=1000)
    row = dlg.lines.add_line()
    dlg.lines.remove_line(row)
    assert len(dlg.lines.rows) == 1
    assert dlg.lines.rows[0].amount_spin.value() == 1000


def test_edit_loads_lines(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, amount=1000)
    set_row(dlg.lines.rows[0], amount=400)
    set_row(dlg.lines.add_line(), account="荷造運賃", description="送料")
    dlg._save()
    edit = TransactionDialog(ledger, ledger.transaction(dlg.saved_id))
    qtbot.addWidget(edit)
    assert [r.amount_spin.value() for r in edit.lines.rows] == [400, 600]
    assert edit.lines.rows[1].account_combo.currentText() == "荷造運賃"
    assert edit.total_spin.value() == 1000


def test_depreciation_not_offered(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    combo = dlg.lines.rows[0].account_combo
    names = [combo.itemText(i) for i in range(combo.count())]
    assert "減価償却費" not in names and "消耗品費" in names
    dlg.kind_segment.set_value(Kind.INCOME)
    names = [combo.itemText(i) for i in range(combo.count())]
    # 初期設定の所得区分は雑所得（その他）なので、事業でしか使わない「家事消費」は出さない
    assert names == ["研究奨励費", "売上（収入）金額", "その他の収入"]


def test_business_year_offers_business_accounts(qtbot, ledger):
    from datetime import date

    from taxreturn.core.accounts import IncomeType

    ledger.set_income_type(date.today().year, IncomeType.BUSINESS)
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    combo = dlg.lines.rows[0].account_combo
    names = [combo.itemText(i) for i in range(combo.count())]
    assert "仕入金額" in names and "給料賃金" in names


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
    qtbot.addWidget(dlg)
    fill(dlg)
    dlg._save()
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    assert win.transactions_page.model.rowCount() == 1
    assert win.transactions_page.expense_card.value.text() == "¥1,100"
    assert win.transactions_page.evidence_card.value.text() == "0 / 1 件"
    assert "未添付が 1 件" in win.transactions_page.evidence_card.hint.text()


def test_main_window_shows_multi_line(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    fill(dlg, amount=1000, counterparty="Amazon")
    set_row(dlg.lines.rows[0], description="シェイカー", amount=400)
    set_row(dlg.lines.add_line(), account="荷造運賃", description="送料")
    dlg._save()
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    assert win.transactions_page.proxy.index(0, 2).data() == "消耗品費 ほか1科目"
    assert win.transactions_page.proxy.index(0, 3).data().startswith("［2品目］")
    win.transactions_page.search.setText("送料")
    assert win.transactions_page.proxy.rowCount() == 1


def test_search_and_kind_filter(qtbot, ledger):
    for account, desc in (("消耗品費", "コピー用紙"), ("通信費", "携帯電話")):
        dlg = TransactionDialog(ledger)
        qtbot.addWidget(dlg)
        fill(dlg, account=account)
        dlg.lines.rows[0].description_edit.setText(desc)
        dlg._save()
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    assert win.transactions_page.proxy.rowCount() == 2
    win.transactions_page.search.setText("携帯")
    assert win.transactions_page.proxy.rowCount() == 1
    assert win.transactions_page.proxy.index(0, 2).data() == "通信費"
    win.transactions_page.search.setText("")
    win.transactions_page.kind_segment.set_value(Kind.INCOME)
    assert win.transactions_page.proxy.rowCount() == 0
    assert win.transactions_page.stack.currentWidget() is win.transactions_page.no_match


def test_empty_state(qtbot, ledger):
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    assert win.transactions_page.stack.currentWidget() is win.transactions_page.empty


def test_theme_applies(qtbot):
    from PySide6.QtWidgets import QApplication

    from taxreturn.ui import theme

    app = QApplication.instance()
    old = app.styleSheet()
    try:
        assert theme.apply(app, dark=True) is theme.DARK
        assert theme.DARK.bg in app.styleSheet()
        assert theme.apply(app, dark=False) is theme.LIGHT
    finally:
        app.setStyleSheet(old)


def test_dropping_executable_is_refused(qtbot, ledger, tmp_path):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    exe = tmp_path / "領収書.pdf.exe"
    exe.write_bytes(b"MZ")
    dlg.set_evidence_file(exe)
    assert dlg.evidence_file() is None
    assert "証憑にできません" in dlg.read_status.text()
    pdf = tmp_path / "領収書.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    dlg.auto_read = False
    dlg.set_evidence_file(pdf)
    assert dlg.evidence_file() == pdf
