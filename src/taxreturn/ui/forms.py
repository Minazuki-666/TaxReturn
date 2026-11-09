"""入力画面・記入値の画面で使い回す部品（入力欄・記入欄の1行・表・PDF の書き出しなど）。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, QMarginsF, QSizeF, Qt
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument
from PySide6.QtWidgets import (
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLayout,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from taxreturn.ui.widgets import AmountLabel, Card, copy_amount, label, yen

MAX_YEN = 2_000_000_000


# ------------------------------------------------------------------ 入力欄
def field(title: str, widget: QWidget | None = None, hint: str = "", *,
          layout: QLayout | None = None) -> QVBoxLayout:
    """見出し付きの入力欄（見出し・入力部品・補足の縦並び）。"""
    box = QVBoxLayout()
    box.setSpacing(6)
    box.addWidget(label(title, "fieldLabel"))
    if widget is not None:
        box.addWidget(widget)
    if layout is not None:
        box.addLayout(layout)
    if hint:
        box.addWidget(label(hint, "cardHint"))
    return box


def yen_spin(minimum: int = 0, step: int = 100) -> QSpinBox:
    """金額の入力欄（¥・桁区切り・右寄せ）。"""
    s = QSpinBox(minimum=minimum, maximum=MAX_YEN, prefix="¥ ", singleStep=step)
    s.setGroupSeparatorShown(True)
    s.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return s


def date_edit() -> QDateEdit:
    """日付の入力欄（カレンダー付き、yyyy/MM/dd）。"""
    e = QDateEdit(calendarPopup=True)
    e.setDisplayFormat("yyyy/MM/dd")
    return e


def qdate(d: date) -> QDate:
    return QDate(d.year, d.month, d.day)


# ---------------------------------------------------------- 記入値の画面
class FormLine(QFrame):
    """様式の1欄：欄番号（記号）・項目・金額。

    note は金額の左に小さく出す補足、tooltip は行にかざしたときの説明。
    """

    def __init__(self, no: str, text: str, amount: int, *, total: bool = False, note: str = "",
                 tooltip: str = ""):
        super().__init__()
        self.setObjectName("formTotal" if total else "formLine")
        no_label = label(no, "formNo")
        no_label.setFixedWidth(28)
        no_label.setAlignment(Qt.AlignCenter)
        name = label(text)
        if tooltip:
            self.setToolTip(tooltip)
        value = AmountLabel(amount)
        value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if total:
            name.setStyleSheet("font-weight: 700;")
            value.setStyleSheet("font-weight: 700;")
        elif amount == 0:
            value.setObjectName("muted")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 5, 14, 5)
        lay.setSpacing(10)
        lay.addWidget(no_label)
        lay.addWidget(name, 1)
        if note:
            lay.addWidget(label(note, "cardHint"))
        lay.addWidget(value)


def section_card(title: str) -> tuple[Card, QVBoxLayout]:
    """見出し付きのカード。返すレイアウトに FormLine などを並べる。"""
    card = Card()
    lay = QVBoxLayout(card)
    lay.setContentsMargins(6, 12, 6, 10)
    lay.setSpacing(0)
    head = label(title, "sectionTitle")
    head.setContentsMargins(12, 0, 0, 6)
    lay.addWidget(head)
    return card, lay


def amount_table(headers: list[str], rows: list[list], numeric: set[int]) -> QTableWidget:
    """記入値の表。numeric の列は金額として右寄せにし、クリックで数字だけをコピーできる。"""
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


def transparent_scroll(widget: QWidget) -> QScrollArea:
    """背景を透かした縦スクロール（ページ本体を包む）。"""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidget(widget)
    scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
    return scroll


def clear_layout(layout: QLayout) -> None:
    """レイアウトの中身（入れ子のレイアウトも）をすべて取り除く。"""
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


# -------------------------------------------------------------- 書き出し
def ask_save_path(parent: QWidget, kind: str, default_name: str) -> str:
    """「CSVで保存」「PDFで保存」の保存先を尋ねる。kind は "CSV" か "PDF"。取り消したら空文字。"""
    path, _ = QFileDialog.getSaveFileName(
        parent, f"{kind}で保存", default_name, f"{kind} (*.{kind.lower()})")
    return path


def html_to_pdf(html: str, title: str, path: Path | str) -> None:
    """HTML を A4 横の PDF にする。"""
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
