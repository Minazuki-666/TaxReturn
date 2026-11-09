"""給与の入力の画面：取引画面からの案内・確認、源泉徴収票の読み取り、法人番号又は所在地。"""

from datetime import date

import pytest
from PySide6.QtWidgets import QDialog

from taxreturn.core import receipt_reader as rr
from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, SalarySlip
from taxreturn.ui import transaction_dialog as td
from taxreturn.ui.main_window import MainWindow
from taxreturn.ui.salary_slip_dialog import SalarySlipDialog
from taxreturn.ui.transaction_dialog import TransactionDialog
from test_ui_reader import receipt  # noqa: F401

Y = 2026


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


class SlipReader:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def read_slip(self, path):
        self.calls.append(path)
        if self.error:
            raise self.error
        return self.result


def slip_draft(**over):
    values = dict(year=Y, payer="国立大学法人北海道大学", payer_ref="1234567890123",
                  payment=412_000, withholding=1_200, social_insurance=0, notes=[])
    values.update(over)
    return rr.SlipDraft(**values)


def income_dialog(qtbot, ledger, cp="塾", desc="アルバイト代", amount=50_000):
    dlg = TransactionDialog(ledger, default_year=Y)
    qtbot.addWidget(dlg)
    dlg.kind_segment.set_value(Kind.INCOME)
    dlg.counterparty_edit.setText(cp)
    dlg.total_spin.setValue(amount)
    dlg.lines.rows[0].description_edit.setText(desc)
    return dlg


# ------------------------------------------------------------------ 取引画面
def test_income_shows_salary_hint(qtbot, ledger):
    dlg = TransactionDialog(ledger, default_year=Y)
    qtbot.addWidget(dlg)
    assert dlg.salary_hint.isHidden()
    dlg.kind_segment.set_value(Kind.INCOME)
    assert not dlg.salary_hint.isHidden() and "源泉徴収票" in dlg.salary_hint_label.text()
    dlg.kind_segment.set_value(Kind.EXPENSE)
    assert dlg.salary_hint.isHidden()


def test_saving_salary_like_income_asks(qtbot, ledger, monkeypatch):
    asked = []
    monkeypatch.setattr(td, "ask_salary", lambda parent, word: asked.append(word) or "cancel")
    dlg = income_dialog(qtbot, ledger)
    dlg._save()
    assert asked == ["アルバイト"] and dlg.saved_id is None and ledger.transactions(Y) == []

    monkeypatch.setattr(td, "ask_salary", lambda parent, word: "slip")
    dlg._save()
    assert dlg.salary_requested and dlg.result() == QDialog.Rejected and ledger.transactions(Y) == []

    dlg = income_dialog(qtbot, ledger)
    monkeypatch.setattr(td, "ask_salary", lambda parent, word: "save")
    dlg._save()
    assert dlg.saved_id is not None
    # 「このまま保存」した取引は、言葉が変わらなければ編集しても聞かない
    monkeypatch.setattr(td, "ask_salary", lambda parent, word: pytest.fail("asked again"))
    dlg2 = TransactionDialog(ledger, ledger.transaction(dlg.saved_id))
    qtbot.addWidget(dlg2)
    dlg2.total_spin.setValue(60_000)
    dlg2.lines.rows[0].amount_spin.setValue(60_000)
    dlg2._save()
    assert ledger.transaction(dlg.saved_id).total == 60_000


def test_stipend_is_not_asked(qtbot, ledger, monkeypatch):
    monkeypatch.setattr(td, "ask_salary", lambda parent, word: pytest.fail("should not ask"))
    dlg = income_dialog(qtbot, ledger, cp="JST", desc="研究奨励費 4月分")
    dlg._save()
    assert dlg.saved_id is not None


def test_read_salary_document_warns(qtbot, ledger, receipt):  # noqa: F811
    stipend = next(a.id for a in ledger.accounts() if a.code == "other_income")
    draft = rr.ReceiptDraft(Kind.INCOME, date(Y, 12, 1), "塾", 412_000,
                            [rr.ItemDraft(stipend, "", 412_000)], salary=True)

    class Reader:
        def read(self, path, accounts):
            return draft

    dlg = TransactionDialog(ledger, reader_factory=lambda: Reader())
    qtbot.addWidget(dlg)
    dlg.set_evidence_file(receipt)
    dlg.read_evidence()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert "源泉徴収票の入力へ" in dlg.read_status.text()
    assert not dlg.salary_hint.isHidden() and dlg.salary_hint_label.property("tone") == "warn"
    dlg.switch_to_salary()
    assert dlg.salary_requested and dlg.salary_file() == receipt


