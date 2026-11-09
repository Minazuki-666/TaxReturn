"""取引の入力・編集ダイアログ。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, LedgerError, Transaction, TransactionDraft, booked_amount
from taxreturn.ui.widgets import DropZone, Segment, button, label

EVIDENCE_FILTER = "証憑ファイル (*.jpg *.jpeg *.png *.heic *.webp *.pdf);;すべてのファイル (*)"


def _field(title: str, widget: QWidget, hint: str = "") -> QVBoxLayout:
    box = QVBoxLayout()
    box.setSpacing(6)
    box.addWidget(label(title, "fieldLabel"))
    box.addWidget(widget)
    if hint:
        box.addWidget(label(hint, "cardHint"))
    return box


class TransactionDialog(QDialog):
    """取引1件を入力する。保存を押すとその場で帳簿に保存し、失敗したら閉じずにエラーを出す。"""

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
        self.setMinimumWidth(620)

        # ---- 入力欄
        self.date_edit = QDateEdit(calendarPopup=True)
        self.date_edit.setDisplayFormat("yyyy/MM/dd")
        self.kind_segment = Segment([(k.label, k) for k in (Kind.EXPENSE, Kind.INCOME)])
        self.account_combo = QComboBox()
        self.description_edit = QLineEdit(placeholderText="例：プリンタ用紙 A4 500枚")
        self.counterparty_edit = QLineEdit(placeholderText="例：〇〇文具店")
        self.amount_spin = QSpinBox(maximum=2_000_000_000, prefix="¥ ", singleStep=100)
        self.amount_spin.setObjectName("amount")
        self.amount_spin.setGroupSeparatorShown(True)
        self.ratio_spin = QSpinBox(minimum=0, maximum=100, value=100, suffix=" %")
        self.ratio_spin.setToolTip("家事と共用の支出は、事業で使う割合を入れます（家事按分）。")
        self.booked_label = label("", "sectionTitle")
        self.memo_edit = QLineEdit(placeholderText="任意")

        self.drop_zone = DropZone()
        self.drop_zone.clicked.connect(self._pick_evidence)
        self.drop_zone.file_dropped.connect(self.set_evidence_file)
        self.remove_evidence_btn = button("外す", "ghost")
        self.remove_evidence_btn.clicked.connect(self._remove_evidence)
        self.drop_zone.trailing.addWidget(self.remove_evidence_btn)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(14)
        grid.addLayout(_field("取引日", self.date_edit), 0, 0)
        grid.addLayout(_field("取引分類", self.kind_segment), 0, 1)
        grid.addLayout(_field("科目", self.account_combo), 1, 0)
        grid.addLayout(_field("取引先", self.counterparty_edit), 1, 1)
        grid.addLayout(_field("摘要", self.description_edit), 2, 0, 1, 2)
        grid.addLayout(_field("金額（総額・税込）", self.amount_spin), 3, 0)
        ratio_row = QHBoxLayout()
        ratio_row.setContentsMargins(0, 0, 0, 0)
        ratio_row.setSpacing(12)
        ratio_row.addWidget(self.ratio_spin, 1)
        booked_box = QVBoxLayout()
        booked_box.setSpacing(0)
        booked_box.addWidget(label("計上額", "cardHint"))
        booked_box.addWidget(self.booked_label)
        ratio_row.addLayout(booked_box, 1)
        ratio_wrap = QWidget()
        ratio_wrap.setLayout(ratio_row)
        grid.addLayout(_field("事業割合（家事按分）", ratio_wrap), 3, 1)
        grid.addLayout(_field("メモ", self.memo_edit), 4, 0, 1, 2)
        grid.addLayout(_field("証憑（レシート・領収書）", self.drop_zone), 5, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # ---- ヘッダーとフッター
        title = label("取引を編集" if tx else "取引を追加", "pageTitle")
        sub = label("レシート・領収書と1:1で紐づけて記録します。", "pageSubtitle")
        self.cancel_button = button("キャンセル")
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = button("保存", "primary")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.save_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 22)
        layout.setSpacing(6)
        layout.addWidget(title)
        layout.addWidget(sub)
        layout.addSpacing(14)
        layout.addLayout(grid)
        layout.addSpacing(18)
        layout.addLayout(footer)

        self.kind_segment.changed.connect(lambda _: self._reload_accounts())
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
            self.kind_segment.set_value(Kind.EXPENSE)
            self._reload_accounts()
        else:
            d = tx.tx_date
            self.date_edit.setDate(QDate(d.year, d.month, d.day))
            self.kind_segment.set_value(tx.kind)
            self._reload_accounts()
            self.account_combo.setCurrentIndex(self.account_combo.findData(tx.account.id))
            self.description_edit.setText(tx.description)
            self.counterparty_edit.setText(tx.counterparty)
            self.amount_spin.setValue(tx.amount)
            self.ratio_spin.setValue(tx.business_ratio)
            self.memo_edit.setText(tx.memo)
        self._update_booked()
        self._update_evidence()

    def kind(self) -> Kind:
        return self.kind_segment.value()

    def _reload_accounts(self) -> None:
        current = self.account_combo.currentData()
        self.account_combo.clear()
        for a in self.ledger.accounts(self.kind(), include_auto=False):
            self.account_combo.addItem(a.name, a.id)
        idx = self.account_combo.findData(current)
        if idx >= 0:
            self.account_combo.setCurrentIndex(idx)

    def _update_booked(self) -> None:
        v = booked_amount(self.amount_spin.value(), self.ratio_spin.value())
        self.booked_label.setText(f"¥{v:,}")

    def _update_evidence(self) -> None:
        change = self._evidence_change
        if isinstance(change, Path):
            self.drop_zone.set_file(change.name, "保存すると取り込まれます")
        elif change == "remove":
            self.drop_zone.set_file(None, "保存すると証憑が外れます（ファイルは退避されます）")
        elif self.tx is not None and self.tx.evidence is not None:
            self.drop_zone.set_file(self.tx.evidence.original_name)
        else:
            self.drop_zone.set_file(None)
        has = isinstance(change, Path) or (
            change is None and self.tx is not None and self.tx.evidence is not None
        )
        self.remove_evidence_btn.setVisible(has)

    # -------------------------------------------------------------- evidence
    def _pick_evidence(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "証憑ファイルを選択", "", EVIDENCE_FILTER)
        if path:
            self.set_evidence_file(Path(path))

    def set_evidence_file(self, path: Path) -> None:
        self._evidence_change = path
        self._update_evidence()

    def _remove_evidence(self) -> None:
        if isinstance(self._evidence_change, Path):
            self._evidence_change = None
        else:
            self._evidence_change = "remove"
        self._update_evidence()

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
            kind=self.kind(),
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
                self._evidence_change = None
                self._update_evidence()
            return
        self.accept()

    def keyPressEvent(self, event):  # noqa: N802
        # 入力欄で Enter を押しても誤って保存しないようにする（Ctrl+Enter で保存）
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ControlModifier:
                self._save()
                return
            if not isinstance(self.focusWidget(), QPushButton):
                self.focusNextChild()
                return
        super().keyPressEvent(event)
