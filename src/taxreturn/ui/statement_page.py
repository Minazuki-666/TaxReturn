"""収支内訳書（一般用）の記入値の画面と、CSV／PDF の書き出し。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF, Qt
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLayout,
    QMessageBox,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import statement
from taxreturn.core.export import to_html, write_csv
from taxreturn.core.ledger import Ledger, LedgerError, YearSettings
from taxreturn.ui.widgets import AmountLabel, Card, button, label, copy_amount, yen


def write_pdf(st: statement.Statement, path: Path | str) -> None:
    """A4 横で PDF にする。"""
    html_to_pdf(to_html(st), f"{st.year}年分 収支内訳書（一般用）記入値", path)


def html_to_pdf(html: str, title: str, path: Path | str) -> None:
    writer = QPdfWriter(str(path))
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                                     QMarginsF(12, 12, 12, 12), QPageLayout.Millimeter))
    writer.setResolution(144)
    writer.setTitle(title)
    doc = QTextDocument()
    doc.setHtml(html)
    rect = writer.pageLayout().paintRectPixels(writer.resolution())
    doc.setPageSize(QSizeF(rect.width(), rect.height()))
    doc.print_(writer)


def _yen_spin() -> QSpinBox:
    s = QSpinBox(maximum=2_000_000_000, prefix="¥ ", singleStep=1000)
    s.setGroupSeparatorShown(True)
    s.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return s


class FormLine(QFrame):
    """1ページ目の1行：欄番号・項目・金額。"""

    def __init__(self, ln: statement.Line):
        super().__init__()
        self.setObjectName("formTotal" if ln.total else "formLine")
        no = label(ln.no or "", "formNo")
        no.setFixedWidth(28)
        no.setAlignment(Qt.AlignCenter)
        name = label(ln.label)
        if ln.note:
            self.setToolTip(ln.note)
        value = AmountLabel(ln.amount)
        value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if ln.total:
            name.setStyleSheet("font-weight: 700;")
            value.setStyleSheet("font-weight: 700;")
        if ln.amount == 0 and not ln.total:
            value.setObjectName("muted")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 5, 14, 5)
        lay.setSpacing(10)
        lay.addWidget(no)
        lay.addWidget(name, 1)
        if ln.note and ln.total:
            lay.addWidget(label(ln.note, "cardHint"))
        lay.addWidget(value)


def _section(title: str, lines: list[statement.Line]) -> Card:
    card = Card()
    lay = QVBoxLayout(card)
    lay.setContentsMargins(6, 12, 6, 10)
    lay.setSpacing(0)
    head = label(title, "sectionTitle")
    head.setContentsMargins(12, 0, 0, 6)
    lay.addWidget(head)
    for ln in lines:
        lay.addWidget(FormLine(ln))
    lay.addStretch(1)
    return card


def _table(headers: list[str], rows: list[list], numeric: set[int]) -> QTableWidget:
    t = QTableWidget(len(rows), len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionMode(QTableWidget.NoSelection)
    t.setFocusPolicy(Qt.NoFocus)
    t.setShowGrid(False)
    t.setFrameShape(QFrame.NoFrame)
    t.verticalHeader().setDefaultSectionSize(34)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True)
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            item = QTableWidgetItem(yen(v) if j in numeric and isinstance(v, int) else str(v))
            item.setTextAlignment((Qt.AlignRight if j in numeric else Qt.AlignLeft) | Qt.AlignVCenter)
            if j in numeric and isinstance(v, int):
                item.setData(Qt.UserRole, v)
                item.setToolTip("クリックでコピー（カンマ・¥なし）")
            t.setItem(i, j, item)
    # 金額のセルはクリックで数字だけをコピーする（e-Tax への転記用）
    def copy_cell(i: int, j: int) -> None:
        item = t.item(i, j)
        if item is not None and item.data(Qt.UserRole) is not None:
            copy_amount(item.data(Qt.UserRole), t.viewport())

    t.cellClicked.connect(copy_cell)
    t.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    t.resizeColumnsToContents()
    # 列が多い表は横スクロールが出るので、その高さぶんも確保する
    t.setFixedHeight(44 + 34 * max(len(rows), 1) + t.horizontalScrollBar().sizeHint().height())
    for j in numeric:
        if j < len(headers):
            t.horizontalHeaderItem(j).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return t


class StatementPage(QWidget):
    def __init__(self, ledger: Ledger, parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year: int | None = None
        self.statement: statement.Statement | None = None

        # ---- 年ごとの入力
        self.opening_spin = _yen_spin()
        self.closing_spin = _yen_spin()
        self.family_spin = _yen_spin()
        self.family_spin.setToolTip(
            "白色申告の事業専従者控除：配偶者は86万円、それ以外の親族は1人50万円と、"
            "⑲ ÷（専従者の数＋1）のいずれか低い金額（国税庁 No.2075）"
        )
        self.save_settings_button = button("反映", "primary")
        self.save_settings_button.clicked.connect(self._save_settings)
        inputs = Card()
        il = QGridLayout(inputs)
        il.setContentsMargins(18, 14, 18, 14)
        il.setHorizontalSpacing(16)
        il.setVerticalSpacing(6)
        il.addWidget(label("この年分に手で入れる値", "sectionTitle"), 0, 0, 1, 4)
        for col, (title, w) in enumerate((("⑤ 期首商品棚卸高", self.opening_spin),
                                          ("⑧ 期末商品棚卸高", self.closing_spin),
                                          ("⑳ 専従者控除", self.family_spin))):
            il.addWidget(label(title, "fieldLabel"), 1, col)
            il.addWidget(w, 2, col)
        il.addWidget(self.save_settings_button, 2, 3)
        il.addWidget(label("在庫のない事業では棚卸高は0円のままで構いません。期首は前年の期末から自動で入ります。",
                           "cardHint", wrap=True), 3, 0, 1, 4)

        # ---- 確認事項
        self.warnings_card = Card()
        self.warnings_card.setObjectName("notice")
        self.warnings_layout = QVBoxLayout(self.warnings_card)
        self.warnings_layout.setContentsMargins(18, 12, 18, 12)

        # ---- 本体（スクロール）
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 4, 0)
        self.body_layout.setSpacing(16)
        # 中身の高さぶんだけ伸びてスクロールさせる（ビューポートに押し縮められないように）
        self.body_layout.setSizeConstraint(QLayout.SetMinAndMaxSize)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.body)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        lay.addWidget(inputs)
        lay.addWidget(self.warnings_card)
        lay.addWidget(scroll, 1)

    # ----------------------------------------------------------------- render
    def refresh(self, year: int) -> None:
        self.year = year
        s = self.ledger.year_settings(year)
        self.opening_spin.setValue(s.opening_inventory)
        self.closing_spin.setValue(s.closing_inventory)
        self.family_spin.setValue(s.family_deduction)
        self.statement = statement.build(self.ledger, year)
        self._render()

    def _clear(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                self._clear(item.layout())

    def _render(self) -> None:
        st = self.statement
        assert st is not None
        self._clear(self.warnings_layout)
        for msg in st.warnings:
            self.warnings_layout.addWidget(label(f"⚠️  {msg}", wrap=True))
        self.warnings_card.setVisible(bool(st.warnings))

        self._clear(self.body_layout)
        sec = {name: [ln for ln in st.lines if ln.section == name]
               for name in ("収入金額", "売上原価", "経費", "所得金額")}
        page1 = QHBoxLayout()
        page1.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(16)
        left.addWidget(_section("収入金額", sec["収入金額"]))
        left.addWidget(_section("売上原価", sec["売上原価"]))
        left.addWidget(_section("所得金額", sec["所得金額"]))
        left.addStretch(1)
        page1.addLayout(left, 1)
        page1.addWidget(_section("経費", sec["経費"]), 1)
        self.body_layout.addWidget(label("1ページ目", "pageSubtitle"))
        self.body_layout.addLayout(page1)

        self.body_layout.addWidget(label("2ページ目", "pageSubtitle"))
        dep_rows = [[r.name, r.quantity, r.acquired, r.cost, r.method, r.useful_life, r.rate, r.months,
                     r.total, f"{r.business_ratio}%", r.expensed, r.closing, r.note] for r in st.depreciation]
        if dep_rows:
            dep_rows.append(["計", "", "", "", "", "", "", "",
                             sum(r.total for r in st.depreciation), "",
                             sum(r.expensed for r in st.depreciation),
                             sum(r.closing for r in st.depreciation), ""])
        self._add_table("減価償却費の計算",
                        ["名称", "数量", "取得年月", "取得価額", "方法", "耐用年数", "償却率", "期間",
                         "本年分の償却費", "事業割合", "必要経費算入額", "未償却残高", "摘要"],
                        dep_rows, {3, 8, 10, 11}, "この年に償却する資産はありません")
        for title, rows, heads, with_exp in (
            ("売上（収入）金額の明細", st.sales, ["売上先", "内容", "金額"], False),
            ("仕入金額の明細", st.purchases, ["仕入先", "内容", "金額"], False),
            ("地代家賃の内訳", st.rents, ["支払先", "賃借物件", "本年中の賃借料", "うち必要経費算入額"], True),
            ("利子割引料の内訳", st.interests, ["支払先", "内容", "本年中の利子割引料", "うち必要経費算入額"], True),
        ):
            data = [[r.name, r.detail, r.amount] + ([r.expensed] if with_exp else []) for r in rows]
            self._add_table(title, heads, data, {2, 3}, "該当する取引はありません")
        self.body_layout.addWidget(label(
            "欄番号は令和7年分の様式に合わせています。様式は年分ごとに改訂されることがあるため、"
            "転記の際はその年分の様式と照らし合わせてください。", "cardHint", wrap=True))
        self.body_layout.addStretch(1)

    def _add_table(self, title: str, headers: list[str], rows: list[list], numeric: set[int],
                   empty_text: str) -> None:
        card = Card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(6, 12, 6, 8)
        head = label(title, "sectionTitle")
        head.setContentsMargins(12, 0, 0, 4)
        cl.addWidget(head)
        if rows:
            cl.addWidget(_table(headers, rows, numeric))
        else:
            empty = label(empty_text, "muted")
            empty.setContentsMargins(12, 4, 0, 6)
            cl.addWidget(empty)
        self.body_layout.addWidget(card)

    # ---------------------------------------------------------------- actions
    def _save_settings(self) -> None:
        if self.year is None:
            return
        try:
            self.ledger.save_year_settings(YearSettings(
                self.year, self.opening_spin.value(), self.closing_spin.value(), self.family_spin.value(),
                self.ledger.year_settings(self.year).income_type))
        except LedgerError as e:
            QMessageBox.warning(self, "保存できません", str(e))
            return
        self.refresh(self.year)

    def export_csv(self, path: str | None = None) -> None:
        if self.statement is None:
            return
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "CSVで保存", f"収支内訳書_{self.year}年分.csv", "CSV (*.csv)")
        if path:
            write_csv(self.statement, path)

    def export_pdf(self, path: str | None = None) -> None:
        if self.statement is None:
            return
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "PDFで保存", f"収支内訳書_{self.year}年分.pdf", "PDF (*.pdf)")
        if path:
            write_pdf(self.statement, path)
