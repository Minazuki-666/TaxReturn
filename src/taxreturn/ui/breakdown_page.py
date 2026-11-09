"""経費の内訳（科目別）の画面。

1系列の大きさ比べなので、1色の横棒グラフ＋金額・構成比の表にする。
並びは収支内訳書の科目順（申告書と見比べやすいように）。金額順にも切り替えられる。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import BreakdownRow, Ledger
from taxreturn.ui import theme
from taxreturn.ui.widgets import Card, Segment, StatCard, label, yen

NAME_W, VALUE_W, SHARE_W, BAR_H = 150, 120, 64, 12


class Bar(QWidget):
    """横棒1本。最大値に対する割合で長さを決める。端は4pxの角丸。"""

    def __init__(self, fraction: float):
        super().__init__()
        self.fraction = max(0.0, min(1.0, fraction))
        self.setMinimumHeight(BAR_H + 8)

    def paintEvent(self, _):  # noqa: N802
        t = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        y = (self.height() - BAR_H) / 2
        track = QPainterPath()
        track.addRoundedRect(QRectF(0, y, self.width(), BAR_H), 4, 4)
        p.fillPath(track, QColor(t.surface_alt))
        w = self.width() * self.fraction
        if w > 0:
            bar = QPainterPath()
            bar.addRoundedRect(QRectF(0, y, max(w, 4), BAR_H), 4, 4)
            p.fillPath(bar, QColor(t.primary))


class BreakdownRowWidget(QFrame):
    def __init__(self, row: BreakdownRow, max_amount: int):
        super().__init__()
        self.setObjectName("breakdownRow")
        name = label(row.account.name)
        name.setFixedWidth(NAME_W)
        if row.account.code == "depreciation":
            name.setToolTip("固定資産台帳から計算")
        self.bar = Bar(row.amount / max_amount if max_amount else 0)
        value = label(yen(row.amount))
        value.setFixedWidth(VALUE_W)
        value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        value.setStyleSheet("font-weight: 700;")
        share = label(f"{row.share * 100:.1f}%", "muted")
        share.setFixedWidth(SHARE_W)
        share.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        unit = "資産" if row.account.code == "depreciation" else "明細"
        self.setToolTip(f"{row.account.name}：{yen(row.amount)}（{row.share * 100:.1f}%・{unit} {row.count} 件）")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 6, 16, 6)
        lay.setSpacing(14)
        lay.addWidget(name)
        lay.addWidget(self.bar, 1)
        lay.addWidget(value)
        lay.addWidget(share)


class BreakdownPage(QWidget):
    def __init__(self, ledger: Ledger, parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year: int | None = None

        self.total_card = StatCard("経費の合計", "expense", "減価償却費を含む・事業割合を反映")
        self.top_card = StatCard("いちばん大きい科目", None)
        self.dep_card = StatCard("うち減価償却費", None)
        cards = QHBoxLayout()
        cards.setSpacing(14)
        for c in (self.total_card, self.top_card, self.dep_card):
            cards.addWidget(c, 1)

        self.kind_segment = Segment([("経費", Kind.EXPENSE), ("収入", Kind.INCOME)])
        self.order_segment = Segment([("申告書の順", "form"), ("金額の大きい順", "amount")])
        self.kind_segment.changed.connect(lambda _: self._render())
        self.order_segment.changed.connect(lambda _: self._render())
        head = QHBoxLayout()
        head.setContentsMargins(16, 14, 16, 6)
        self.section_title = label("科目ごとの内訳", "sectionTitle")
        head.addWidget(self.section_title)
        head.addStretch(1)
        head.addWidget(self.kind_segment)
        head.addSpacing(8)
        head.addWidget(self.order_segment)

        col_head = QHBoxLayout()
        col_head.setContentsMargins(16, 4, 16, 4)
        col_head.setSpacing(14)
        for text, w in (("科目", NAME_W), ("", 0), ("計上額", VALUE_W), ("構成比", SHARE_W)):
            lb = label(text, "fieldLabel")
            if w:
                lb.setFixedWidth(w)
                if text != "科目":
                    lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                col_head.addWidget(lb)
            else:
                col_head.addWidget(lb, 1)

        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 8)
        self.rows_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.rows_host)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")

        self.footnote = label("", "cardHint")
        self.footnote.setContentsMargins(16, 0, 16, 10)
        self.footnote.setWordWrap(True)

        chart_card = Card()
        cl = QVBoxLayout(chart_card)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addLayout(head)
        cl.addLayout(col_head)
        cl.addWidget(scroll, 1)
        cl.addWidget(self.footnote)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addLayout(cards)
        lay.addWidget(chart_card, 1)

    def refresh(self, year: int) -> None:
        self.year = year
        expense = self.ledger.breakdown(year, Kind.EXPENSE)
        total = sum(r.amount for r in expense)
        self.total_card.set(yen(total))
        if expense:
            top = max(expense, key=lambda r: r.amount)
            self.top_card.set(top.account.name, f"{yen(top.amount)}（{top.share * 100:.1f}%）")
        else:
            self.top_card.set("—", "")
        depr = next((r.amount for r in expense if r.account.code == "depreciation"), 0)
        self.dep_card.set(yen(depr), f"経費の {depr / total * 100:.1f}%" if total else "")
        self._render()

    def rows(self) -> list[BreakdownRow]:
        rows = self.ledger.breakdown(self.year, self.kind_segment.value())
        if self.order_segment.value() == "amount":
            rows.sort(key=lambda r: r.amount, reverse=True)
        return rows

    def _render(self) -> None:
        if self.year is None:
            return
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        rows = self.rows()
        is_expense = self.kind_segment.value() is Kind.EXPENSE
        self.section_title.setText("経費の科目ごとの内訳" if is_expense else "収入の内訳")
        if not rows:
            empty = label("この年の記録はまだありません", "muted")
            empty.setAlignment(Qt.AlignCenter)
            empty.setMinimumHeight(160)
            self.rows_layout.addWidget(empty)
        mx = max((r.amount for r in rows), default=0)
        for r in rows:
            self.rows_layout.addWidget(BreakdownRowWidget(r, mx))
        self.rows_layout.addStretch(1)
        self.footnote.setText(
            "減価償却費は固定資産台帳から計算した必要経費算入額です。固定資産の購入額そのものは経費に含めていません。"
            if is_expense else ""
        )
