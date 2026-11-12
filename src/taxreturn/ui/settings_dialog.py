"""設定：証憑の読み取り（AI の提供元・API キー・モデル）、表示、データの保存先とバックアップ。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import backup, keystore
from taxreturn.core import receipt_reader as rr
from taxreturn.core.ledger import Ledger
from taxreturn.ui import app_settings, theme
from taxreturn.ui.widgets import button, label


class SettingsDialog(QDialog):
    """提供元を切り替えると、その提供元のキー・モデル・URL を表示する（入力途中の値は提供元ごとに保つ）。"""

    def __init__(self, data_dir: Path, parent: QWidget | None = None, ledger: Ledger | None = None,
                 first_run: bool = False):
        """first_run: 初回起動時の案内として、読み取りに使う AI の項目だけを出す。"""
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.ledger = ledger
        self.first_run = first_run
        self.setWindowTitle("はじめに" if first_run else "設定")
        self.setMinimumWidth(600)
        cfg = rr.load_config(self.data_dir)
        # 提供元ごとの入力値（保存前の編集も含む）
        self.values = {pid: rr.provider_settings(self.data_dir, pid) for pid in rr.PROVIDERS}
        self._shown: str | None = None

        self.provider_combo = QComboBox()
        for p in rr.PROVIDERS.values():
            self.provider_combo.addItem(p.label, p.id)

        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.show_key = button("表示", "ghost")
        self.show_key.setCheckable(True)
        self.show_key.toggled.connect(
            lambda on: self.key_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_key)
        self.key_label = label("API キー", "fieldLabel")

        self.local_only_check = QCheckBox("証憑を外部に送信しない（この PC やネットワーク内の AI だけで読み取る）")
        self.local_only_check.setChecked(rr.local_only(self.data_dir))
        self.local_only_check.toggled.connect(lambda _on: self._update_send_note())
        self.send_note = label("", "cardHint")
        self.send_note.setWordWrap(True)
        self.send_note.setProperty("tone", "warn")

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)  # 一覧にない新しいモデルも入力できる
        self.url_label = label("API の URL", "fieldLabel")
        self.url_edit = QLineEdit(placeholderText="例：http://localhost:11434/v1（Ollama）、https://openrouter.ai/api/v1")
        self.url_edit.textChanged.connect(lambda _t: self._update_send_note())

        self.provider_hint = label("", "cardHint")
        self.provider_hint.setWordWrap(True)
        self.provider_hint.setOpenExternalLinks(True)
        self.env_note = label("", "cardHint")
        self.env_note.setWordWrap(True)

        self.auto_read_check = QCheckBox("証憑を入れたらすぐに読み取る（「読み取って入力」を押さなくてよい）")
        self.auto_read_check.setChecked(bool(cfg.get("auto_read")))

        self.theme_combo = QComboBox()
        for key, name in theme.THEMES:
            self.theme_combo.addItem(name, key)
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(cfg.get("theme") or "system")))

        self.data_dir_label = label(str(self.data_dir), "cardHint")
        self.data_dir_label.setWordWrap(True)
        self.data_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        open_dir = button("開く", "ghost")
        open_dir.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.data_dir))))
        change_dir = button("保存先を変更…", "ghost")
        change_dir.clicked.connect(self.choose_data_dir)
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.data_dir_label, 1)
        dir_row.addWidget(open_dir)
        dir_row.addWidget(change_dir)
        self.new_dir: Path | None = None
        self.dir_note = label("", "cardHint")
        self.dir_note.setWordWrap(True)
        self.dir_note.setVisible(False)

        self.backup_button = button("バックアップを作成…", "ghost")
        self.backup_button.clicked.connect(self.make_backup)
        self.backup_button.setEnabled(ledger is not None)
        self.backup_status = label("", "cardHint")
        self.backup_status.setWordWrap(True)
        self._show_last_backup(cfg.get("last_backup"))
        backup_row = QHBoxLayout()
        backup_row.addWidget(self.backup_button)
        backup_row.addWidget(self.backup_status, 1)

        save = button("保存して始める" if first_run else "保存", "primary")
        save.clicked.connect(self._save)
        cancel = button("あとで設定する" if first_run else "キャンセル", "ghost")
        cancel.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(cancel)
        footer.addWidget(save)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(26, 22, 26, 8)
        lay.setSpacing(8)
        if first_run:
            lay.addWidget(label("ようこそ", "pageTitle"))
            welcome = label(
                "はじめに、証憑（レシート・領収書）の読み取りに使う AI を設定してください。"
                "初期設定では証憑を外部に送信しません（この PC などで動く AI だけを使います）。"
                "Claude・OpenAI・Gemini を使う場合はチェックを外し、あなた自身の API キーを登録してください"
                "（利用料はあなたのアカウントに請求されます）。Claude Code・Codex ならキーは不要です。"
                "読み取りを使わない場合は「あとで設定する」を押してください（左下の「設定」からいつでも登録できます）。",
                "cardHint")
            welcome.setWordWrap(True)
            lay.addWidget(welcome)
        else:
            lay.addWidget(label("設定", "pageTitle"))
        lay.addSpacing(8)
        lay.addWidget(label("証憑の読み取り（AI）", "sectionTitle"))
        hint = label(
            "「読み取って入力」は、証憑の画像・PDF を下で選んだ会社の AI に送って読み取ります。"
            "API の利用料はその会社に支払います。"
            + ("キーは OS の資格情報ストア（Windows の資格情報マネージャー・Mac のキーチェーン）に保存されます。"
               if keystore.available() else "キーはデータフォルダの config.json に保存されます。"), "cardHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addSpacing(6)
        lay.addWidget(self.local_only_check)
        lay.addSpacing(4)
        lay.addWidget(label("使う AI", "fieldLabel"))
        lay.addWidget(self.provider_combo)
        lay.addWidget(self.provider_hint)
        lay.addWidget(self.send_note)
        lay.addSpacing(4)
        lay.addWidget(self.url_label)
        lay.addWidget(self.url_edit)
        lay.addWidget(self.key_label)
        lay.addLayout(key_row)
        lay.addWidget(self.env_note)
        lay.addSpacing(4)
        lay.addWidget(label("モデル", "fieldLabel"))
        lay.addWidget(self.model_combo)
        lay.addWidget(self.auto_read_check)

        # 表示・データの項目（初回の案内では出さない）
        self.more = QWidget()
        lay_main = lay
        lay = QVBoxLayout(self.more)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addSpacing(14)
        lay.addWidget(label("表示", "sectionTitle"))
        lay.addWidget(label("テーマ", "fieldLabel"))
        lay.addWidget(self.theme_combo)

        lay.addSpacing(14)
        lay.addWidget(label("データ", "sectionTitle"))
        dir_hint = label(
            "帳簿と証憑はこのフォルダに保存されます。帳簿や領収書は申告後も5〜7年の保存が必要な場合があるため、"
            "ときどきバックアップを作成して別の場所（USB メモリやクラウド）に保管してください。"
            "バックアップは暗号化されないため、BitLocker（Windows）や FileVault（Mac）で暗号化した場所、"
            "または暗号化に対応したクラウドに置いてください。", "cardHint")
        dir_hint.setWordWrap(True)
        lay.addWidget(dir_hint)
        lay.addWidget(label("保存先", "fieldLabel"))
        lay.addLayout(dir_row)
        lay.addWidget(self.dir_note)
        lay.addWidget(label("バックアップ", "fieldLabel"))
        lay.addLayout(backup_row)
        lay = lay_main
        lay.addWidget(self.more)
        self.more.setVisible(not first_run)
        lay.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll, 1)
        footer.setContentsMargins(26, 8, 26, 20)
        outer.addLayout(footer)
        self.resize(640, 700 if first_run else 760)

        self.provider_combo.currentIndexChanged.connect(lambda _i: self._show_provider(self.provider()))
        self.provider_combo.setCurrentIndex(self.provider_combo.findData(rr.provider_id(self.data_dir)))
        self._show_provider(self.provider())

    def reject(self) -> None:
        if self.first_run:  # 「あとで設定する」：次の起動からは案内しない
            rr.save_config(self.data_dir, setup_done=True)
        super().reject()

    def provider(self) -> str:
        return self.provider_combo.currentData()

    def model(self) -> str:
        text = self.model_combo.currentText().strip()
        idx = self.model_combo.findText(text)
        return self.model_combo.itemData(idx) if idx >= 0 else text

    def _keep_inputs(self) -> None:
        if self._shown is not None:
            self.values[self._shown] = {"api_key": self.key_edit.text().strip(), "model": self.model(),
                                        "base_url": self.url_edit.text().strip()}

    def _show_provider(self, pid: str) -> None:
        self._keep_inputs()
        self._shown = pid
        p = rr.PROVIDERS[pid]
        v = self.values.get(pid, {})
        self.key_edit.setPlaceholderText(p.key_hint)
        self.key_edit.setText(v.get("api_key", ""))
        self.model_combo.clear()
        for model_id, name in p.models:
            self.model_combo.addItem(f"{name}{'・既定' if model_id == p.default_model else ''}", model_id)
        current = v.get("model") or p.default_model
        idx = self.model_combo.findData(current)
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)
        else:
            self.model_combo.setEditText(current)
        custom = pid == "custom"
        self.url_label.setVisible(custom)
        self.url_edit.setVisible(custom)
        self.url_edit.setText(v.get("base_url", ""))
        for w in (self.key_label, self.key_edit, self.show_key):
            w.setVisible(not p.is_cli)
        if custom:
            self.provider_hint.setText(
                "OpenAI の Chat Completions と同じ形式の API（手元の Ollama・LM Studio、OpenRouter など）を使います。"
                "画像の入力と JSON スキーマでの出力に対応したモデルを指定してください。")
        elif p.is_cli:
            self.provider_hint.setText(
                f"この PC にインストールした {p.command} コマンドで読み取ります。API キーは不要で、"
                f"{'Claude' if pid == 'claude_code' else 'ChatGPT'} のサブスクリプションの範囲で使えます。"
                f'事前にターミナルで {p.command} を一度起動してログインしてください'
                f'（<a href="{p.key_page}">導入方法</a>）。'
                + ("<br>※ Codex は、証憑のほかにこの PC のファイルも読める状態で動きます（書き換えはしません）。"
                   "読み取らせたくないファイルがある PC では、ほかの AI を使ってください。" if pid == "codex" else ""))
        else:
            self.provider_hint.setText(f'API キーは <a href="{p.key_page}">{p.key_page}</a> で発行できます。'
                                       "「最新版（自動）」を選ぶと、読み取りのたびにその系統の最新モデルを使います。"
                                       "一覧にないモデル名も入力できます。")
        env = rr.env_key(pid) if p.env else None
        self.env_note.setText(f"環境変数 {p.env} が設定されているため、そちらが優先されます。" if env else "")
        self.env_note.setVisible(bool(env))
        self._update_send_note()

    def _update_send_note(self) -> None:
        pid = self.provider()
        url = self.url_edit.text().strip() if pid == "custom" else None
        blocked = self.local_only_check.isChecked() and rr.sends_outside(pid, url)
        if blocked:
            self.send_note.setText(
                "「外部に送信しない」がオンのため、この AI では読み取れません。使うにはチェックを外してください"
                "（証憑の画像がこの会社のサーバーに送られます）。" if pid != "custom" else
                "「外部に送信しない」がオンのため、この PC かネットワーク内の URL（例：http://localhost:11434/v1）"
                "だけ使えます。")
        self.send_note.setVisible(blocked)

    # ------------------------------------------------------------ データ
    def _show_last_backup(self, stamp: str | None) -> None:
        if stamp:
            self.backup_status.setText(f"前回のバックアップ：{stamp}")
        else:
            self.backup_status.setText("まだバックアップを作成していません。")

    def make_backup(self, dest: Path | None = None) -> backup.BackupResult | None:
        if self.ledger is None:
            return None
        if dest is None:
            name, _ = QFileDialog.getSaveFileName(
                self, "バックアップの保存先", str(Path.home() / backup.default_name()), "ZIP (*.zip)")
            if not name:
                return None
            dest = Path(name)
        try:
            result = backup.create_backup(self.ledger, dest)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "バックアップできませんでした", str(e))
            return None
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        rr.save_config(self.data_dir, last_backup=stamp)
        self._show_last_backup(f"{stamp}（{result.files} ファイル、{result.size / 1_000_000:.1f} MB）")
        return result

    def choose_data_dir(self, path: Path | None = None) -> None:
        if path is None:
            name = QFileDialog.getExistingDirectory(self, "データの保存先", str(self.data_dir))
            if not name:
                return
            path = Path(name)
        self.new_dir = path
        has_data = (path / Ledger.DB_NAME).exists()
        self.dir_note.setText(
            f"保存すると、次に起動したときから「{path}」を使います。"
            + ("このフォルダの帳簿を開きます。" if has_data else
               "このフォルダは空なので新しい帳簿になります。今のデータを移すには、"
               "バックアップを作成してこのフォルダに展開してください。"))
        self.dir_note.setVisible(True)

    def _save(self) -> None:
        self._keep_inputs()
        current = self.provider()
        for pid, v in self.values.items():
            rr.save_provider(self.data_dir, pid, api_key=v.get("api_key"), model=v.get("model"),
                             base_url=v.get("base_url"), select=pid == current)
        choice = self.theme_combo.currentData()
        rr.save_config(self.data_dir, local_only=None if self.local_only_check.isChecked() else False,
                       auto_read=True if self.auto_read_check.isChecked() else None,
                       theme=None if choice == "system" else choice)
        rr.save_config(self.data_dir, setup_done=True)
        app = QApplication.instance()
        if app is not None:
            theme.apply(app, theme.dark_for(choice, app))
        if self.new_dir is not None and self.new_dir != self.data_dir:
            app_settings.set_saved_data_dir(self.new_dir)
        self.accept()


def needs_first_run(data_dir: Path) -> bool:
    """初回の案内を出すか：まだ案内しておらず、読み取りの AI も使える状態になっていないとき。"""
    if rr.load_config(data_dir).get("setup_done"):
        return False
    return not rr.reader_ready(data_dir)
