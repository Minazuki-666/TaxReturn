"""メイン画面：サイドバー・ヘッダー（年分・追加・書き出し）と、各画面の切り替え。"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Category
from taxreturn.core.ledger import Ledger, LedgerError
from taxreturn.ui.assets_page import AssetsPage
from taxreturn.ui.breakdown_page import BreakdownPage
from taxreturn.ui.return_page import ReturnPage
from taxreturn.ui.statement_page import StatementPage
from taxreturn.ui.transactions_page import TransactionsPage
from taxreturn.ui.widgets import button, label


class Page(Protocol):
    """メイン画面に並べる画面が持つもの。"""

    add_label: str | None  # ヘッダーの「＋」ボタンの文言（None なら出さない）
    exportable: bool  # ヘッダーに「CSVで保存」「PDFで保存」を出すか

    def refresh(self, year: int) -> None: ...

    def subtitle(self, year: int) -> str: ...


PAGE_TRANSACTIONS, PAGE_ASSETS, PAGE_BREAKDOWN, PAGE_STATEMENT, PAGE_RETURN = 0, 1, 2, 3, 4
PAGE_TITLES = ("取引", "固定資産", "経費の内訳", "収支内訳書", "確定申告書")
# サイドバーの並び：(見出し, 画面の番号の並び)
NAVIGATION = (
    ("帳簿", (PAGE_TRANSACTIONS, PAGE_ASSETS)),
    ("集計・申告", (PAGE_BREAKDOWN, PAGE_RETURN, PAGE_STATEMENT)),
)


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
        for section, pages in NAVIGATION:
            lay.addWidget(label(section, "navSection"))
            for page in pages:
                b = button(PAGE_TITLES[page])
                b.setObjectName("navButton")
                b.setCheckable(True)
                self.group.addButton(b, page)
                lay.addWidget(b)
        self.group.button(PAGE_TRANSACTIONS).setChecked(True)
        self.group.idClicked.connect(window.set_page)
        lay.addStretch(1)

        for text, slot in (("科目を追加", window.add_account), ("設定", window.open_settings),
                           ("データフォルダを開く", window.open_data_dir)):
            b = button(text)
            b.setObjectName("navButton")
            b.clicked.connect(slot)
            lay.addWidget(b)


class MainWindow(QMainWindow):
    PAGE_TRANSACTIONS, PAGE_ASSETS, PAGE_BREAKDOWN, PAGE_STATEMENT, PAGE_RETURN = (
        PAGE_TRANSACTIONS, PAGE_ASSETS, PAGE_BREAKDOWN, PAGE_STATEMENT, PAGE_RETURN)
    PAGE_TITLES = PAGE_TITLES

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
        self.add_button.clicked.connect(lambda: self.current_page().add())
        self.csv_button = button("CSVで保存")
        self.csv_button.clicked.connect(lambda: self.current_page().export_csv())
        self.pdf_button = button("PDFで保存", "primary")
        self.pdf_button.clicked.connect(lambda: self.current_page().export_pdf())
        header = QHBoxLayout()
        header.addLayout(heading, 1)
        header.addWidget(self.year_combo)
        header.addSpacing(8)
        header.addWidget(self.add_button)
        header.addWidget(self.csv_button)
        header.addWidget(self.pdf_button)

        # ---- 各画面（並びは PAGE_* の番号と同じ）
        self.transactions_page = TransactionsPage(ledger)
        self.assets_page = AssetsPage(ledger)
        self.breakdown_page = BreakdownPage(ledger)
        self.statement_page = StatementPage(ledger)
        self.return_page = ReturnPage(ledger)
        self.pages = QStackedWidget()
        for w in self._pages():
            self.pages.addWidget(w)
        self.transactions_page.saved.connect(self._after_save)
        self.transactions_page.deleted.connect(lambda: self.refresh_all())
        self.transactions_page.salary_requested.connect(self.open_salary_slip)
        self.assets_page.changed.connect(lambda: self.refresh_all())

        page = QWidget()
        page.setObjectName("page")
        page_lay = QVBoxLayout(page)
        page_lay.setContentsMargins(28, 24, 28, 24)
        page_lay.setSpacing(18)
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
        self.set_page(self.PAGE_TRANSACTIONS)

    def _pages(self) -> tuple[QWidget, ...]:
        return (self.transactions_page, self.assets_page, self.breakdown_page, self.statement_page,
                self.return_page)

    def current_page(self) -> Page:
        return self.pages.currentWidget()

    # ---------------------------------------------------------------- actions
    def _build_shortcuts(self) -> None:
        tp = self.transactions_page
        for seq, slot in (
            (QKeySequence.New, tp.add),
            (QKeySequence.Delete, tp.delete_selected),
            (QKeySequence.Find, tp.search.setFocus),
            (QKeySequence(Qt.Key_Return), tp.edit_selected),
        ):
            a = QAction(self, shortcut=seq)
            a.triggered.connect(slot)
            self.addAction(a)

    # ------------------------------------------------------------------ data
    def set_page(self, page: int) -> None:
        self.pages.setCurrentIndex(page)
        btn = self.sidebar.group.button(page)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.title.setText(self.PAGE_TITLES[page])
        current = self.current_page()
        self.add_button.setVisible(current.add_label is not None)
        if current.add_label is not None:
            self.add_button.setText(current.add_label)
        self.csv_button.setVisible(current.exportable)
        self.pdf_button.setVisible(current.exportable)
        self.refresh_all()

    def refresh_all(self, select_id: int | None = None) -> None:
        """年分の切り替えや保存のあとに、すべての画面を最新にする。"""
        year = self.current_year()
        self.transactions_page.refresh(year, select_id)
        for p in self._pages()[1:]:
            p.refresh(year)
        current = self.current_page()
        self.subtitle.setText(current.subtitle(year))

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

    # --------------------------------------------------------------- handlers
    def open_salary_slip(self, year: int, file: Path | None = None) -> None:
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

    def _after_save(self, tx_id: int) -> None:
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
