"""取引の入力・編集ダイアログ。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, LedgerError, Transaction, TransactionDraft, booked_amount

EVIDENCE_FILTER = "証憑ファイル (*.jpg *.jpeg *.png *.heic *.webp *.pdf);;すべてのファイル (*)"


class TransactionDialog(QDialog):
    """取引1件を入力する。OK を押すとその場で帳簿に保存し、失敗したら閉じずにエラーを出す。"""

    def __init__(self, ledger: Ledger, tx: Transaction | None = None, parent: QWidget | None = None,
                 default_year: int | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.tx = tx
        self.saved_id: int | None = None
        # 証憑の変更内容: None=変更なし / Path=新しいファイル / "remove"=外す
        self._evidence_change: Path | str | None = None

        self.setWindowTitle("取引の編集" if tx else "取引の追加")
        self.setAcceptDrops(True)
        self.setMinimumWidth(460)

        self.date_edit = QDateEdit(calendarPopup=True)
        self.date_edit.setDisplayFormat("yyyy/MM/dd")
        self.kind_combo = QComboBox()
        for k in Kind:
            self.kind_combo.addItem(k.label, k.value)  # Qt は str 派生 Enum を str に変換するため値で持つ
        self.account_combo = QComboBox()
        self.description_edit = QLineEdit(placeholderText="例：プリンタ用紙 A4 500枚")
        self.counterparty_edit = QLineEdit(placeholderText="例：〇〇文具店")
        self.amount_spin = QSpinBox(maximum=2_000_000_000, suffix=" 円", singleStep=100)
        self.amount_spin.setGroupSeparatorShown(True)
        self.ratio_spin = QSpinBox(minimum=0, maximum=100, value=100, suffix=" %")
        self.ratio_spin.setToolTip("家事と共用の支出は、事業で使う割合を入れます（家事按分）。")
        self.booked_label = QLabel()
        self.memo_edit = QLineEdit()

        self.evidence_label = QLabel()
        self.evidence_label.setWordWrap(True)
        pick = QPushButton("ファイルを選択…")
        pick.clicked.connect(self._pick_evidence)
        self.remove_evidence_btn = QPushButton("外す")
        self.remove_evidence_btn.clicked.connect(self._remove_evidence)
        ev_row = QHBoxLayout()
        ev_row.addWidget(self.evidence_label, 1)
        ev_row.addWidget(pick)
        ev_row.addWidget(self.remove_evidence_btn)

        form = QFormLayout()
        form.addRow("取引日", self.date_edit)
        form.addRow("取引分類", self.kind_combo)
        form.addRow("科目", self.account_combo)
        form.addRow("摘要", self.description_edit)
        form.addRow("取引先", self.counterparty_edit)
        form.addRow("金額（総額）", self.amount_spin)
        form.addRow("事業割合", self.ratio_spin)
        form.addRow("計上額", self.booked_label)
        form.addRow("メモ", self.memo_edit)
        form.addRow("証憑", ev_row)

        hint = QLabel("レシートや領収書のファイルは、この画面にドラッグ＆ドロップでも添付できます。")
        hint.setStyleSheet("color: gray;")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("キャンセル")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(buttons)

        self.kind_combo.currentIndexChanged.connect(self._reload_accounts)
        self.amount_spin.valueChanged.connect(self._update_booked)
        self.ratio_spin.valueChanged.connect(self._update_booked)

        self._load(tx, default_year)

    # ------------------------------------------------------------------ load
    def _load(self, tx: Transaction | None, default_year: int | None) -> None:
        if tx is None:
            today = QDate.currentDate()
            if default_year and default_year != today.year():
                today = QDate(default_year, 12, 31)
            self.date_edit.setDate(today)
            self.kind_combo.setCurrentIndex(self.kind_combo.findData(Kind.EXPENSE.value))
            self._reload_accounts()
        else:
            d = tx.tx_date
            self.date_edit.setDate(QDate(d.year, d.month, d.day))
            self.kind_combo.setCurrentIndex(self.kind_combo.findData(tx.kind.value))
            self._reload_accounts()
            self.account_combo.setCurrentIndex(self.account_combo.findData(tx.account.id))
            self.description_edit.setText(tx.description)
            self.counterparty_edit.setText(tx.counterparty)
            self.amount_spin.setValue(tx.amount)
            self.ratio_spin.setValue(tx.business_ratio)
            self.memo_edit.setText(tx.memo)
        self._update_booked()
        self._update_evidence_label()

    def _reload_accounts(self) -> None:
        kind = Kind(self.kind_combo.currentData())
        current = self.account_combo.currentData()
        self.account_combo.clear()
        for a in self.ledger.accounts(kind, include_auto=False):
            self.account_combo.addItem(a.name, a.id)
        idx = self.account_combo.findData(current)
        if idx >= 0:
            self.account_combo.setCurrentIndex(idx)

    def _update_booked(self) -> None:
        v = booked_amount(self.amount_spin.value(), self.ratio_spin.value())
        self.booked_label.setText(f"{v:,} 円")

    def _update_evidence_label(self) -> None:
        change = self._evidence_change
        if isinstance(change, Path):
            text = f"{change.name}（保存時に添付）"
        elif change == "remove":
            text = "なし（保存時に外す）"
        elif self.tx is not None and self.tx.evidence is not None:
            text = self.tx.evidence.original_name
        else:
            text = "なし"
        self.evidence_label.setText(text)
        has = isinstance(change, Path) or (
            change is None and self.tx is not None and self.tx.evidence is not None
        )
        self.remove_evidence_btn.setEnabled(has)

    # -------------------------------------------------------------- evidence
    def _pick_evidence(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "証憑ファイルを選択", "", EVIDENCE_FILTER)
        if path:
            self.set_evidence_file(Path(path))

    def set_evidence_file(self, path: Path) -> None:
        self._evidence_change = path
        self._update_evidence_label()

    def _remove_evidence(self) -> None:
        if isinstance(self._evidence_change, Path):
            self._evidence_change = None
        else:
            self._evidence_change = "remove"
        self._update_evidence_label()

    def dragEnterEvent(self, event):  # noqa: N802 (Qt の命名)
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        self.set_evidence_file(Path(event.mimeData().urls()[0].toLocalFile()))
        event.acceptProposedAction()

    # ------------------------------------------------------------------ save
    def draft(self) -> TransactionDraft:
        return TransactionDraft(
            tx_date=self.date_edit.date().toPython(),
            kind=Kind(self.kind_combo.currentData()),
            account_id=self.account_combo.currentData(),
            amount=self.amount_spin.value(),
            description=self.description_edit.text(),
            counterparty=self.counterparty_edit.text(),
            business_ratio=self.ratio_spin.value(),
            memo=self.memo_edit.text(),
        )

    def _save(self) -> None:
        change = self._evidence_change
        try:
            if self.tx is None:
                evidence = change if isinstance(change, Path) else None
                self.saved_id = self.ledger.add_transaction(self.draft(), evidence_file=evidence)
            else:
                self.ledger.update_transaction(self.tx.id, self.draft())
                self.saved_id = self.tx.id
                if isinstance(change, Path):
                    self.ledger.attach_evidence(self.tx.id, change, replace=True)
                elif change == "remove":
                    self.ledger.detach_evidence(self.tx.id)
        except LedgerError as e:
            QMessageBox.warning(self, "保存できません", str(e))
            if self.saved_id is not None:
                # 取引の更新は済んでいるので、最新の状態で編集を続けられるようにする
                self.tx = self.ledger.transaction(self.saved_id)
            return
        self.accept()

    def keyPressEvent(self, event):  # noqa: N802
        # 入力欄で Enter を押しても誤って保存しないようにする
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not isinstance(
            self.focusWidget(), QPushButton
        ):
            self.focusNextChild()
            return
        super().keyPressEvent(event)
