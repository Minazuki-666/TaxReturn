"""設定画面のうち読み取り以外の項目（自動読み取り・テーマ・保存先・バックアップ）。"""

import sqlite3
import zipfile
from datetime import date

import pytest
from PySide6.QtCore import QSettings

from taxreturn.core import backup
from taxreturn.core import receipt_reader as rr
from taxreturn.core.ledger import Ledger
from taxreturn.ui import app_settings, theme
from taxreturn.ui.settings_dialog import SettingsDialog
from taxreturn.ui.transaction_dialog import TransactionDialog


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


@pytest.fixture(autouse=True)
def isolated_qsettings(tmp_path, monkeypatch):
    ini = str(tmp_path / "app.ini")
    monkeypatch.setattr(app_settings, "_qsettings", lambda: QSettings(ini, QSettings.IniFormat))
    for env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env, raising=False)


def dialog(qtbot, ledger):
    dlg = SettingsDialog(ledger.data_dir, ledger=ledger)
    qtbot.addWidget(dlg)
    return dlg


def test_theme_and_auto_read_are_saved(qtbot, qapp, ledger):
    dlg = dialog(qtbot, ledger)
    assert dlg.theme_combo.currentData() == "system" and not dlg.auto_read_check.isChecked()
    dlg.theme_combo.setCurrentIndex(dlg.theme_combo.findData("dark"))
    dlg.auto_read_check.setChecked(True)
    dlg._save()
    cfg = rr.load_config(ledger.data_dir)
    assert cfg["theme"] == "dark" and cfg["auto_read"] is True
    assert theme.tokens() is theme.DARK  # その場で反映
    dlg2 = dialog(qtbot, ledger)
    assert dlg2.theme_combo.currentData() == "dark" and dlg2.auto_read_check.isChecked()
    dlg2.theme_combo.setCurrentIndex(dlg2.theme_combo.findData("light"))
    dlg2.auto_read_check.setChecked(False)
    dlg2._save()
    cfg = rr.load_config(ledger.data_dir)
    assert cfg["theme"] == "light" and "auto_read" not in cfg
    assert theme.tokens() is theme.LIGHT
    assert theme.dark_for("dark", qapp) and not theme.dark_for("light", qapp)


class CountingReader:
    def __init__(self):
        self.calls = 0

    def read(self, path, accounts):
        self.calls += 1
        raise rr.ReadError("x")


def test_auto_read_on_evidence(qtbot, ledger, tmp_path):
    img = tmp_path / "r.png"
    img.write_bytes(b"")
    reader = CountingReader()
    dlg = TransactionDialog(ledger, reader_factory=lambda: reader, auto_read=True)
    qtbot.addWidget(dlg)
    dlg.set_evidence_file(img)
    qtbot.waitUntil(lambda: not dlg.reading)
    assert reader.calls == 1
    # AI が未設定なら、自動読み取りでは何も表示しない
    dlg2 = TransactionDialog(ledger, reader_factory=lambda: None, auto_read=True)
    qtbot.addWidget(dlg2)
    dlg2.set_evidence_file(img)
    assert not dlg2.read_status.isVisibleTo(dlg2)
    # 既定は設定ファイルに従う（未設定なら自動では読まない）
    dlg3 = TransactionDialog(ledger, reader_factory=lambda: reader)
    qtbot.addWidget(dlg3)
    dlg3.set_evidence_file(img)
    assert reader.calls == 1


def test_change_data_dir(qtbot, ledger, tmp_path):
    dlg = dialog(qtbot, ledger)
    new = tmp_path / "cloud"
    new.mkdir()
    dlg.choose_data_dir(new)
    assert "新しい帳簿" in dlg.dir_note.text()
    assert app_settings.saved_data_dir() is None  # 保存を押すまでは変えない
    dlg._save()
    assert app_settings.saved_data_dir() == new
    dlg2 = dialog(qtbot, ledger)
    dlg2.choose_data_dir(ledger.data_dir)
    assert "帳簿を開きます" in dlg2.dir_note.text()
    app_settings.set_saved_data_dir(None)
    assert app_settings.saved_data_dir() is None


