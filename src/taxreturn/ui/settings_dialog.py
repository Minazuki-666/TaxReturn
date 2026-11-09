"""設定：証憑の読み取りに使う Claude API のキーとモデル。"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from taxreturn.core import receipt_reader
from taxreturn.ui.widgets import button, label

MODELS = (
    ("claude-opus-5-5", "Claude Opus 5.5（精度重視・既定）"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5（速さと費用のバランス）"),
    ("claude-haiku-5-5", "Claude Haiku 5.5（最も安い）"),
)


class SettingsDialog(QDialog):
    def __init__(self, data_dir: Path, parent: QWidget | None = None):
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.setWindowTitle("設定")
        self.setMinimumWidth(560)
        cfg = receipt_reader.load_config(self.data_dir)

        self.key_edit = QLineEdit(placeholderText="sk-ant-…")
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setText(cfg.get("anthropic_api_key", ""))
        self.show_key = button("表示", "ghost")
        self.show_key.setCheckable(True)
        self.show_key.toggled.connect(
            lambda on: self.key_edit.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_key)

        self.model_combo = QComboBox()
        for model_id, name in MODELS:
            self.model_combo.addItem(name, model_id)
        current = cfg.get("model") or receipt_reader.DEFAULT_MODEL
        idx = self.model_combo.findData(current)
        if idx < 0:
            self.model_combo.addItem(current, current)
            idx = self.model_combo.count() - 1
        self.model_combo.setCurrentIndex(idx)

        env_note = label("", "cardHint")
        env_note.setWordWrap(True)
        if os.environ.get("ANTHROPIC_API_KEY"):
            env_note.setText("環境変数 ANTHROPIC_API_KEY が設定されているため、そちらが優先されます。")
        env_note.setVisible(bool(env_note.text()))

        save = button("保存", "primary")
        save.clicked.connect(self._save)
        cancel = button("キャンセル", "ghost")
        cancel.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(cancel)
        footer.addWidget(save)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(8)
        lay.addWidget(label("設定", "pageTitle"))
        lay.addSpacing(8)
        lay.addWidget(label("証憑の読み取り（Claude API）", "sectionTitle"))
        hint = label(
            "「読み取って入力」を使うには Anthropic の API キーが必要です（https://console.anthropic.com で発行）。"
            "読み取りのたびに証憑の画像・PDF が Anthropic に送られ、API の利用料がかかります。"
            "キーはデータフォルダの config.json に保存されます。", "cardHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addSpacing(6)
        lay.addWidget(label("API キー", "fieldLabel"))
        lay.addLayout(key_row)
        lay.addWidget(env_note)
        lay.addSpacing(6)
        lay.addWidget(label("モデル", "fieldLabel"))
        lay.addWidget(self.model_combo)
        lay.addSpacing(14)
        lay.addLayout(footer)

    def _save(self) -> None:
        model = self.model_combo.currentData()
        receipt_reader.save_config(
            self.data_dir,
            anthropic_api_key=self.key_edit.text().strip() or None,
            model=None if model == receipt_reader.DEFAULT_MODEL else model,
        )
        self.accept()
