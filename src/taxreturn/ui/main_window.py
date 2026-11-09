"""メイン画面：年分ごとの取引一覧。"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QTableView,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Category
from taxreturn.core.ledger import Ledger, LedgerError, Transaction
from taxreturn.ui.transaction_dialog import TransactionDialog

COLUMNS = ("取引日", "分類", "科目", "摘要", "取引先", "金額", "事業割合", "計上額", "証憑")
_RIGHT = {5, 6, 7}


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
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        tx = self.rows[index.row()]
        col = index.column()
        if role == Qt.DisplayRole:
            return (
                tx.tx_date.strftime("%Y/%m/%d"),
                tx.kind.label,
                tx.account.name,
                tx.description,
                tx.counterparty,
                f"{tx.amount:,}",
                f"{tx.business_ratio}%",
                f"{tx.booked_amount:,}",
                tx.evidence.original_name if tx.evidence else "なし",
            )[col]
        if role == Qt.TextAlignmentRole and col in _RIGHT:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ForegroundRole and col == 8 and tx.evidence is None:
            return Qt.red
        if role == Qt.UserRole:
            return tx
        return None


class MainWindow(QMainWindow):
    def __init__(self, ledger: Ledger):
        super().__init__()
        self.ledger = ledger
        self.setWindowTitle("白色申告ソフト")
        self.resize(1100, 640)

        self.year_combo = QComboBox()
        self.model = TransactionTableModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.doubleClicked.connect(lambda _: self.edit_selected())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())

        self.summary_label = QLabel()

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addWidget(self.table)
        layout.addWidget(self.summary_label)
        self.setCentralWidget(central)

        self._build_actions()
        self._reload_years()
        self.year_combo.currentIndexChanged.connect(lambda _: self.refresh())
        self.refresh()

    # ---------------------------------------------------------------- actions
    def _build_actions(self) -> None:
        self.add_action = QAction("追加", self, shortcut=QKeySequence.New)
        self.add_action.triggered.connect(self.add_transaction)
        self.edit_action = QAction("編集", self)
        self.edit_action.triggered.connect(self.edit_selected)
        self.delete_action = QAction("削除", self, shortcut=QKeySequence.Delete)
        self.delete_action.triggered.connect(self.delete_selected)
        self.open_evidence_action = QAction("証憑を開く", self)
        self.open_evidence_action.triggered.connect(self.open_selected_evidence)

        tb = QToolBar("操作")
        tb.setMovable(False)
        tb.addWidget(QLabel(" 年分 "))
        tb.addWidget(self.year_combo)
        tb.addSeparator()
        for a in (self.add_action, self.edit_action, self.delete_action, self.open_evidence_action):
            tb.addAction(a)
        self.addToolBar(tb)

        file_menu = self.menuBar().addMenu("ファイル")
        open_dir = file_menu.addAction("データフォルダを開く")
        open_dir.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ledger.data_dir)))
        )
        file_menu.addSeparator()
        file_menu.addAction("終了", self.close)

        acc_menu = self.menuBar().addMenu("科目")
        acc_menu.addAction("経費の科目を追加…", self.add_account)

    def _update_actions(self) -> None:
        tx = self.selected()
        self.edit_action.setEnabled(tx is not None)
        self.delete_action.setEnabled(tx is not None)
        self.open_evidence_action.setEnabled(tx is not None and tx.evidence is not None)

    # ------------------------------------------------------------------ data
    def current_year(self) -> int:
        return self.year_combo.currentData()

    def _reload_years(self, select: int | None = None) -> None:
        select = select or (self.year_combo.currentData() if self.year_combo.count() else None)
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        for y in self.ledger.years():
            self.year_combo.addItem(f"{y}年分", y)
        idx = self.year_combo.findData(select) if select else 0
        self.year_combo.setCurrentIndex(max(idx, 0))
        self.year_combo.blockSignals(False)

    def refresh(self, select_id: int | None = None) -> None:
        year = self.current_year()
        self.model.set_rows(self.ledger.transactions(year))
        t = self.ledger.totals(year)
        warn = (
            f"　<span style='color:red'>証憑なし {t['missing_evidence']} 件</span>"
            if t["missing_evidence"]
            else ""
        )
        self.summary_label.setText(
            f"{year}年分　{t['count']} 件　収入合計 {t['income']:,} 円　"
            f"支出合計 {t['expense']:,} 円（事業割合を反映した計上額）{warn}"
        )
        if select_id is not None:
            for row, tx in enumerate(self.model.rows):
                if tx.id == select_id:
                    self.table.selectRow(row)
                    break
        self._update_actions()

    def selected(self) -> Transaction | None:
        rows = self.table.selectionModel().selectedRows()
        return self.model.rows[rows[0].row()] if rows else None

    # --------------------------------------------------------------- handlers
    def add_transaction(self) -> None:
        dlg = TransactionDialog(self.ledger, parent=self, default_year=self.current_year())
        if dlg.exec():
            self._after_save(dlg.saved_id)

    def edit_selected(self) -> None:
        tx = self.selected()
        if tx is None:
            return
        dlg = TransactionDialog(self.ledger, tx, parent=self)
        if dlg.exec():
            self._after_save(dlg.saved_id)

    def _after_save(self, tx_id: int | None) -> None:
        if tx_id is None:
            return
        year = self.ledger.transaction(tx_id).tx_date.year
        self._reload_years(select=year)
        self.refresh(select_id=tx_id)

    def delete_selected(self) -> None:
        tx = self.selected()
        if tx is None:
            return
        msg = f"{tx.tx_date:%Y/%m/%d} {tx.account.name} {tx.amount:,}円 を削除しますか？"
        if tx.evidence:
            msg += "\n紐づいた証憑ファイルは削除せず、データフォルダの evidence/_removed に移します。"
        if QMessageBox.question(self, "取引の削除", msg) != QMessageBox.Yes:
            return
        self.ledger.delete_transaction(tx.id)
        self.refresh()

    def open_selected_evidence(self) -> None:
        tx = self.selected()
        if tx is None or tx.evidence is None:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ledger.evidence_path(tx.evidence))))

    def add_account(self) -> None:
        name, ok = QInputDialog.getText(
            self, "経費の科目を追加", "科目名（収支内訳書の空欄に記入する科目）"
        )
        if not ok:
            return
        try:
            self.ledger.add_account(name, Category.EXPENSE)
        except LedgerError as e:
            QMessageBox.warning(self, "追加できません", str(e))