def test_backup_contains_db_and_evidence_but_not_keys(qtbot, ledger, tmp_path):
    ev = ledger.data_dir / Ledger.EVIDENCE_DIR / "2026" / "a.jpg"
    ev.parent.mkdir(parents=True)
    ev.write_bytes(b"jpeg")
    rr.save_provider(ledger.data_dir, "openai", api_key="sk-secret")
    dlg = dialog(qtbot, ledger)
    result = dlg.make_backup(tmp_path / "out" / backup.default_name(date(2026, 11, 9)))
    assert result.path.name == "TaxReturn-backup-20261109.zip" and result.files == 2
    with zipfile.ZipFile(result.path) as z:
        names = z.namelist()
        assert set(names) == {"ledger.sqlite3", "evidence/2026/a.jpg", "README.txt"}
        assert b"sk-secret" not in b"".join(z.read(n) for n in names)
        z.extract("ledger.sqlite3", tmp_path / "restore")
    con = sqlite3.connect(tmp_path / "restore" / "ledger.sqlite3")
    assert con.execute("PRAGMA user_version").fetchone()[0] == 6
    con.close()
    assert "前回のバックアップ" in dlg.backup_status.text()
    assert "last_backup" in rr.load_config(ledger.data_dir)
    # 展開したフォルダはそのまま帳簿として開ける
    restored = Ledger(tmp_path / "restore")
    assert len(restored.accounts()) == len(ledger.accounts())
    restored.close()


def test_backup_refuses_inside_data_dir(ledger):
    with pytest.raises(ValueError, match="外に"):
        backup.create_backup(ledger, ledger.data_dir / "b.zip")


def test_first_run_asks_for_own_key(qtbot, ledger):
    from taxreturn.ui.settings_dialog import needs_first_run

    assert needs_first_run(ledger.data_dir)
    dlg = SettingsDialog(ledger.data_dir, ledger=ledger, first_run=True)
    qtbot.addWidget(dlg)
    assert dlg.windowTitle() == "はじめに" and not dlg.more.isVisibleTo(dlg)
    dlg.key_edit.setText("sk-ant-mine")
    dlg._save()
    assert rr.api_key(ledger.data_dir) == "sk-ant-mine"
    assert rr.provider_settings(ledger.data_dir, "anthropic") == {"api_key": "sk-ant-mine"}
    assert not needs_first_run(ledger.data_dir)


def test_first_run_skip_is_remembered(qtbot, ledger):
    from taxreturn.ui.settings_dialog import needs_first_run

    dlg = SettingsDialog(ledger.data_dir, ledger=ledger, first_run=True)
    qtbot.addWidget(dlg)
    dlg.reject()  # あとで設定する
    assert rr.api_key(ledger.data_dir) is None
    assert not needs_first_run(ledger.data_dir)
    # 通常の設定画面ではキャンセルしても何も保存しない
    rr.save_config(ledger.data_dir, setup_done=None)
    dlg2 = dialog(qtbot, ledger)
    assert dlg2.more.isVisibleTo(dlg2)
    dlg2.reject()
    assert needs_first_run(ledger.data_dir)


def test_first_run_not_shown_with_env_key(ledger, monkeypatch):
    from taxreturn.ui.settings_dialog import needs_first_run

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert needs_first_run(ledger.data_dir)  # 外部送信しない設定（初期値）では使えないので案内する
    rr.save_config(ledger.data_dir, local_only=False)
    assert not needs_first_run(ledger.data_dir)


def test_main_window_shows_first_run(qtbot, ledger, monkeypatch):
    from taxreturn.ui import settings_dialog
    from taxreturn.ui.main_window import MainWindow

    shown = []
    monkeypatch.setattr(settings_dialog.SettingsDialog, "exec", lambda self: shown.append(self.first_run))
    w = MainWindow(ledger)
    qtbot.addWidget(w)
    w.show_first_run()
    assert shown == [True]
    rr.save_config(ledger.data_dir, setup_done=True)
    w.show_first_run()
    assert shown == [True]


