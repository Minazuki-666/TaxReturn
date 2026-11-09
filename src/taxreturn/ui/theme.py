"""見た目のテーマ（配色トークンと Qt スタイルシート）。

色はすべてここで定義し、画面側ではトークン名だけを使う。
OS がダークモードのときはダーク配色に切り替える。
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

# 日本語がきれいに出るフォントを OS ごとに優先順で並べる
FONT_FAMILIES = [
    "Yu Gothic UI",  # Windows
    "Hiragino Sans",  # macOS
    "Hiragino Kaku Gothic ProN",
    "Noto Sans CJK JP",  # Linux
    "Noto Sans JP",
    "Meiryo",
]


@dataclass(frozen=True)
class Tokens:
    bg: str
    surface: str
    surface_alt: str
    border: str
    text: str
    muted: str
    primary: str
    primary_hover: str
    primary_soft: str
    on_primary: str
    income: str
    income_soft: str
    expense: str
    expense_soft: str
    warn: str
    warn_soft: str
    sidebar: str
    sidebar_text: str
    sidebar_active: str
    sidebar_active_text: str
    selection: str


LIGHT = Tokens(
    bg="#F5F6F8",
    surface="#FFFFFF",
    surface_alt="#F9FAFB",
    border="#E4E7EC",
    text="#101828",
    muted="#667085",
    primary="#3355FF",
    primary_hover="#2441E0",
    primary_soft="#EEF1FF",
    on_primary="#FFFFFF",
    income="#067647",
    income_soft="#E7F8EF",
    expense="#C01048",
    expense_soft="#FFF0F3",
    warn="#B54708",
    warn_soft="#FFF6E5",
    sidebar="#0F1729",
    sidebar_text="#98A2B3",
    sidebar_active="#1D2939",
    sidebar_active_text="#FFFFFF",
    selection="#E8ECFF",
)

DARK = Tokens(
    bg="#0B0F17",
    surface="#131926",
    surface_alt="#182030",
    border="#253047",
    text="#E6EAF2",
    muted="#8A94A8",
    primary="#5B7BFF",
    primary_hover="#7590FF",
    primary_soft="#1C2545",
    on_primary="#FFFFFF",
    income="#47CD89",
    income_soft="#0F2A1E",
    expense="#FF7A99",
    expense_soft="#33141F",
    warn="#FDB022",
    warn_soft="#33250B",
    sidebar="#070A10",
    sidebar_text="#8A94A8",
    sidebar_active="#182030",
    sidebar_active_text="#FFFFFF",
    selection="#22305C",
)

_current: Tokens = LIGHT


def tokens() -> Tokens:
    return _current


def is_dark(app: QApplication) -> bool:
    hints = app.styleHints()
    scheme = getattr(hints, "colorScheme", None)
    return scheme is not None and scheme() == Qt.ColorScheme.Dark


THEMES = (("system", "OS の設定に合わせる"), ("light", "ライト"), ("dark", "ダーク"))


def dark_for(choice: str | None, app: QApplication) -> bool:
    """設定の値（system / light / dark）からダークにするかを決める。"""
    if choice == "dark":
        return True
    if choice == "light":
        return False
    return is_dark(app)


def _icon_dir(t: Tokens) -> Path:
    """スタイルシートで使うアイコン（▼ と ✓）を、テーマの色で SVG に書き出す。

    Qt のスタイルシートは data URL を読めないので、一時フォルダにファイルとして置く。
    """
    icons = {
        "arrow.svg": f'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
                     f'<path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="{t.muted}" stroke-width="1.6" '
                     f'stroke-linecap="round" stroke-linejoin="round"/></svg>',
        "check.svg": f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">'
                     f'<path d="M3.5 8.3 6.6 11.3 12.5 4.9" fill="none" stroke="{t.on_primary}" stroke-width="2" '
                     f'stroke-linecap="round" stroke-linejoin="round"/></svg>',
    }
    key = hashlib.sha1("".join(icons.values()).encode()).hexdigest()[:10]
    d = Path(tempfile.gettempdir()) / f"taxreturn-icons-{key}"
    d.mkdir(exist_ok=True)
    for name, svg in icons.items():
        f = d / name
        if not f.exists():
            f.write_text(svg, encoding="utf-8")
    return d


def stylesheet(t: Tokens) -> str:
    icons = _icon_dir(t).as_posix()  # Windows でもスタイルシートには / 区切りで書く
    return f"""
