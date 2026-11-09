"""設定：証憑の読み取りに使う AI の提供元・API キー・モデル。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from taxreturn.core import receipt_reader as rr
from taxreturn.ui.widgets import button, label


class SettingsDialog(QDialog):
    """提供元を切り替えると、その提供元のキー・モデル・URL を表示する（入力途中の値は提供元ごとに保つ）。"""

    def __init__(self, data_dir: Path, parent: QWidget | None = None):
        super().__init__(parent)
        self.data_dir = Path(data_dir)
        self.setWindowTitle("設定")
        self.setMinimumWidth(580)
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

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)  # 一覧にない新しいモデルも入力できる
        self.url_label = label("API の URL", "fieldLabel")
        self.url_edit = QLineEdit(placeholderText="例：https://openrouter.ai/api/v1、http://localhost:11434/v1")

        self.provider_hint = label("", "cardHint")
        self.provider_hint.setWordWrap(True)
        self.provider_hint.setOpenExternalLinks(True)
        self.env_note = label("", "cardHint")
        self.env_note.setWordWrap(True)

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
        lay.addWidget(label("証憑の読み取り（AI）", "sectionTitle"))
        hint = label(
            "「読み取って入力」は、証憑の画像・PDF を下で選んだ会社の AI に送って読み取ります。"
            "API の利用料はその会社に支払います。キーはデータフォルダの config.json に保存されます。", "cardHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addSpacing(6)
        lay.addWidget(label("使う AI", "fieldLabel"))
        lay.addWidget(self.provider_combo)
        lay.addWidget(self.provider_hint)
        lay.addSpacing(4)
        lay.addWidget(self.url_label)
        lay.addWidget(self.url_edit)
        lay.addWidget(label("API キー", "fieldLabel"))
        lay.addLayout(key_row)
        lay.addWidget(self.env_note)
        lay.addSpacing(4)
        lay.addWidget(label("モデル", "fieldLabel"))
        lay.addWidget(self.model_combo)
        lay.addSpacing(14)
        lay.addLayout(footer)

        self.provider_combo.currentIndexChanged.connect(lambda _i: self._show_provider(self.provider()))
        self.provider_combo.setCurrentIndex(self.provider_combo.findData(rr.provider_id(self.data_dir)))
        self._show_provider(self.provider())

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
        if custom:
            self.provider_hint.setText(
                "OpenAI の Chat Completions と同じ形式の API（OpenRouter、手元の Ollama など）を使います。"
                "画像の入力と JSON スキーマでの出力に対応したモデルを指定してください。")
        else:
            self.provider_hint.setText(f'API キーは <a href="{p.key_page}">{p.key_page}</a> で発行できます。'
                                       "モデル欄には一覧にないモデル名も入力できます。")
        env = rr.env_key(pid)
        self.env_note.setText(f"環境変数 {p.env} が設定されているため、そちらが優先されます。" if env else "")
        self.env_note.setVisible(bool(env))

    def _save(self) -> None:
        self._keep_inputs()
        current = self.provider()
        for pid, v in self.values.items():
            rr.save_provider(self.data_dir, pid, api_key=v.get("api_key"), model=v.get("model"),
                             base_url=v.get("base_url"), select=pid == current)
        self.accept()
