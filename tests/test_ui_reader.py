"""入力画面の「読み取って入力」（偽の読み取りで確認する）。"""

from datetime import date

import pytest
from PySide6.QtCore import QDate

from taxreturn.core import receipt_reader as rr
from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger
from taxreturn.ui.settings_dialog import SettingsDialog
from taxreturn.ui.transaction_dialog import TransactionDialog


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


@pytest.fixture
def receipt(tmp_path):
    p = tmp_path / "amazon.png"
    p.write_bytes(b"png")
    return p


def acc(ledger, code):
    return next(a.id for a in ledger.accounts() if a.code == code)


class FakeReader:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def read(self, path, accounts):
        self.calls.append(path)
        if self.error:
            raise self.error
        return self.result


def amazon(ledger, notes=()):
    return rr.ReceiptDraft(Kind.EXPENSE, date(2026, 10, 13), "Amazon", 8427, [
        rr.ItemDraft(acc(ledger, "supplies"), "プロテインシェイカー", 840),
        rr.ItemDraft(acc(ledger, "books"), "統計学の教科書", 7587),
    ], list(notes))


def open_dialog(qtbot, ledger, reader, receipt=None):
    dlg = TransactionDialog(ledger, reader_factory=lambda: reader)
    qtbot.addWidget(dlg)
    if receipt is not None:
        dlg.set_evidence_file(receipt)
    return dlg


def test_read_button_needs_evidence(qtbot, ledger, receipt):
    dlg = open_dialog(qtbot, ledger, FakeReader())
    assert dlg.read_button.isHidden()
    dlg.set_evidence_file(receipt)
    assert not dlg.read_button.isHidden() and dlg.read_button.isEnabled()


def test_read_fills_multi_item_draft_and_saves(qtbot, ledger, receipt):
    reader = FakeReader(amazon(ledger))
    dlg = open_dialog(qtbot, ledger, reader, receipt)
    dlg.read_evidence()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert reader.calls == [receipt]
    assert dlg.date_edit.date() == QDate(2026, 10, 13)
    assert dlg.counterparty_edit.text() == "Amazon"
    assert dlg.total_spin.value() == 8427
    assert [(r.account_combo.currentText(), r.description_edit.text(), r.amount_spin.value())
            for r in dlg.lines.rows] == [("消耗品費", "プロテインシェイカー", 840), ("新聞図書費", "統計学の教科書", 7587)]
    assert dlg.read_status.property("tone") == "ok" and "確認" in dlg.read_status.text()
    # 保存は利用者が押したときだけ
    assert ledger.transactions(2026) == []
    dlg._save()
    tx = ledger.transaction(dlg.saved_id)
    assert tx.total == 8427 and len(tx.lines) == 2 and tx.evidence is not None


def test_read_replaces_previous_lines_and_shows_notes(qtbot, ledger, receipt):
    dlg = open_dialog(qtbot, ledger, FakeReader(amazon(ledger, ["合計を調整しました"])), receipt)
    dlg.lines.add_line()
    dlg.lines.add_line()
    dlg.read_evidence()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert len(dlg.lines.rows) == 2
    assert dlg.read_status.property("tone") == "warn" and "合計を調整しました" in dlg.read_status.text()


def test_read_single_item_income(qtbot, ledger, receipt):
    draft = rr.ReceiptDraft(Kind.INCOME, date(2026, 4, 25), "北海道大学", 200_000,
                            [rr.ItemDraft(acc(ledger, "stipend"), "4月分", 200_000)])
    dlg = open_dialog(qtbot, ledger, FakeReader(draft), receipt)
    dlg.read_evidence()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert dlg.kind() is Kind.INCOME
    assert len(dlg.lines.rows) == 1 and dlg.lines.rows[0].account_combo.currentText() == "研究奨励費"
    assert dlg.lines.rows[0].amount_spin.value() == 200_000


def test_read_error_keeps_input(qtbot, ledger, receipt):
    dlg = open_dialog(qtbot, ledger, FakeReader(error=rr.ReadError("API キーが正しくありません。")), receipt)
    dlg.counterparty_edit.setText("手入力")
    dlg.read_evidence()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert "API キー" in dlg.read_status.text() and dlg.read_status.property("tone") == "warn"
    assert dlg.counterparty_edit.text() == "手入力"
    assert dlg.read_button.isEnabled()


def test_unexpected_error_is_shown(qtbot, ledger, receipt):
    dlg = open_dialog(qtbot, ledger, FakeReader(error=ValueError("boom")), receipt)
    dlg.read_evidence()
    qtbot.waitUntil(lambda: not dlg.reading, timeout=3000)
    assert "boom" in dlg.read_status.text()


def test_no_api_key_message(qtbot, ledger, receipt):
    dlg = open_dialog(qtbot, ledger, None, receipt)
    dlg.read_evidence()
    assert not dlg.reading and "設定" in dlg.read_status.text()


def test_settings_dialog_saves_key(qtbot, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    dlg = SettingsDialog(tmp_path)
    qtbot.addWidget(dlg)
    assert dlg.provider() == "anthropic" and not dlg.url_edit.isVisibleTo(dlg)
    dlg.key_edit.setText("  sk-ant-test  ")
    dlg.model_combo.setCurrentIndex(dlg.model_combo.findData("claude-haiku-5-5"))
    dlg._save()
    cfg = rr.load_config(tmp_path)
    assert cfg == {"provider": "anthropic", "setup_done": True,
                   "providers": {"anthropic": {"api_key": "sk-ant-test", "model": "claude-haiku-5-5"}}}
    dlg2 = SettingsDialog(tmp_path)
    qtbot.addWidget(dlg2)
    assert dlg2.key_edit.text() == "sk-ant-test"
    assert dlg2.model() == "claude-haiku-5-5"


def test_settings_dialog_other_providers(qtbot, tmp_path, monkeypatch):
    for env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    rr.save_config(tmp_path, anthropic_api_key="sk-ant-old")  # 古い形式の設定
    dlg = SettingsDialog(tmp_path)
    qtbot.addWidget(dlg)
    assert dlg.key_edit.text() == "sk-ant-old"
    dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("openai"))
    assert dlg.key_edit.text() == "" and dlg.model() == "latest:terra"
    dlg.key_edit.setText("sk-openai")
    dlg.model_combo.setEditText("gpt-new-model")  # 一覧にないモデル名も入力できる
    dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("custom"))
    assert dlg.url_edit.isVisibleTo(dlg)
    dlg.url_edit.setText("http://localhost:11434/v1")
    dlg.model_combo.setEditText("qwen-vl")
    dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("openai"))
    assert dlg.key_edit.text() == "sk-openai" and dlg.model() == "gpt-new-model"  # 切り替えても入力は残る
    dlg.local_only_check.setChecked(False)  # 外部の AI を使うので送信を許可する
    dlg._save()
    cfg = rr.load_config(tmp_path)
    assert cfg["provider"] == "openai" and "anthropic_api_key" not in cfg and cfg["local_only"] is False
    assert cfg["providers"] == {
        "anthropic": {"api_key": "sk-ant-old"},
        "openai": {"api_key": "sk-openai", "model": "gpt-new-model"},
        "custom": {"model": "qwen-vl", "base_url": "http://localhost:11434/v1"},
    }
    reader = rr.default_reader(tmp_path)
    assert isinstance(reader, rr.OpenAICompatibleReader)
    assert (reader.model, reader.base_url, reader.api_key) == ("gpt-new-model", "https://api.openai.com/v1", "sk-openai")
