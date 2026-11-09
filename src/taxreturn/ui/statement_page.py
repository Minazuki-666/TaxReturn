"""収支内訳書（一般用）の記入値の画面と、CSV／PDF の書き出し。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLayout,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import statement
from taxreturn.core.accounts import IncomeType
from taxreturn.core.export import to_html, write_csv
from taxreturn.core.ledger import Ledger, LedgerError, YearSettings
from taxreturn.ui.forms import (
    FormLine,
    amount_table,
    ask_save_path,
    clear_layout,
    html_to_pdf,
    section_card,
    transparent_scroll,
    yen_spin,
)
from taxreturn.ui.widgets import Card, button, label


def write_pdf(st: statement.Statement, path: Path | str) -> None:
    """A4 横で PDF にする。"""
    html_to_pdf(to_html(st), f"{st.year}年分 収支内訳書（一般用）記入値", path)


def _section(title: str, lines: list[statement.Line]) -> Card:
    card, lay = section_card(title)
    for ln in lines:
        # 合計欄だけ計算式（①＋②＋③など）を添え、ほかの欄の補足はかざしたときに出す
        lay.addWidget(FormLine(ln.no or "", ln.label, ln.amount, total=ln.total,
                               note=ln.note if ln.total else "", tooltip=ln.note))
    lay.addStretch(1)
    return card


class StatementPage(QWidget):
    add_label: str | None = None
    exportable = True

    def subtitle(self, year: int) -> str:
        it = self.ledger.year_settings(year).income_type
        note = "" if it is IncomeType.BUSINESS else (
            f" ・ {it.label}の年分は通常不要（業務の前々年収入が1,000万円超なら添付）")
        return f"{year}年分 収支内訳書（一般用）に記入する値{note}"

    def __init__(self, ledger: Ledger, parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year: int | None = None
        self.statement: statement.Statement | None = None

        # ---- 年ごとの入力
        self.opening_spin = yen_spin(step=1000)
        self.closing_spin = yen_spin(step=1000)
        self.family_spin = yen_spin(step=1000)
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
        scroll = transparent_scroll(self.body)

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

    def _render(self) -> None:
        st = self.statement
        assert st is not None
        clear_layout(self.warnings_layout)
        for msg in st.warnings:
            self.warnings_layout.addWidget(label(f"⚠️  {msg}", wrap=True))
        self.warnings_card.setVisible(bool(st.warnings))

        clear_layout(self.body_layout)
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
            cl.addWidget(amount_table(headers, rows, numeric))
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
            path = ask_save_path(self, "CSV", f"収支内訳書_{self.year}年分.csv")
        if path:
            write_csv(self.statement, path)

    def export_pdf(self, path: str | None = None) -> None:
        if self.statement is None:
            return
        if path is None:
            path = ask_save_path(self, "PDF", f"収支内訳書_{self.year}年分.pdf")
        if path:
            write_pdf(self.statement, path)
