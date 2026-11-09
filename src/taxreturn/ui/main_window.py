"""メイン画面：サイドバー + 年分ごとの取引一覧。"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Category, IncomeType, Kind
from taxreturn.core.ledger import Ledger, LedgerError, Transaction, is_evidence_suffix
from taxreturn.ui.assets_page import AssetsPage
from taxreturn.ui.breakdown_page import BreakdownPage
from taxreturn.ui.return_page import ReturnPage
from taxreturn.ui.statement_page import StatementPage
from taxreturn.ui.transaction_dialog import TransactionDialog
from taxreturn.ui.widgets import Card, PillDelegate, Segment, StatCard, button, label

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


class Sidebar(QFrame):
    def __init__(self, window: "MainWindow"):
        super().__init__()
        self.setObjectName("sidebar")
        self.setFixedWidth(208)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 20, 12, 16)
        lay.setSpacing(2)
        lay.addWidget(label("TaxReturn", "brand"))
        lay.addWidget(label("確定申告（白色）", "brandSub"))

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)

        def nav(text: str, page: int | None, *, soon: str = "") -> None:
            b = button(text)
            b.setObjectName("navButton")
            b.setCheckable(True)
            if page is None:
                b.setEnabled(False)
                b.setToolTip(soon)
            else:
                self.group.addButton(b, page)
            lay.addWidget(b)

        lay.addWidget(label("帳簿", "navSection"))
        nav("取引", MainWindow.PAGE_TRANSACTIONS)
        nav("固定資産", MainWindow.PAGE_ASSETS)
        lay.addWidget(label("集計・申告", "navSection"))
        nav("経費の内訳", MainWindow.PAGE_BREAKDOWN)
        nav("確定申告書", MainWindow.PAGE_RETURN)
        nav("収支内訳書", MainWindow.PAGE_STATEMENT)
        self.group.button(MainWindow.PAGE_TRANSACTIONS).setChecked(True)
        self.group.idClicked.connect(window.set_page)
        lay.addStretch(1)

        for text, slot in (("科目を追加", window.add_account), ("設定", window.open_settings),
                           ("データフォルダを開く", window.open_data_dir)):
            b = button(text)
            b.setObjectName("navButton")
            b.clicked.connect(slot)
            lay.addWidget(b)


class MainWindow(QMainWindow):
    PAGE_TRANSACTIONS, PAGE_ASSETS, PAGE_BREAKDOWN, PAGE_STATEMENT, PAGE_RETURN = 0, 1, 2, 3, 4
    PAGE_TITLES = ("取引", "固定資産", "経費の内訳", "収支内訳書", "確定申告書")

    def __init__(self, ledger: Ledger):
        super().__init__()
        self.ledger = ledger
        self.setWindowTitle("TaxReturn — 確定申告（白色）")
        self.resize(1320, 780)
        self.setMinimumSize(980, 600)

        # ---- ヘッダー
        self.title = label("取引", "pageTitle")
        self.subtitle = label("", "pageSubtitle", wrap=True)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(self.title)
        heading.addWidget(self.subtitle)
        self.year_combo = QComboBox()
        self.year_combo.setMinimumWidth(120)
        self.add_button = button("＋  取引を追加", "primary", tooltip="Ctrl+N")
        self.add_button.clicked.connect(self._add_on_page)
        self.csv_button = button("CSVで保存")
        self.csv_button.clicked.connect(lambda: self._export_page().export_csv())
        self.pdf_button = button("PDFで保存", "primary")
        self.pdf_button.clicked.connect(lambda: self._export_page().export_pdf())
        header = QHBoxLayout()
        header.addLayout(heading, 1)
        header.addWidget(self.year_combo)
        header.addSpacing(8)
        header.addWidget(self.add_button)
        header.addWidget(self.csv_button)
        header.addWidget(self.pdf_button)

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
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        pill = PillDelegate(self.table)
        self.table.setItemDelegateForColumn(COL_KIND, pill)
        self.table.setItemDelegateForColumn(COL_EVIDENCE, pill)
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(QHeaderView.Interactive)
        for col, width in enumerate((100, 70, 140, 200, 150, 100, 130, 150)):
            hh.resizeSection(col, width)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.doubleClicked.connect(lambda _: self.edit_selected())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())

        self.empty = QWidget()
        empty_lay = QVBoxLayout(self.empty)
        empty_lay.addStretch(1)
        for w in (label("🧾"), label("まだ取引がありません", "sectionTitle"),
                  label("右上の「＋ 取引を追加」から、最初の取引を登録しましょう。", "muted")):
            w.setAlignment(Qt.AlignCenter)
            empty_lay.addWidget(w)
        empty_lay.itemAt(1).widget().setStyleSheet("font-size: 36px;")
        empty_lay.addStretch(1)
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

        # ---- ページ全体
        page = QWidget()
        page.setObjectName("page")
        page_lay = QVBoxLayout(page)
        page_lay.setContentsMargins(28, 24, 28, 24)
        page_lay.setSpacing(18)
        tx_page = QWidget()
        tx_lay = QVBoxLayout(tx_page)
        tx_lay.setContentsMargins(0, 0, 0, 0)
        tx_lay.setSpacing(18)
        tx_lay.addLayout(cards)
        tx_lay.addWidget(list_card, 1)
        self.assets_page = AssetsPage(ledger)
        self.breakdown_page = BreakdownPage(ledger)
        self.statement_page = StatementPage(ledger)
        self.return_page = ReturnPage(ledger)
        self.pages = QStackedWidget()
        for w in (tx_page, self.assets_page, self.breakdown_page, self.statement_page, self.return_page):
            self.pages.addWidget(w)

        page_lay.addLayout(header)
        page_lay.addWidget(self.pages, 1)

        root = QWidget()
        root_lay = QHBoxLayout(root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)
        self.sidebar = Sidebar(self)
        root_lay.addWidget(self.sidebar)
        root_lay.addWidget(page, 1)
        self.setCentralWidget(root)

        self._build_shortcuts()
        self._reload_years()
        self.year_combo.currentIndexChanged.connect(lambda _: self.refresh_all())
        self.search.textChanged.connect(lambda s: self._apply_filter(text=s))
        self.kind_segment.changed.connect(lambda k: self._apply_filter(kind=k))
        self.set_page(self.PAGE_TRANSACTIONS)

    # ---------------------------------------------------------------- actions
    def _build_shortcuts(self) -> None:
        for seq, slot in (
            (QKeySequence.New, self.add_transaction),
            (QKeySequence.Delete, self.delete_selected),
            (QKeySequence.Find, self.search.setFocus),
            (QKeySequence(Qt.Key_Return), self.edit_selected),
        ):
            a = QAction(self, shortcut=seq)
            a.triggered.connect(slot)
            self.addAction(a)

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

    # ------------------------------------------------------------------ data
    def set_page(self, page: int) -> None:
        self.pages.setCurrentIndex(page)
        btn = self.sidebar.group.button(page)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.title.setText(self.PAGE_TITLES[page])
        self.add_button.setVisible(page in (self.PAGE_TRANSACTIONS, self.PAGE_ASSETS))
        self.csv_button.setVisible(page in (self.PAGE_STATEMENT, self.PAGE_RETURN))
        self.pdf_button.setVisible(page in (self.PAGE_STATEMENT, self.PAGE_RETURN))
        self.add_button.setText("＋  資産を登録" if page == self.PAGE_ASSETS else "＋  取引を追加")
        self.refresh_all()

    def _export_page(self):
        return self.return_page if self.pages.currentIndex() == self.PAGE_RETURN else self.statement_page

    def _add_on_page(self) -> None:
        if self.pages.currentIndex() == self.PAGE_ASSETS:
            self.assets_page.add()
        else:
            self.add_transaction()

    def refresh_all(self, select_id: int | None = None) -> None:
        """年分の切り替えや保存のあとに、すべての画面を最新にする。"""
        self.refresh(select_id)
        year = self.current_year()
        self.assets_page.refresh(year)
        self.breakdown_page.refresh(year)
        self.statement_page.refresh(year)
        self.return_page.refresh(year)
        page = self.pages.currentIndex()
        if page == self.PAGE_ASSETS:
            n = len(self.ledger.assets(year))
            self.subtitle.setText(f"{year}年分の減価償却 ・ {n} 件")
        elif page == self.PAGE_BREAKDOWN:
            self.subtitle.setText(f"{year}年分の経費を科目ごとに集計")
        elif page == self.PAGE_STATEMENT:
            it = self.ledger.year_settings(year).income_type
            note = "" if it is IncomeType.BUSINESS else (
                f" ・ {it.label}の年分は通常不要（業務の前々年収入が1,000万円超なら添付）")
            self.subtitle.setText(f"{year}年分 収支内訳書（一般用）に記入する値{note}")
        elif page == self.PAGE_RETURN:
            self.subtitle.setText(f"{year}年分 確定申告書（第一表・第二表）に記入する値")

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
        self.subtitle.setText(f"{year}年分の帳簿 ・ {t['count']} 件")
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

    # --------------------------------------------------------------- handlers
    def add_transaction(self) -> None:
        dlg = TransactionDialog(self.ledger, parent=self, default_year=self.current_year())
        if dlg.exec():
            self._after_save(dlg.saved_id)
        elif dlg.salary_requested:
            self.open_salary_slip(dlg.date_edit.date().year(), dlg.salary_file())

    def open_salary_slip(self, year: int, file=None) -> None:
        """確定申告書の画面に移り、源泉徴収票の入力を開く（取引の画面から給与を入れようとしたとき）。"""
        idx = self.year_combo.findData(year)
        if idx >= 0:
            self.year_combo.setCurrentIndex(idx)
        self.set_page(self.PAGE_RETURN)
        if self.return_page.year != year:  # まだ帳簿のない年分でも、その年分の源泉徴収票として入れる
            self.return_page.refresh(year)
        if self.return_page.add_slip(file) is not None:
            self._reload_years(select=year)
            self.refresh_all()

    def edit_selected(self) -> None:
        tx = self.selected()
        if tx is None:
            return
        dlg = TransactionDialog(self.ledger, tx, parent=self)
        if dlg.exec():
            self._after_save(dlg.saved_id)
        elif dlg.salary_requested:
            self.open_salary_slip(dlg.date_edit.date().year(), dlg.salary_file())

    def _after_save(self, tx_id: int | None) -> None:
        if tx_id is None:
            return
        year = self.ledger.transaction(tx_id).tx_date.year
        self._reload_years(select=year)
        self.refresh_all(select_id=tx_id)
        self._offer_asset_registration(tx_id)

    def _offer_asset_registration(self, tx_id: int) -> None:
        """「固定資産の購入」を含む取引を保存したら、台帳への登録を勧める。"""
        if not any(t.id == tx_id for t, _ in self.ledger.asset_purchases()):
            return
        ans = QMessageBox.question(
            self, "固定資産の登録",
            "この取引には「固定資産の購入」が含まれています。\n"
            "固定資産台帳に登録して、減価償却の計算を始めますか？",
        )
        if ans == QMessageBox.Yes:
            self.set_page(self.PAGE_ASSETS)
            self.assets_page.add(tx_id)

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
        self.refresh_all()

    def open_selected_evidence(self) -> None:
        tx = self.selected()
        if tx is None or tx.evidence is None:
            return
        try:
            path = self.ledger.evidence_path(tx.evidence)
        except LedgerError as e:
            QMessageBox.warning(self, "証憑を開けません", str(e))
            return
        if not is_evidence_suffix(path):
            # 写真・PDF 以外（以前の版で取り込んだもの）は実行されないよう、入っているフォルダを開く
            path = path.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def show_first_run(self) -> None:
        """初回起動時に、読み取りに使う AI と API キーの登録を案内する。"""
        from taxreturn.ui.settings_dialog import SettingsDialog, needs_first_run

        if needs_first_run(self.ledger.data_dir):
            SettingsDialog(self.ledger.data_dir, self, ledger=self.ledger, first_run=True).exec()

    def open_settings(self) -> None:
        from taxreturn.ui.settings_dialog import SettingsDialog

        SettingsDialog(self.ledger.data_dir, self, ledger=self.ledger).exec()

    def open_data_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ledger.data_dir)))

    def add_account(self) -> None:
        name, ok = QInputDialog.getText(
            self, "経費の科目を追加", "科目名（収支内訳書の空欄に記入する科目）"
        )
        if not ok:
            return
        try:
            a = self.ledger.add_account(name, Category.EXPENSE)
        except LedgerError as e:
            QMessageBox.warning(self, "追加できません", str(e))
            return
        QMessageBox.information(self, "科目を追加しました", f"「{a.name}」を経費の科目に追加しました。")