def test_main_window_switches_to_slip_input(qtbot, ledger, receipt, monkeypatch):  # noqa: F811
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    seen = {}

    def fill(dlg: SalarySlipDialog):
        qtbot.addWidget(dlg)
        seen["file"], seen["year"] = dlg.file, dlg.year
        dlg.payer_edit.setText("塾")
        dlg.payment_spin.setValue(600_000)
        dlg._save()
        return QDialog.Accepted

    monkeypatch.setattr(SalarySlipDialog, "exec", fill)
    win.open_salary_slip(2025, receipt)
    assert win.pages.currentIndex() == win.PAGE_RETURN
    assert seen == {"file": receipt, "year": 2025}
    assert [s.payer for s in ledger.salary_slips(2025)] == ["塾"]
    assert win.current_year() == 2025


# ------------------------------------------------------------------ 源泉徴収票の画面
def test_slip_dialog_reads_file(qtbot, ledger, receipt):  # noqa: F811
    reader = SlipReader(slip_draft())
    dlg = SalarySlipDialog(ledger, Y, reader_factory=lambda: reader)
    qtbot.addWidget(dlg)
    assert dlg.read_button.isHidden()
    dlg.set_file(receipt)
    dlg.read_file()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert reader.calls == [receipt]
    assert (dlg.payer_edit.text(), dlg.payer_ref_edit.text(), dlg.payment_spin.value(),
            dlg.withholding_spin.value()) == ("国立大学法人北海道大学", "1234567890123", 412_000, 1_200)
    assert dlg.read_status.property("tone") == "ok"
    assert ledger.salary_slips(Y) == []  # 保存は利用者が押したときだけ
    dlg._save()
    s = ledger.salary_slips(Y)[0]
    assert (s.payer_ref, s.payment, s.withholding) == ("1234567890123", 412_000, 1_200)


def test_slip_dialog_read_notes_and_other_year(qtbot, ledger, receipt):  # noqa: F811
    reader = SlipReader(slip_draft(year=2025, notes=["印字が薄い"]))
    dlg = SalarySlipDialog(ledger, Y, reader_factory=lambda: reader, file=receipt)  # ファイルを渡すとすぐ読む
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: not dlg.reading and bool(reader.calls), timeout=3000)
    qtbot.waitUntil(lambda: dlg.payment_spin.value() == 412_000, timeout=3000)
    assert dlg.read_status.property("tone") == "warn"
    assert "2025年分" in dlg.read_status.text() and "印字が薄い" in dlg.read_status.text()


def test_slip_dialog_read_error_and_no_reader(qtbot, ledger, receipt):  # noqa: F811
    dlg = SalarySlipDialog(ledger, Y, reader_factory=lambda: SlipReader(error=rr.ReadError("API キーが正しくありません。")))
    qtbot.addWidget(dlg)
    dlg.set_file(receipt)
    dlg.read_file()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert "API キー" in dlg.read_status.text() and dlg.read_button.isEnabled()
    dlg = SalarySlipDialog(ledger, Y, reader_factory=lambda: None)
    qtbot.addWidget(dlg)
    dlg.set_file(receipt)
    dlg.read_file()
    assert "設定" in dlg.read_status.text()


def test_slip_dialog_edits_payer_ref(qtbot, ledger):
    sid = ledger.add_salary_slip(SalarySlip(None, Y, "塾", 600_000))
    dlg = SalarySlipDialog(ledger, Y, ledger.salary_slip(sid))
    qtbot.addWidget(dlg)
    dlg.payer_ref_edit.setText("123")
    dlg._save()
    assert "13桁" in dlg.error_label.text()
    dlg.payer_ref_edit.setText("札幌市中央区")
    dlg._save()
    assert ledger.salary_slip(sid).payer_ref == "札幌市中央区"


def test_return_page_warns_salary_in_ledger(qtbot, ledger):
    other = next(a.id for a in ledger.accounts() if a.code == "other_income")
    from taxreturn.core.ledger import TransactionDraft
    ledger.add_transaction(TransactionDraft.single(date(Y, 12, 25), Kind.INCOME, other, 600_000,
                                                   counterparty="塾", description="バイト代"))
    win = MainWindow(ledger)
    qtbot.addWidget(win)
    win.year_combo.setCurrentIndex(win.year_combo.findData(Y))
    win.set_page(win.PAGE_RETURN)
    texts = [w.text() for w in win.return_page.warnings_card.findChildren(type(win.title))]
    assert any("給与のような取引" in t for t in texts)
