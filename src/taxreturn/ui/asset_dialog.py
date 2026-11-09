"""固定資産の登録・編集ダイアログ。"""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import depreciation as dep
from taxreturn.core.ledger import AssetDraft, FixedAsset, Ledger, LedgerError
from taxreturn.ui.widgets import Segment, button, label, repolish, yen


def _field(title: str, widget: QWidget | None = None, layout=None) -> QVBoxLayout:
    box = QVBoxLayout()
    box.setSpacing(6)
    box.addWidget(label(title, "fieldLabel"))
    if widget is not None:
        box.addWidget(widget)
    if layout is not None:
        box.addLayout(layout)
    return box


def _qdate(d: date) -> QDate:
    return QDate(d.year, d.month, d.day)


def _date_edit() -> QDateEdit:
    e = QDateEdit(calendarPopup=True)
    e.setDisplayFormat("yyyy/MM/dd")
    return e


class AssetDialog(QDialog):
    def __init__(self, ledger: Ledger, asset: FixedAsset | None = None,
                 parent: QWidget | None = None, purchase_tx_id: int | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.asset = asset
        self.saved_id: int | None = None
        self.setWindowTitle("固定資産の編集" if asset else "固定資産の登録")
        self.setMinimumWidth(760)

        self.name_edit = QLineEdit(placeholderText="例：ノートパソコン")
        self.quantity_edit = QLineEdit(placeholderText="例：1台")
        self.purchase_combo = QComboBox()
        self.acquired_edit = _date_edit()
        self.start_edit = _date_edit()
        self.cost_spin = QSpinBox(maximum=2_000_000_000, prefix="¥ ", singleStep=1000)
        self.cost_spin.setGroupSeparatorShown(True)
        self.cost_spin.setObjectName("amount")
        self.cost_spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.class_label = label("", "statusChip")
        self.method_segment = Segment([(m.label, m) for m in dep.Method])
        self.life_spin = QSpinBox(minimum=2, maximum=50, value=4, suffix=" 年")
        self.life_preset = QComboBox()
        self.life_preset.addItem("よく使う耐用年数から選ぶ…", None)
        for name, years in dep.COMMON_USEFUL_LIVES:
            self.life_preset.addItem(f"{name}（{years}年）", years)
        self.life_preset.currentIndexChanged.connect(self._apply_preset)
        self.ratio_spin = QSpinBox(minimum=0, maximum=100, value=100, suffix=" %")
        self.disposed_check = QCheckBox("売却・除却した")
        self.disposed_edit = _date_edit()
        self.memo_edit = QLineEdit(placeholderText="任意")

        life_row = QHBoxLayout()
        life_row.setSpacing(8)
        life_row.addWidget(self.life_spin)
        life_row.addWidget(self.life_preset, 1)
        disposed_row = QHBoxLayout()
        disposed_row.addWidget(self.disposed_check)
        disposed_row.addWidget(self.disposed_edit, 1)
        cost_row = QHBoxLayout()
        cost_row.setSpacing(8)
        cost_row.addWidget(self.cost_spin, 1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        grid.addLayout(_field("名称", self.name_edit), 0, 0)
        grid.addLayout(_field("数量", self.quantity_edit), 0, 1)
        grid.addLayout(_field("購入した取引（証憑）", self.purchase_combo), 1, 0, 1, 2)
        grid.addLayout(_field("取得日", self.acquired_edit), 2, 0)
        grid.addLayout(_field("事業に使い始めた日", self.start_edit), 2, 1)
        grid.addLayout(_field("取得価額（税込）", layout=cost_row), 3, 0)
        grid.addLayout(_field("償却方法", self.method_segment), 3, 1)
        grid.addLayout(_field("耐用年数", layout=life_row), 4, 0)
        grid.addLayout(_field("事業専用割合", self.ratio_spin), 4, 1)
        grid.addLayout(_field("処分", layout=disposed_row), 5, 0)
        grid.addLayout(_field("メモ", self.memo_edit), 5, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self.preview = QTableWidget(0, 6)
        self.preview.setHorizontalHeaderLabels(
            ["年", "月数", "期首残高", "償却費", "必要経費算入額", "期末残高"]
        )
        self.preview.verticalHeader().setVisible(False)
        self.preview.setEditTriggers(QTableWidget.NoEditTriggers)
        self.preview.setSelectionMode(QTableWidget.NoSelection)
        self.preview.setShowGrid(False)
        self.preview.setFocusPolicy(Qt.NoFocus)
        self.preview.verticalHeader().setDefaultSectionSize(30)
        self.preview.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.preview.setFixedHeight(190)
        self.preview_error = label("", "cardHint")

        title = label("固定資産を編集" if asset else "固定資産を登録", "pageTitle")
        sub = label("10万円以上の備品などは、買った年に全額を経費にせず、耐用年数に分けて経費にします。",
                    "pageSubtitle")
        self.save_button = button("保存", "primary")
        self.save_button.clicked.connect(self._save)
        cancel = button("キャンセル")
        cancel.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(cancel)
        footer.addWidget(self.save_button)

        head_row = QHBoxLayout()
        head_row.addWidget(label("償却の見通し", "sectionTitle"))
        head_row.addSpacing(8)
        head_row.addWidget(self.class_label)
        head_row.addStretch(1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 22)
        lay.setSpacing(6)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addSpacing(12)
        lay.addLayout(grid)
        lay.addSpacing(14)
        lay.addLayout(head_row)
        lay.addWidget(self.preview)
        lay.addWidget(self.preview_error)
        lay.addSpacing(12)
        lay.addLayout(footer)

        self._fill_purchases(asset.transaction_id if asset else purchase_tx_id)
        self._load(asset, purchase_tx_id)
        for sig in (self.acquired_edit.dateChanged, self.start_edit.dateChanged,
                    self.cost_spin.valueChanged, self.life_spin.valueChanged,
                    self.ratio_spin.valueChanged, self.disposed_edit.dateChanged):
            sig.connect(self._refresh)
        self.disposed_check.toggled.connect(self._refresh)
        self.method_segment.changed.connect(lambda _: self._refresh())
        self.purchase_combo.currentIndexChanged.connect(self._apply_purchase)
        self.acquired_edit.dateChanged.connect(self._keep_start_after_acquired)
        self._refresh()

    # ------------------------------------------------------------------ load
    def _fill_purchases(self, current_tx_id: int | None) -> None:
        self.purchase_combo.addItem("なし（このソフトを使う前に買った資産など）", None)
        seen = set()
        for tx, remaining in self.ledger.asset_purchases(unregistered_only=False):
            seen.add(tx.id)
            text = f"{tx.tx_date:%Y/%m/%d}  {tx.counterparty or '取引先なし'}  {tx.description}"
            self.purchase_combo.addItem(f"{text}（固定資産の購入 {yen(remaining)} 未登録）"
                                        if remaining > 0 else text, tx.id)
        if current_tx_id is not None and current_tx_id not in seen:
            tx = self.ledger.transaction(current_tx_id)
            self.purchase_combo.addItem(f"{tx.tx_date:%Y/%m/%d}  {tx.counterparty}", tx.id)

    def _load(self, a: FixedAsset | None, purchase_tx_id: int | None) -> None:
        today = date.today()
        if a is None:
            self.acquired_edit.setDate(_qdate(today))
            self.start_edit.setDate(_qdate(today))
            self.disposed_edit.setDate(_qdate(today))
            self.disposed_edit.setEnabled(False)
            self.method_segment.set_value(dep.Method.STRAIGHT)
            if purchase_tx_id is not None:
                self.purchase_combo.setCurrentIndex(self.purchase_combo.findData(purchase_tx_id))
                self._apply_purchase()
            return
        self.name_edit.setText(a.name)
        self.quantity_edit.setText(a.quantity)
        self.purchase_combo.setCurrentIndex(max(self.purchase_combo.findData(a.transaction_id), 0))
        self.acquired_edit.setDate(_qdate(a.acquired_date))
        self.start_edit.setDate(_qdate(a.start_date))
        self.cost_spin.setValue(a.cost)
        self.method_segment.set_value(a.method)
        if a.useful_life:
            self.life_spin.setValue(a.useful_life)
        self.ratio_spin.setValue(a.business_ratio)
        self.disposed_check.setChecked(a.disposed_date is not None)
        self.disposed_edit.setDate(_qdate(a.disposed_date or today))
        self.disposed_edit.setEnabled(a.disposed_date is not None)
        self.memo_edit.setText(a.memo)

    def _apply_purchase(self) -> None:
        """購入取引を選んだら、日付・金額・名称を取引から埋める。"""
        tx_id = self.purchase_combo.currentData()
        if tx_id is None or self.asset is not None:
            return
        tx = self.ledger.transaction(tx_id)
        lines = [ln for ln in tx.lines if ln.account.code == "fixed_asset"]
        self.acquired_edit.setDate(_qdate(tx.tx_date))
        self.start_edit.setDate(_qdate(tx.tx_date))
        for t, remaining in self.ledger.asset_purchases(unregistered_only=False):
            if t.id == tx_id:
                self.cost_spin.setValue(remaining if remaining > 0 else sum(ln.amount for ln in lines))
        if not self.name_edit.text() and lines and lines[0].description:
            self.name_edit.setText(lines[0].description)

    def _apply_preset(self) -> None:
        years = self.life_preset.currentData()
        if years:
            self.life_spin.setValue(years)

    def _keep_start_after_acquired(self) -> None:
        if self.start_edit.date() < self.acquired_edit.date():
            self.start_edit.setDate(self.acquired_edit.date())

    # --------------------------------------------------------------- preview
    def draft(self) -> AssetDraft:
        method = self.method_segment.value()
        return AssetDraft(
            name=self.name_edit.text(),
            quantity=self.quantity_edit.text(),
            acquired_date=self.acquired_edit.date().toPython(),
            start_date=self.start_edit.date().toPython(),
            cost=self.cost_spin.value(),
            method=method,
            useful_life=self.life_spin.value() if method is dep.Method.STRAIGHT else None,
            business_ratio=self.ratio_spin.value(),
            disposed_date=self.disposed_edit.date().toPython() if self.disposed_check.isChecked() else None,
            transaction_id=self.purchase_combo.currentData(),
            memo=self.memo_edit.text(),
        )

    def _refresh(self) -> None:
        self.disposed_edit.setEnabled(self.disposed_check.isChecked())
        is_straight = self.method_segment.value() is dep.Method.STRAIGHT
        self.life_spin.setEnabled(is_straight)
        self.life_preset.setEnabled(is_straight)

        cost = self.cost_spin.value()
        cls = dep.classify(cost) if cost > 0 else None
        if cls is dep.AssetClass.SMALL:
            self.class_label.setText("10万円未満：資産にせず消耗品費などで全額経費にできます")
            self.class_label.setProperty("tone", "warn")
        elif cls is dep.AssetClass.LUMP_OR_STRAIGHT:
            self.class_label.setText("10万円以上20万円未満：一括償却（3年）も選べます")
            self.class_label.setProperty("tone", "ok")
        elif cls is dep.AssetClass.STRAIGHT_ONLY:
            self.class_label.setText("20万円以上：定額法で償却します")
            self.class_label.setProperty("tone", "ok")
        self.class_label.setVisible(cls is not None)
        repolish(self.class_label)

        self.preview.setRowCount(0)
        try:
            rows = dep.schedule(self.draft().spec())
        except ValueError as e:
            self.preview_error.setText(str(e))
            return
        self.preview_error.setText(
            "償却費の1円未満は切り上げ、必要経費算入額（償却費×事業専用割合）の1円未満は切り捨てています。"
        )
        self.preview.setRowCount(len(rows))
        for i, r in enumerate(rows):
            values = (f"{r.year}年", f"{r.months}", yen(r.opening), yen(r.depreciation),
                      yen(r.expensed), yen(r.closing))
            for j, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setTextAlignment((Qt.AlignLeft if j == 0 else Qt.AlignRight) | Qt.AlignVCenter)
                self.preview.setItem(i, j, item)

    # ------------------------------------------------------------------ save
    def _save(self) -> None:
        try:
            if self.asset is None:
                self.saved_id = self.ledger.add_asset(self.draft())
            else:
                self.ledger.update_asset(self.asset.id, self.draft())
                self.saved_id = self.asset.id
        except LedgerError as e:
            QMessageBox.warning(self, "保存できません", str(e))
            return
        self.accept()
