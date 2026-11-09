"""取引の画面：集計カード・検索・年分ごとの取引一覧。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, LedgerError, Transaction, is_evidence_suffix
from taxreturn.ui.transaction_dialog import TransactionDialog
from taxreturn.ui.widgets import Card, PillDelegate, Segment, StatCard, button, empty_state, label, styled_table

COLUMNS = ("取引日", "分類", "科目", "摘要", "取引先", "金額", "計上額", "証憑")
COL_KIND, COL_EVIDENCE = 1, 7
_RIGHT = {5, 6}
SORT_ROLE = Qt.UserRole + 1


class TransactionTableModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows: list[Transaction] = []

    def set_rows(self, rows: list[Transaction]) -> None:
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
        tx = self.rows[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            n = len(tx.lines)
            return (
                tx.tx_date.strftime("%Y/%m/%d"),
                tx.kind.label,
                tx.account_label,
                (f"［{n}品目］" if n > 1 else "") + tx.description,
                tx.counterparty,
                f"¥{tx.total:,}",
                booked_text(tx),
                tx.evidence.original_name if tx.evidence else "未添付",
            )[col]
        if role == SORT_ROLE:
            return (
                (tx.tx_date.isoformat(), tx.id),
                tx.kind.value,
                tx.account_label,
                tx.description,
                tx.counterparty,
                tx.total,
                tx.booked_amount,
                tx.evidence.original_name if tx.evidence else "",
            )[col]
        if role == PillDelegate.TONE_ROLE:
            if col == COL_KIND:
                return tx.kind.value
            if col == COL_EVIDENCE:
                return "ok" if tx.evidence else "warn"
        if role == Qt.TextAlignmentRole:
            return int((Qt.AlignRight if col in _RIGHT else Qt.AlignLeft) | Qt.AlignVCenter)
        if role == Qt.ToolTipRole:
            if col == 4:
                return tx.counterparty or None
            if col == 6 and tx.asset_amount:
                return (f"固定資産の購入 ¥{tx.asset_amount:,} は経費に入れず、"
                        "固定資産台帳で減価償却します。\n\n" + lines_tooltip(tx))
            if col in (2, 3, 6) and (len(tx.lines) > 1 or tx.booked_amount != tx.total):
                return lines_tooltip(tx)
            if col == 3:
                return tx.description or None
        if role == Qt.UserRole:
            return tx
        return None


def booked_text(tx: Transaction) -> str:
    """計上額の表示。按分や固定資産の購入があれば添え書きする。"""
    text = f"¥{tx.booked_amount:,}"
    if tx.asset_amount:
        return text + "  (資産)"
    if tx.booked_amount != tx.total:
        return text + "  (按分)"
    return text


def lines_tooltip(tx: Transaction) -> str:
    """明細の内訳をツールチップ用の文字列にする。"""
    rows = []
    for ln in tx.lines:
        ratio = f"（事業 {ln.business_ratio}% → ¥{ln.booked_amount:,}）" if ln.business_ratio != 100 else ""
        rows.append(f"・{ln.account.name}　{ln.description or '—'}　¥{ln.amount:,}{ratio}")
    return "\n".join(["明細", *rows])


class TransactionFilter(QSortFilterProxyModel):
    """検索語と取引分類で絞り込む。"""

    def __init__(self):
        super().__init__()
        self.text = ""
        self.kind: Kind | None = None
        self.setSortRole(SORT_ROLE)

    def set_filter(self, text: str | None = None, kind: object = ...) -> None:
        # Qt 6.9 以降は begin/endFilterChange、それより前は invalidateFilter を使う
        begin = getattr(self, "beginFilterChange", None)
        if begin is not None:
            begin()
        if text is not None:
            self.text = text.strip().lower()
        if kind is not ...:
            self.kind = kind
        if begin is not None:
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):  # noqa: N802
        tx: Transaction = self.sourceModel().rows[row]
        if self.kind is not None and tx.kind is not self.kind:
            return False
        if not self.text:
            return True
        hay = " ".join(
            (*(ln.account.name for ln in tx.lines), tx.description, tx.counterparty, tx.memo,
             str(tx.total))
        ).lower()
        return all(word in hay for word in self.text.split())

    def lessThan(self, left, right):  # noqa: N802
        return left.data(SORT_ROLE) < right.data(SORT_ROLE)


class TransactionsPage(QWidget):
    """年分ごとの取引一覧。追加・編集・削除のあとは信号で知らせ、画面全体の更新は呼び出し側が行う。"""

    add_label: str | None = "＋  取引を追加"
    exportable = False

    saved = Signal(int)  # 取引を保存した（取引の id）
    deleted = Signal()  # 取引を削除した
    salary_requested = Signal(int, object)  # 給与を源泉徴収票として入れたい（年分, 引き継ぐファイル）

    def __init__(self, ledger: Ledger, parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year: int | None = None
        self.count = 0  # 表示中の年分の取引の件数

        # ---- サマリーカード
        self.income_card = StatCard("収入合計", "income")
        self.expense_card = StatCard("経費合計", "expense", "事業割合を反映した計上額")
        self.net_card = StatCard("差引金額", None, "収入 − 経費（所得の目安）")
        self.evidence_card = StatCard("証憑の添付", None)
        cards = QHBoxLayout()
        cards.setSpacing(14)
        for c in (self.income_card, self.expense_card, self.net_card, self.evidence_card):
            cards.addWidget(c, 1)

        # ---- 一覧カード
        self.search = QLineEdit(placeholderText="🔍  科目・摘要・取引先・金額で検索")
        self.search.setObjectName("search")
        self.search.setClearButtonEnabled(True)
        self.kind_segment = Segment([("すべて", None), ("収入", Kind.INCOME), ("支出", Kind.EXPENSE)])
        self.edit_button = button("編集")
        self.edit_button.clicked.connect(self.edit_selected)
        self.evidence_button = button("証憑を開く")
        self.evidence_button.clicked.connect(self.open_selected_evidence)
        self.delete_button = button("削除", "danger")
        self.delete_button.clicked.connect(self.delete_selected)
        tools = QHBoxLayout()
        tools.setContentsMargins(16, 14, 16, 10)
        tools.addWidget(self.search)
        tools.addSpacing(8)
        tools.addWidget(self.kind_segment)
        tools.addStretch(1)
        for b in (self.edit_button, self.evidence_button, self.delete_button):
            tools.addWidget(b)

        self.model = TransactionTableModel()
        self.proxy = TransactionFilter()
        self.proxy.setSourceModel(self.model)
        self.table = styled_table()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        pill = PillDelegate(self.table)
        self.table.setItemDelegateForColumn(COL_KIND, pill)
        self.table.setItemDelegateForColumn(COL_EVIDENCE, pill)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        for col, width in enumerate((100, 70, 140, 200, 150, 100, 130, 150)):
            hh.resizeSection(col, width)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.doubleClicked.connect(lambda _: self.edit_selected())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())

        self.empty = empty_state("🧾", "まだ取引がありません",
                                 "右上の「＋ 取引を追加」から、最初の取引を登録しましょう。")
        self.no_match = label("条件に合う取引がありません", "muted")
        self.no_match.setAlignment(Qt.AlignCenter)

        self.stack = QStackedWidget()
        for w in (self.table, self.empty, self.no_match):
            self.stack.addWidget(w)

        list_card = Card()
        list_lay = QVBoxLayout(list_card)
        list_lay.setContentsMargins(0, 0, 0, 6)
        list_lay.setSpacing(0)
        list_lay.addLayout(tools)
        list_lay.addWidget(self.stack, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addLayout(cards)
        lay.addWidget(list_card, 1)

        self.search.textChanged.connect(lambda s: self._apply_filter(text=s))
        self.kind_segment.changed.connect(lambda k: self._apply_filter(kind=k))

    # ----------------------------------------------------------------- render
    def subtitle(self, year: int) -> str:
        return f"{year}年分の帳簿 ・ {self.count} 件"

    def refresh(self, year: int, select_id: int | None = None) -> None:
        self.year = year
        self.model.set_rows(self.ledger.transactions(year))
        t = self.ledger.totals(year)
        self.count = t["count"]
        self.income_card.set(f"¥{t['income']:,}")
        self.expense_card.set(
            f"¥{t['expense']:,}",
            f"減価償却費 ¥{t['depreciation']:,} を含む" if t["depreciation"] else "事業割合を反映した計上額",
        )
        net = t["income"] - t["expense"]
        self.net_card.set(f"¥{net:,}", tone="income" if net >= 0 else "expense")
        attached = t["count"] - t["missing_evidence"]
        if t["missing_evidence"]:
            self.evidence_card.set(
                f"{attached} / {t['count']} 件", f"未添付が {t['missing_evidence']} 件あります", "warn"
            )
        else:
            self.evidence_card.set(f"{attached} / {t['count']} 件", "すべて添付済み", "income")
        self._update_stack()
        if select_id is not None:
            for row in range(self.proxy.rowCount()):
                if self.proxy.index(row, 0).data(Qt.UserRole).id == select_id:
                    self.table.selectRow(row)
                    break
        self._update_actions()

    def _apply_filter(self, text: str | None = None, kind: object = ...) -> None:
        self.proxy.set_filter(text, kind)
        self._update_stack()
        self._update_actions()

    def _update_stack(self) -> None:
        if self.model.rowCount() == 0:
            self.stack.setCurrentWidget(self.empty)
        elif self.proxy.rowCount() == 0:
            self.stack.setCurrentWidget(self.no_match)
        else:
            self.stack.setCurrentWidget(self.table)

    def selected(self) -> Transaction | None:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].data(Qt.UserRole) if rows else None

    def _update_actions(self) -> None:
        tx = self.selected()
        self.edit_button.setEnabled(tx is not None)
        self.delete_button.setEnabled(tx is not None)
        self.evidence_button.setEnabled(tx is not None and tx.evidence is not None)

    def _context_menu(self, pos) -> None:
        tx = self.selected()
        if tx is None:
            return
        menu = QMenu(self)
        menu.addAction("編集", self.edit_selected)
        ev = menu.addAction("証憑を開く", self.open_selected_evidence)
        ev.setEnabled(tx.evidence is not None)
        menu.addSeparator()
        menu.addAction("削除", self.delete_selected)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # --------------------------------------------------------------- handlers
    def add(self) -> None:
        self._open_dialog(None)

    def edit_selected(self) -> None:
        tx = self.selected()
        if tx is not None:
            self._open_dialog(tx)

    def _open_dialog(self, tx: Transaction | None) -> None:
        dlg = TransactionDialog(self.ledger, tx, parent=self.window(), default_year=self.year)
        if dlg.exec():
            if dlg.saved_id is not None:
                self.saved.emit(dlg.saved_id)
        elif dlg.salary_requested:
            self.salary_requested.emit(dlg.date_edit.date().year(), dlg.salary_file())

    def delete_selected(self) -> None:
        tx = self.selected()
        if tx is None:
            return
        msg = f"{tx.tx_date:%Y/%m/%d}  {tx.counterparty or tx.account_label}  ¥{tx.total:,} を削除しますか？"
        if tx.evidence:
            msg += "\n\n紐づいた証憑ファイルは削除せず、データフォルダの evidence/_removed に移します。"
        if QMessageBox.question(self, "取引の削除", msg) != QMessageBox.Yes:
            return
        self.ledger.delete_transaction(tx.id)
        self.deleted.emit()

    def open_selected_evidence(self) -> None:
        tx = self.selected()
        if tx is None or tx.evidence is None:
            return
        try:
            path: Path = self.ledger.evidence_path(tx.evidence)
        except LedgerError as e:
            QMessageBox.warning(self, "証憑を開けません", str(e))
            return
        if not is_evidence_suffix(path):
            # 写真・PDF 以外（以前の版で取り込んだもの）は実行されないよう、入っているフォルダを開く
            path = path.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
