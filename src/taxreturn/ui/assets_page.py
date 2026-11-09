"""固定資産台帳の画面。"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QMessageBox, QStackedWidget, QVBoxLayout, QWidget

from taxreturn.core.depreciation import Method, YearRow
from taxreturn.core.ledger import FixedAsset, Ledger
from taxreturn.ui.asset_dialog import AssetDialog
from taxreturn.ui.widgets import Card, StatCard, button, label, styled_table, yen

COLUMNS = ("名称", "取得日", "取得価額", "償却方法", "耐用年数", "月数",
           "本年の償却費", "事業割合", "必要経費算入額", "期末残高")
_RIGHT = {2, 4, 5, 6, 7, 8, 9}


class AssetTableModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows: list[tuple[FixedAsset, YearRow | None]] = []

    def set_rows(self, rows: list[tuple[FixedAsset, YearRow | None]]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if orientation != Qt.Horizontal:
            return None
        if role == Qt.DisplayRole:
            return COLUMNS[section]
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if section in _RIGHT else Qt.AlignLeft) | Qt.AlignVCenter)
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        a, r = self.rows[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            dash = "—"
            return (
                a.name + (f"（{a.quantity}）" if a.quantity else ""),
                a.acquired_date.strftime("%Y/%m/%d"),
                yen(a.cost),
                "定額法" if a.method is Method.STRAIGHT else "一括償却",
                f"{a.useful_life}年" if a.method is Method.STRAIGHT else dash,
                f"{r.months}/12" if r and a.method is Method.STRAIGHT else dash,
                yen(r.depreciation) if r else dash,
                f"{a.business_ratio}%",
                yen(r.expensed) if r else dash,
                yen(r.closing) if r else dash,
            )[col]
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if col in _RIGHT else Qt.AlignLeft) | Qt.AlignVCenter)
        if role == Qt.ToolTipRole:
            tips = [a.name + (f"（{a.quantity}）" if a.quantity else "")]
            if a.method is Method.LUMP3:
                tips.append("一括償却資産：3年で均等に償却（月割りなし）")
            if a.disposed_date:
                tips.append(f"{a.disposed_date:%Y/%m/%d} に処分")
            return "\n".join(tips)
        if role == Qt.UserRole:
            return a
        return None


class AssetsPage(QWidget):
    def __init__(self, ledger: Ledger, parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year: int | None = None

        self.dep_card = StatCard("本年の減価償却費", "expense", "必要経費に入る額（事業割合を反映）")
        self.count_card = StatCard("償却中の資産", None)
        self.book_card = StatCard("期末の未償却残高", None, "来年以降に経費になる額")
        cards = QHBoxLayout()
        cards.setSpacing(14)
        for c in (self.dep_card, self.count_card, self.book_card):
            cards.addWidget(c, 1)

        # 未登録の購入がある場合の案内
        self.notice = Card()
        self.notice.setObjectName("notice")
        nl = QHBoxLayout(self.notice)
        nl.setContentsMargins(18, 12, 12, 12)
        self.notice_label = label("", wrap=True)
        self.notice_button = button("台帳に登録", "primary")
        self.notice_button.clicked.connect(self._register_pending)
        nl.addWidget(self.notice_label, 1)
        nl.addWidget(self.notice_button)

        self.edit_button = button("編集")
        self.edit_button.clicked.connect(self.edit_selected)
        self.delete_button = button("削除", "danger")
        self.delete_button.clicked.connect(self.delete_selected)
        tools = QHBoxLayout()
        tools.setContentsMargins(16, 14, 16, 10)
        tools.addWidget(label("固定資産台帳", "sectionTitle"))
        tools.addStretch(1)
        tools.addWidget(self.edit_button)
        tools.addWidget(self.delete_button)

        self.model = AssetTableModel()
        self.table = styled_table()
        self.table.setModel(self.model)
        hh = self.table.horizontalHeader()
        for col, w in enumerate((200, 100, 104, 90, 76, 64, 112, 76, 124, 104)):
            hh.resizeSection(col, w)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.doubleClicked.connect(lambda _: self.edit_selected())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())

        self.empty = QWidget()
        el = QVBoxLayout(self.empty)
        el.addStretch(1)
        for w in (label("🖥️"), label("この年に償却する固定資産はありません", "sectionTitle"),
                  label("10万円以上のパソコンや備品を買ったら、取引で科目「固定資産の購入」を選び、"
                        "ここで台帳に登録します。", "muted", wrap=True)):
            w.setAlignment(Qt.AlignCenter)
            el.addWidget(w)
        el.itemAt(1).widget().setStyleSheet("font-size: 36px;")
        el.addStretch(1)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)

        list_card = Card()
        ll = QVBoxLayout(list_card)
        ll.setContentsMargins(0, 0, 0, 6)
        ll.setSpacing(0)
        ll.addLayout(tools)
        ll.addWidget(self.stack, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addLayout(cards)
        lay.addWidget(self.notice)
        lay.addWidget(list_card, 1)

    def refresh(self, year: int) -> None:
        self.year = year
        rows = []
        for a in self.ledger.assets():
            r = a.for_year(year)
            if r is not None:
                rows.append((a, r))
        self.model.set_rows(rows)
        self.dep_card.set(yen(sum(r.expensed for _, r in rows)))
        self.count_card.set(f"{len(rows)} 件")
        self.book_card.set(yen(sum(r.closing for _, r in rows)))
        self.stack.setCurrentWidget(self.table if rows else self.empty)

        pending = self.ledger.asset_purchases()
        self.notice.setVisible(bool(pending))
        if pending:
            total = sum(amt for _, amt in pending)
            self.notice_label.setText(
                f"⚠️  台帳に登録していない「固定資産の購入」が {len(pending)} 件（{yen(total)}）あります。"
                "登録すると減価償却費が経費に入ります。"
            )
        self._update_actions()

    def selected(self) -> FixedAsset | None:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].data(Qt.UserRole) if rows else None

    def _update_actions(self) -> None:
        has = self.selected() is not None
        self.edit_button.setEnabled(has)
        self.delete_button.setEnabled(has)

    def add(self, purchase_tx_id: int | None = None) -> None:
        dlg = AssetDialog(self.ledger, parent=self, purchase_tx_id=purchase_tx_id)
        if dlg.exec():
            self.window().refresh_all()

    def _register_pending(self) -> None:
        pending = self.ledger.asset_purchases()
        if pending:
            self.add(pending[0][0].id)

    def edit_selected(self) -> None:
        a = self.selected()
        if a is None:
            return
        dlg = AssetDialog(self.ledger, a, parent=self)
        if dlg.exec():
            self.window().refresh_all()

    def delete_selected(self) -> None:
        a = self.selected()
        if a is None:
            return
        if QMessageBox.question(self, "固定資産の削除",
                                f"「{a.name}」を台帳から削除しますか？\n購入した取引と証憑は残ります。") \
                != QMessageBox.Yes:
            return
        self.ledger.delete_asset(a.id)
        self.window().refresh_all()