def test_theme_icons_exist_for_combo_arrow_and_check():
    import re

    for t in (theme.LIGHT, theme.DARK):
        css = theme.stylesheet(t)
        paths = re.findall(r'url\("([^"]+)"\)', css)
        names = {p.rsplit("/", 1)[-1] for p in paths}
        assert {"arrow.svg", "check.svg"} <= names
        for p in paths:
            text = open(p, encoding="utf-8").read()
            assert text.startswith("<svg") and (t.muted in text or t.on_primary in text)



def test_local_only_checkbox(qtbot, ledger):
    dlg = dialog(qtbot, ledger)
    assert dlg.local_only_check.isChecked()  # 初期値はオン
    assert dlg.send_note.isVisibleTo(dlg)  # Anthropic は外部なので注意を出す
    dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("custom"))
    dlg.url_edit.setText("http://localhost:11434/v1")
    assert not dlg.send_note.isVisibleTo(dlg)
    dlg.url_edit.setText("https://openrouter.ai/api/v1")
    assert dlg.send_note.isVisibleTo(dlg)
    dlg.local_only_check.setChecked(False)
    assert not dlg.send_note.isVisibleTo(dlg)
    dlg._save()
    assert rr.load_config(ledger.data_dir)["local_only"] is False and not rr.local_only(ledger.data_dir)
    dlg2 = dialog(qtbot, ledger)
    assert not dlg2.local_only_check.isChecked()
    dlg2.local_only_check.setChecked(True)
    dlg2._save()
    assert "local_only" not in rr.load_config(ledger.data_dir) and rr.local_only(ledger.data_dir)


def test_cli_provider_hides_key(qtbot, ledger):
    dlg = dialog(qtbot, ledger)
    dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("claude_code"))
    assert not dlg.key_edit.isVisibleTo(dlg) and "claude" in dlg.provider_hint.text()
    assert dlg.model() == "" and dlg.model_combo.count() == 4
    dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("anthropic"))
    assert dlg.key_edit.isVisibleTo(dlg) and dlg.model() == "latest:sonnet"


# ------------------------------------------------------------------ API キーの保存先
def test_api_key_goes_to_os_keyring(tmp_path, os_keyring):
    from taxreturn.core import receipt_reader as rr

    rr.save_provider(tmp_path, "openai", api_key="sk-secret", model="gpt-6-luna")
    assert os_keyring.data[("TaxReturn", "openai")] == "sk-secret"
    assert "sk-secret" not in rr.config_path(tmp_path).read_text(encoding="utf-8")
    assert rr.api_key(tmp_path, "openai") == "sk-secret"
    assert rr.provider_settings(tmp_path, "openai")["model"] == "gpt-6-luna"
    rr.save_provider(tmp_path, "openai", api_key="", model="gpt-6-luna")  # 空にすると消える
    assert ("TaxReturn", "openai") not in os_keyring.data


def test_plain_keys_are_migrated(tmp_path, os_keyring):
    from taxreturn.core import receipt_reader as rr

    rr.save_config(tmp_path, anthropic_api_key="sk-ant-old",
                   providers={"gemini": {"api_key": "AIza-x", "model": "gemini-flash-latest"}})
    assert rr.migrate_keys(tmp_path) == 2
    text = rr.config_path(tmp_path).read_text(encoding="utf-8")
    assert "sk-ant-old" not in text and "AIza-x" not in text
    assert rr.api_key(tmp_path, "anthropic") == "sk-ant-old"
    assert rr.api_key(tmp_path, "gemini") == "AIza-x"
    assert rr.provider_settings(tmp_path, "gemini")["model"] == "gemini-flash-latest"
    assert rr.migrate_keys(tmp_path) == 0


def test_without_os_keyring_keys_stay_in_config(tmp_path):
    from taxreturn.core import receipt_reader as rr

    rr.save_provider(tmp_path, "openai", api_key="sk-secret")
    assert rr.migrate_keys(tmp_path) == 0
    assert rr.api_key(tmp_path, "openai") == "sk-secret"
