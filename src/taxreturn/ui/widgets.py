"""画面で使い回す部品。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from taxreturn.ui import theme


def button(text: str, variant: str | None = None, *, tooltip: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    if variant:
        b.setProperty("variant", variant)
    if tooltip:
        b.setToolTip(tooltip)
    return b


def label(text: str = "", name: str | None = None, *, wrap: bool = False) -> QLabel:
    """ラベルを作る。wrap=True なら幅に合わせて折り返す（長い説明文がはみ出さないように）。"""
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    if wrap:
        lb.setWordWrap(True)
    return lb


def copy_amount(v: int, anchor: QWidget | None = None) -> str:
    """金額をカンマ・¥なしの数字でクリップボードに入れ、「コピーしました」と短く出す。"""
    text = str(v)
    QGuiApplication.clipboard().setText(text)
    QToolTip.showText(QCursor.pos(), f"コピーしました：{text}", anchor, msecShowTime=1200)
    return text


class AmountLabel(QLabel):
    """記入値の金額。クリックで数字だけをコピーし、ドラッグでテキストとして選ぶこともできる。"""

    def __init__(self, amount: int):
        super().__init__(yen(amount))
        self.amount = amount
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("クリックでコピー（カンマ・¥なし）")

    def mouseReleaseEvent(self, e):  # noqa: N802
        super().mouseReleaseEvent(e)
        # ドラッグで選んだときは選択を優先し、ただのクリックならコピーする
        if e.button() == Qt.LeftButton and not self.hasSelectedText():
            copy_amount(self.amount, self)


def add_shadow(w: QWidget) -> None:
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(18)
    eff.setOffset(0, 2)
    eff.setColor(QColor(16, 24, 40, 18))
    w.setGraphicsEffect(eff)


def repolish(w: QWidget) -> None:
    """動的プロパティを変えたあとにスタイルシートを当て直す。"""
    w.style().unpolish(w)
    w.style().polish(w)


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        add_shadow(self)


class StatCard(Card):
    """サマリーの数字を1つ見せるカード。"""

    def __init__(self, title: str, tone: str | None = None, hint: str = ""):
        super().__init__()
        self.title = label(title, "cardLabel")
        self.value = label("—", "cardValue")
        if tone:
            self.value.setProperty("tone", tone)
        self.hint = label(hint, "cardHint")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(4)
        lay.addWidget(self.title)
        lay.addWidget(self.value)
        lay.addWidget(self.hint)

    def set(self, value: str, hint: str | None = None, tone: str | None = None) -> None:
        self.value.setText(value)
        if hint is not None:
            self.hint.setText(hint)
        if tone is not None:
            self.value.setProperty("tone", tone)
            repolish(self.value)


class Segment(QFrame):
    """「すべて / 収入 / 支出」のような択一ボタン。"""

    changed = Signal(object)

    def __init__(self, options: list[tuple[str, object]]):
        super().__init__()
        self.setObjectName("segment")
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._values: list[object] = []
        for i, (text, value) in enumerate(options):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.group.addButton(b, i)
            self._values.append(value)
            lay.addWidget(b)
        self.group.button(0).setChecked(True)
        self.group.idClicked.connect(lambda i: self.changed.emit(self._values[i]))

    def value(self) -> object:
        return self._values[self.group.checkedId()]

    def set_value(self, value: object) -> None:
        """値を選ぶ（changed シグナルは出す）。"""
        i = self._values.index(value)
        if self.group.checkedId() != i:
            self.group.button(i).setChecked(True)
            self.changed.emit(value)


class PillDelegate(QStyledItemDelegate):
    """「収入」「支出」「なし」などを角丸のラベルで描く。

    model.data(index, Qt.UserRole + 2) が "income" / "expense" / "warn" / "ok" のいずれかを返す前提。
    """

    TONE_ROLE = Qt.UserRole + 2

    def paint(self, painter: QPainter, option, index) -> None:
        t = theme.tokens()
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor(t.selection))
        text = index.data(Qt.DisplayRole) or ""
        tone = index.data(self.TONE_ROLE)
        fg, bg = {
            "income": (t.income, t.income_soft),
            "expense": (t.expense, t.expense_soft),
            "warn": (t.warn, t.warn_soft),
            "ok": (t.muted, t.surface_alt),
        }.get(tone, (t.muted, t.surface_alt))

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        font = QFont(option.font)
        # スタイルシートで px 指定しているとポイントサイズは -1 になる
        if font.pixelSize() > 0:
            font.setPixelSize(max(1, round(font.pixelSize() * 0.92)))
        elif font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() * 0.92)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        w = min(fm.horizontalAdvance(text) + 18, option.rect.width() - 12)
        h = fm.height() + 6
        r = QRectF(option.rect.left() + 10, option.rect.center().y() - h / 2 + 1, w, h)
        path = QPainterPath()
        path.addRoundedRect(r, h / 2, h / 2)
        painter.fillPath(path, QColor(bg))
        painter.setPen(QColor(fg))
        painter.drawText(r, Qt.AlignCenter, fm.elidedText(text, Qt.ElideRight, int(w) - 12))
        # 行の下線（スタイルシートの item 境界と揃える）
        painter.setPen(QColor(t.border))
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())
        painter.restore()


class DropZone(QFrame):
    """証憑ファイルをドラッグ＆ドロップまたはクリックで選ぶ場所。"""

    file_dropped = Signal(Path)
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(72)
        self.icon = label("📎")
        self.icon.setStyleSheet("font-size: 20px;")
        self.title = label("ここにレシート・領収書をドロップ")
        self.title.setStyleSheet("font-weight: 600;")
        self.sub = label("またはクリックしてファイルを選択（JPG / PNG / PDF）", "muted")
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        text.addWidget(self.sub)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)
        lay.addWidget(self.icon)
        lay.addLayout(text, 1)
        self.trailing = QHBoxLayout()
        lay.addLayout(self.trailing)

    def set_file(self, name: str | None, note: str = "") -> None:
        if name:
            self.icon.setText("✅")
            self.title.setText(name)
            self.sub.setText(note or "クリックで別のファイルに差し替え")
        else:
            self.icon.setText("📎")
            self.title.setText("ここにレシート・領収書をドロップ")
            self.sub.setText(note or "またはクリックしてファイルを選択（JPG / PNG / PDF）")
        self.setProperty("filled", bool(name))
        repolish(self)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self.clicked.emit()

    def dragEnterEvent(self, e):  # noqa: N802
        urls = e.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            self.setProperty("active", True)
            repolish(self)
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):  # noqa: N802
        self.setProperty("active", False)
        repolish(self)

    def dropEvent(self, e):  # noqa: N802
        self.setProperty("active", False)
        repolish(self)
        self.file_dropped.emit(Path(e.mimeData().urls()[0].toLocalFile()))
        e.acceptProposedAction()


def empty_state(icon: str, title: str, text: str, *, wrap: bool = False) -> QWidget:
    """一覧が空のときに出す案内（大きな絵文字・見出し・説明を中央に）。"""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.addStretch(1)
    icon_label = label(icon)
    icon_label.setStyleSheet("font-size: 36px;")
    for lb in (icon_label, label(title, "sectionTitle"), label(text, "muted", wrap=wrap)):
        lb.setAlignment(Qt.AlignCenter)
        lay.addWidget(lb)
    lay.addStretch(1)
    return w


def styled_table(row_height: int = 44):
    """一覧用の表（罫線なし・行選択・編集不可）。"""
    from PySide6.QtWidgets import QAbstractItemView, QTableView

    t = QTableView()
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setShowGrid(False)
    t.setWordWrap(False)
    t.setFrameShape(QFrame.NoFrame)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(row_height)
    t.horizontalHeader().setHighlightSections(False)
    return t


def yen(v: int) -> str:
    return f"¥{v:,}"