* {{ outline: none; }}
QWidget {{ color: {t.text}; font-size: 13px; }}
QMainWindow, QDialog, #page {{ background: {t.bg}; }}
QToolTip {{ background: {t.text}; color: {t.surface}; border: none; padding: 6px 8px; border-radius: 6px; }}

/* ---- サイドバー ---- */
#sidebar {{ background: {t.sidebar}; }}
#brand {{ color: #FFFFFF; font-size: 15px; font-weight: 700; padding: 4px 8px 16px 8px; }}
#brandSub {{ color: {t.sidebar_text}; font-size: 11px; padding: 0 8px; }}
#navButton {{
    color: {t.sidebar_text}; background: transparent; border: none; border-radius: 8px;
    padding: 9px 12px; text-align: left; font-size: 13px;
}}
#navButton:hover:enabled {{ background: {t.sidebar_active}; color: {t.sidebar_active_text}; }}
#navButton:checked {{ background: {t.sidebar_active}; color: {t.sidebar_active_text}; font-weight: 600; }}
#navButton:disabled {{ color: #475467; }}
#navSection {{ color: #475467; font-size: 11px; font-weight: 600; padding: 14px 12px 4px 12px; }}

/* ---- 見出し ---- */
#pageTitle {{ font-size: 22px; font-weight: 700; }}
#pageSubtitle {{ color: {t.muted}; }}
#sectionTitle {{ font-size: 15px; font-weight: 700; }}
#muted {{ color: {t.muted}; }}

/* ---- カード ---- */
#card {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 12px; }}
#notice {{ background: {t.warn_soft}; border: 1px solid {t.warn}; border-radius: 12px; }}
#notice QLabel {{ color: {t.text}; }}
#formLine {{ border-bottom: 1px solid {t.border}; }}
#formTotal {{ background: {t.surface_alt}; border-bottom: 1px solid {t.border}; }}
#formNo {{ color: {t.primary}; font-weight: 700; }}
#cardLabel {{ color: {t.muted}; font-size: 12px; }}
#cardValue {{ font-size: 22px; font-weight: 700; }}
#cardValue[tone="income"] {{ color: {t.income}; }}
#cardValue[tone="expense"] {{ color: {t.expense}; }}
#cardValue[tone="warn"] {{ color: {t.warn}; }}
#cardHint {{ color: {t.muted}; font-size: 11px; }}

/* ---- ボタン ---- */
QPushButton {{
    background: {t.surface}; color: {t.text}; border: 1px solid {t.border};
    border-radius: 8px; padding: 7px 14px; font-weight: 600;
}}
QPushButton:hover {{ background: {t.surface_alt}; }}
QPushButton:pressed {{ background: {t.border}; }}
QPushButton:disabled {{ color: {t.muted}; background: {t.surface_alt}; }}
QPushButton[variant="primary"] {{ background: {t.primary}; color: {t.on_primary}; border: 1px solid {t.primary}; }}
QPushButton[variant="primary"]:hover {{ background: {t.primary_hover}; border-color: {t.primary_hover}; }}
QPushButton[variant="danger"] {{ color: {t.expense}; }}
QPushButton[variant="danger"]:hover {{ background: {t.expense_soft}; }}
QPushButton[variant="ghost"] {{ background: transparent; border: none; color: {t.muted}; }}
QPushButton[variant="ghost"]:hover {{ color: {t.text}; background: {t.surface_alt}; }}

/* セグメント（すべて / 収入 / 支出） */
#segment {{ background: {t.surface_alt}; border: 1px solid {t.border}; border-radius: 9px; }}
#segment QPushButton {{ border: none; background: transparent; color: {t.muted}; border-radius: 7px; padding: 5px 12px; }}
#segment QPushButton:checked {{ background: {t.surface}; color: {t.text}; border: 1px solid {t.border}; }}

