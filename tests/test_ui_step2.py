from datetime import date

import pytest

from taxreturn.core.accounts import Kind
from taxreturn.core.depreciation import Method
from taxreturn.core.ledger import AssetDraft, Ledger, LineDraft, TransactionDraft
from taxreturn.ui.asset_dialog import AssetDialog
from taxreturn.ui.main_window import MainWindow
from taxreturn.ui.transaction_dialog import TransactionDialog


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


def acc(ledger, code):
    return next(a for a in ledger.accounts() if a.code == code).id


def buy_pc(ledger):
    return ledger.add_transaction(TransactionDraft(
        date(2026, 10, 20), Kind.EXPENSE,
        [LineDraft(acc(ledger, "fixed_asset"), 250_000, "ノートPC")], counterparty="家電店"))


def test_asset_dialog_prefills_from_purchase(qtbot, ledger):
    tx = buy_pc(ledger)
    dlg = AssetDialog(ledger, purchase_tx_id=tx)
    qtbot.addWidget(dlg)
    assert dlg.name_edit.text() == "ノートPC"
    assert dlg.cost_spin.value() == 250_000
    assert dlg.acquired_edit.date().toPython() == date(2026, 10, 20)
    dlg.life_spin.setValue(4)
    assert dlg.preview.rowCount() == 5
    assert dlg.preview.item(0, 3).text() == "¥15,625"
    dlg._save()
    a = ledger.asset(dlg.saved_id)
    assert a.transaction_id == tx and a.useful_life == 4


def test_asset_dialog_class_hint(qtbot, ledger):
    dlg = AssetDialog(ledger)
    qtbot.addWidget(dlg)
    dlg.cost_spin.setValue(80_000)
    assert "10万円未満" in dlg.class_label.text()
    dlg.cost_spin.setValue(150_000)
    dlg.method_segment.set_value(Method.LUMP3)
    assert not dlg.life_spin.isEnabled()
    assert [dlg.preview.item(i, 3).text() for i in range(3)] == ["¥50,000"] * 3


def test_transaction_dialog_asset_hint(qtbot, ledger):
    dlg = TransactionDialog(ledger)
    qtbot.addWidget(dlg)
    row = dlg.lines.rows[0]
    row.account_combo.setCurrentIndex(row.account_combo.findText("固定資産の購入"))
    dlg.total_spin.setValue(50_000)
    assert "10万円未満" in dlg.lines.asset_hint.text()
    dlg.total_spin.setValue(250_000)
    assert "固定資産台帳" in dlg.lines.asset_hint.text()


def test_pages_and_breakdown(qtbot, ledger):
    tx = buy_pc(ledger)
    ledger.add_asset(AssetDraft("ノートPC", date(2026, 10, 20), 250_000, Method.STRAIGHT, 4,
                                transaction_id=tx))
    ledger.add_transaction(TransactionDraft.single(date(2026, 3, 1), Kind.EXPENSE,
                                                   acc(ledger, "supplies"), 4_375))
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    assert win.transactions_page.expense_card.value.text() == "¥20,000"
    assert "減価償却費 ¥15,625" in win.transactions_page.expense_card.hint.text()

    win.set_page(win.PAGE_ASSETS)
    assert win.title.text() == "固定資産"
    assert win.assets_page.model.rowCount() == 1
    assert win.assets_page.dep_card.value.text() == "¥15,625"
    assert not win.assets_page.notice.isVisible()

    win.set_page(win.PAGE_BREAKDOWN)
    assert win.add_button.isHidden()
    rows = win.breakdown_page.rows()
    assert [(r.account.name, r.amount) for r in rows] == [("減価償却費", 15_625), ("消耗品費", 4_375)]
    win.breakdown_page.order_segment.set_value("amount")
    assert win.breakdown_page.rows()[0].account.name == "減価償却費"


def test_unregistered_purchase_notice(qtbot, ledger):
    buy_pc(ledger)
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(2026))
    win.set_page(win.PAGE_ASSETS)
    assert not win.assets_page.notice.isHidden()
    assert "1 件" in win.assets_page.notice_label.text()