/* ---- 入力 ---- */
QLineEdit, QComboBox, QSpinBox, QDateEdit {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px;
    padding: 7px 10px; selection-background-color: {t.primary}; selection-color: {t.on_primary};
    min-height: 20px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus {{ border: 1px solid {t.primary}; }}
QLineEdit#search {{ padding-left: 12px; min-width: 240px; }}
QLineEdit#amount, QSpinBox#amount {{ font-size: 20px; font-weight: 700; padding: 8px 12px; }}
QComboBox::drop-down, QDateEdit::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow, QDateEdit::down-arrow {{ image: url("{icons}/arrow.svg"); width: 12px; height: 12px; }}
QSpinBox::up-button, QSpinBox::down-button {{ border: none; background: transparent; width: 20px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {t.surface_alt}; }}
QComboBox QAbstractItemView {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px; padding: 4px;
    selection-background-color: {t.primary_soft}; selection-color: {t.text};
}}
#statusChip {{ border-radius: 10px; padding: 3px 10px; font-size: 12px; font-weight: 600; }}
#statusChip[tone="ok"] {{ background: {t.income_soft}; color: {t.income}; }}
#statusChip[tone="warn"] {{ background: {t.warn_soft}; color: {t.warn}; }}
#statusChip[tone="off"] {{ background: {t.surface_alt}; color: {t.muted}; }}
#fieldLabel {{ color: {t.muted}; font-size: 12px; font-weight: 600; }}

/* ---- 表 ---- */
QTableView {{
    background: {t.surface}; border: none; gridline-color: transparent;
    selection-background-color: {t.selection}; selection-color: {t.text};
}}
QTableView::item {{ border-bottom: 1px solid {t.border}; padding: 0 10px; }}
QHeaderView::section {{
    background: {t.surface}; color: {t.muted}; border: none; border-bottom: 1px solid {t.border};
    padding: 10px; font-size: 12px; font-weight: 600;
}}
QTableCornerButton::section {{ background: {t.surface}; border: none; }}

/* ---- スクロールバー ---- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.border}; border-radius: 4px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t.border}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---- 証憑ドロップエリア ---- */
#dropZone {{ background: {t.surface_alt}; border: 1.5px dashed {t.border}; border-radius: 10px; }}
#dropZone[active="true"] {{ background: {t.primary_soft}; border-color: {t.primary}; }}
#dropZone[filled="true"] {{ background: {t.income_soft}; border: 1.5px solid {t.income}; }}

QMenu {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
QMenu::item:selected {{ background: {t.primary_soft}; color: {t.text}; }}
QMenuBar {{ background: {t.surface}; border-bottom: 1px solid {t.border}; }}
QMenuBar::item {{ padding: 6px 10px; background: transparent; }}
QMenuBar::item:selected {{ background: {t.surface_alt}; border-radius: 6px; }}
QMessageBox {{ background: {t.surface}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1.5px solid {t.muted}; border-radius: 4px;
    background: {t.surface}; }}
QCheckBox::indicator:checked {{ background: {t.primary}; border-color: {t.primary};
    image: url("{icons}/check.svg"); }}
"""


def apply(app: QApplication, dark: bool | None = None) -> Tokens:
    """アプリ全体にテーマを当てる。dark を省略すると OS の設定に合わせる。"""
    global _current
    if dark is None:
        dark = is_dark(app)
    _current = DARK if dark else LIGHT
    app.setStyle("Fusion")

    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSizeF(10)
    font.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(font)

    t = _current
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(t.bg))
    pal.setColor(QPalette.Base, QColor(t.surface))
    pal.setColor(QPalette.AlternateBase, QColor(t.surface_alt))
    pal.setColor(QPalette.Text, QColor(t.text))
    pal.setColor(QPalette.WindowText, QColor(t.text))
    pal.setColor(QPalette.ButtonText, QColor(t.text))
    pal.setColor(QPalette.Link, QColor(t.primary))
    pal.setColor(QPalette.LinkVisited, QColor(t.primary))
    pal.setColor(QPalette.Button, QColor(t.surface))
    pal.setColor(QPalette.Highlight, QColor(t.primary))
    pal.setColor(QPalette.HighlightedText, QColor(t.on_primary))
    pal.setColor(QPalette.PlaceholderText, QColor(t.muted))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(t))
    return t
