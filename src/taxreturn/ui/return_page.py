"""確定申告書（第一表・第二表）の記入値の画面と、源泉徴収票の入力。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLayout,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import tax_return
from taxreturn.core.accounts import IncomeType
from taxreturn.core.export import return_to_html, write_return_csv
from taxreturn.core.ledger import Ledger, LedgerError, SalarySlip
from taxreturn.ui.statement_page import _table, _yen_spin, html_to_pdf
from taxreturn.ui.widgets import AmountLabel, Card, Segment, button, label, repolish, yen

INCOME_TYPE_HELP = {
    IncomeType.MISC_OTHER: "研究奨励費（JST SPRING・大学のフェローシップなど）は、JST・大学の案内で雑所得とされています。"
                           "「業務」か「その他」かは案内に明記がないため、不明なら大学の説明会や税務署で確認してください。",
    IncomeType.MISC_BUSINESS: "原稿料・講演料・副業など、営利目的で継続して得ている雑所得はこちらです。",
    IncomeType.BUSINESS: "事業として行っている場合です。収支内訳書（一般用）を作って添付します。",
}


class SalarySlipDialog(QDialog):
    """源泉徴収票1枚ぶんの入力。"""

    def __init__(self, ledger: Ledger, year: int, slip: SalarySlip | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year = year
        self.slip = slip
        self.saved_id: int | None = None
        self.setWindowTitle("源泉徴収票の編集" if slip else "源泉徴収票を追加")
        self.setMinimumWidth(520)

        self.payer_edit = QLineEdit(placeholderText="例：北海道大学（TA）")
        self.payment_spin = _yen_spin()
        self.payment_spin.setObjectName("amount")
        self.withholding_spin = _yen_spin()
        self.social_spin = _yen_spin()
        self.memo_edit = QLineEdit(placeholderText="任意")
        self.error_label = label("", "statusChip")
        self.error_label.setProperty("tone", "warn")
        self.error_label.hide()

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        rows = (("支払者（勤務先）", self.payer_edit), ("支払金額", self.payment_spin),
                ("源泉徴収税額", self.withholding_spin), ("社会保険料等の金額", self.social_spin),
                ("メモ", self.memo_edit))
        for i, (title, w) in enumerate(rows):
            grid.addWidget(label(title, "fieldLabel"), i * 2, 0)
            grid.addWidget(w, i * 2 + 1, 0)

        self.save_button = button("保存", "primary")
        self.save_button.clicked.connect(self._save)
        cancel = button("キャンセル", "ghost")
        cancel.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addWidget(self.error_label)
        footer.addStretch(1)
        footer.addWidget(cancel)
        footer.addWidget(self.save_button)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(8)
        lay.addWidget(label(f"{year}年分 給与所得の源泉徴収票", "pageTitle"))
        lay.addWidget(label("勤務先（TA・RA・アルバイトなど）ごとに1枚ずつ入力します。"
                            "金額は源泉徴収票の同じ名前の欄をそのまま写してください。", "cardHint"))
        lay.addSpacing(8)
        lay.addLayout(grid)
        lay.addSpacing(12)
        lay.addLayout(footer)

        if slip is not None:
            self.payer_edit.setText(slip.payer)
            self.payment_spin.setValue(slip.payment)
            self.withholding_spin.setValue(slip.withholding)
            self.social_spin.setValue(slip.social_insurance)
            self.memo_edit.setText(slip.memo)

    def _save(self) -> None:
        s = SalarySlip(self.slip.id if self.slip else None, self.year, self.payer_edit.text(),
                       self.payment_spin.value(), self.withholding_spin.value(), self.social_spin.value(),
                       self.memo_edit.text().strip())
        try:
            if s.id is None:
                self.saved_id = self.ledger.add_salary_slip(s)
            else:
                self.ledger.update_salary_slip(s)
                self.saved_id = s.id
        except LedgerError as e:
            self.error_label.setText(str(e))
            self.error_label.show()
            return
        self.accept()


class FieldLine(QFrame):
    """第一表の1欄：記号・項目・金額。"""

    def __init__(self, f: tax_return.Field):
        super().__init__()
        self.setObjectName("formTotal" if f.total else "formLine")
        no = label(f.no, "formNo")
        no.setFixedWidth(28)
        no.setAlignment(Qt.AlignCenter)
        name = label(f.label)
        value = AmountLabel(f.amount)
        value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if f.total:
            name.setStyleSheet("font-weight: 700;")
            value.setStyleSheet("font-weight: 700;")
        elif f.amount == 0:
            value.setObjectName("muted")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 5, 14, 5)
        lay.setSpacing(10)
        lay.addWidget(no)
        lay.addWidget(name, 1)
        if f.note:
            lay.addWidget(label(f.note, "cardHint"))
        lay.addWidget(value)


def _card(title: str) -> tuple[Card, QVBoxLayout]:
    card = Card()
    lay = QVBoxLayout(card)
    lay.setContentsMargins(6, 12, 6, 10)
    lay.setSpacing(0)
    head = label(title, "sectionTitle")
    head.setContentsMargins(12, 0, 0, 6)
    lay.addWidget(head)
    return card, lay


class ReturnPage(QWidget):
    def __init__(self, ledger: Ledger, parent: QWidget | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year: int | None = None
        self.result: tax_return.TaxReturn | None = None

        # ---- 所得区分
        self.type_segment = Segment([(t.label, t) for t in
                                     (IncomeType.MISC_OTHER, IncomeType.MISC_BUSINESS, IncomeType.BUSINESS)])
        self.type_segment.changed.connect(self._set_income_type)
        self.type_help = label("", "cardHint")
        self.type_help.setWordWrap(True)
        settings = Card()
        sl = QVBoxLayout(settings)
        sl.setContentsMargins(18, 14, 18, 14)
        sl.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(label("帳簿の収入・経費の所得区分", "sectionTitle"))
        row.addStretch(1)
        row.addWidget(self.type_segment)
        sl.addLayout(row)
        sl.addWidget(self.type_help)

        # ---- 源泉徴収票
        self.slip_table = QTableWidget(0, 4)
        self.slip_table.setHorizontalHeaderLabels(["支払者", "支払金額", "源泉徴収税額", "社会保険料等"])
        self.slip_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.slip_table.setSelectionMode(QTableWidget.SingleSelection)
        self.slip_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.slip_table.setShowGrid(False)
        self.slip_table.setFrameShape(QFrame.NoFrame)
        self.slip_table.verticalHeader().setVisible(False)
        self.slip_table.verticalHeader().setDefaultSectionSize(40)
        self.slip_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hh = self.slip_table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        self.slip_table.horizontalHeaderItem(0).setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for j in (1, 2, 3):
            hh.setSectionResizeMode(j, QHeaderView.ResizeToContents)
            self.slip_table.horizontalHeaderItem(j).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.slip_table.doubleClicked.connect(lambda _: self.edit_slip())
        self.add_slip_button = button("＋  源泉徴収票を追加", "primary")
        self.add_slip_button.clicked.connect(self.add_slip)
        self.edit_slip_button = button("編集")
        self.edit_slip_button.clicked.connect(self.edit_slip)
        self.delete_slip_button = button("削除", "danger")
        self.delete_slip_button.clicked.connect(self.delete_slip)
        self.slip_empty = label("給与（TA・RA・アルバイトなど）がある場合は、勤務先から受け取った源泉徴収票を入力します。",
                                "muted")
        slips = Card()
        pl = QVBoxLayout(slips)
        pl.setContentsMargins(18, 14, 18, 12)
        pl.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(label("給与所得の源泉徴収票", "sectionTitle"))
        head.addStretch(1)
        for b in (self.edit_slip_button, self.delete_slip_button, self.add_slip_button):
            head.addWidget(b)
        pl.addLayout(head)
        pl.addWidget(self.slip_empty)
        pl.addWidget(self.slip_table)

        # ---- 確認事項
        self.warnings_card = Card()
        self.warnings_card.setObjectName("notice")
        self.warnings_layout = QVBoxLayout(self.warnings_card)
        self.warnings_layout.setContentsMargins(18, 12, 18, 12)

        # ---- 本体
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 4, 0)
        self.body_layout.setSpacing(16)
        self.body_layout.setSizeConstraint(QLayout.SetMinAndMaxSize)
        top = QVBoxLayout()
        top.setSpacing(16)
        top.addWidget(settings)
        top.addWidget(slips)
        top.addWidget(self.warnings_card)
        self.body_layout.addLayout(top)
        self.result_box = QVBoxLayout()
        self.result_box.setSpacing(16)
        self.body_layout.addLayout(self.result_box)
        self.body_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.body)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

    # ----------------------------------------------------------------- render
    def refresh(self, year: int) -> None:
        self.year = year
        self.result = tax_return.build(self.ledger, year)
        self.type_segment.blockSignals(True)
        self.type_segment.set_value(self.result.income_type)
        self.type_segment.blockSignals(False)
        self.type_help.setText(INCOME_TYPE_HELP[self.result.income_type])
        self._render_slips()
        self._render()

    def _render_slips(self) -> None:
        slips = self.result.salary_slips
        t = self.slip_table
        t.setRowCount(len(slips))
        for i, s in enumerate(slips):
            values = (s.payer, yen(s.payment), yen(s.withholding), yen(s.social_insurance))
            for j, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setData(Qt.UserRole, s.id)
                if j:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(i, j, item)
        t.setFixedHeight(44 + 40 * max(len(slips), 1))
        t.setVisible(bool(slips))
        self.slip_empty.setVisible(not slips)
        self.edit_slip_button.setVisible(bool(slips))
        self.delete_slip_button.setVisible(bool(slips))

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
        r = self.result
        self._clear(self.warnings_layout)
        for msg in r.warnings:
            w = label(f"⚠️  {msg}")
            w.setWordWrap(True)
            self.warnings_layout.addWidget(w)
        self.warnings_card.setVisible(bool(r.warnings))

        self._clear(self.result_box)
        # 第一表（左）と扶養の判定・所得の計算（右）
        cols = QHBoxLayout()
        cols.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(16)
        for section in dict.fromkeys(f.section for f in r.fields):
            card, cl = _card(section)
            for f in r.fields:
                if f.section == section:
                    cl.addWidget(FieldLine(f))
            left.addWidget(card)
        left.addStretch(1)
        right = QVBoxLayout()
        right.setSpacing(16)
        right.addWidget(self._checks_card())
        right.addWidget(self._calc_card())
        right.addStretch(1)
        cols.addLayout(left, 1)
        cols.addLayout(right, 1)
        self.result_box.addWidget(label("第一表", "pageSubtitle"))
        self.result_box.addLayout(cols)

        self.result_box.addWidget(label("第二表", "pageSubtitle"))
        card, cl = _card("所得の内訳（所得税及び復興特別所得税の源泉徴収税額）")
        if r.details:
            cl.addWidget(_table(["所得の種類", "種目", "給与などの支払者", "収入金額", "源泉徴収税額"],
                                [[d.kind, d.item, d.payer, d.revenue, d.withholding] for d in r.details],
                                {3, 4}))
        else:
            empty = label("記入する所得はありません", "muted")
            empty.setContentsMargins(12, 4, 0, 6)
            cl.addWidget(empty)
        self.result_box.addWidget(card)
        text = ("所得控除（基礎控除・国民年金・国民健康保険など）と税額は、この値を e-Tax の確定申告書等作成コーナーに"
                "入力して計算してください。欄の記号・番号は令和7年分の手引きに合わせています。")
        if r.income_type.is_misc:
            text = ("研究費（科研費・SPRING の研究費など）で支払った物は自分の支出ではないため、必要経費にできません。"
                    "授業料は大学の案内では必要経費にできるとされていますが、国税庁の明文は見当たりません。\n" + text)
        hint = label(text, "cardHint")
        hint.setWordWrap(True)
        self.result_box.addWidget(hint)

    def _checks_card(self) -> Card:
        r = self.result
        card, cl = _card(f"扶養などの判定（目安） ・ 合計所得金額 {yen(r.total_income)}")
        for c in r.checks:
            # 折り返す説明文は枠（QFrame）に入れると高さが足りなくなるため、カードのレイアウトに直接積む
            head = QHBoxLayout()
            head.setContentsMargins(12, 8, 14, 0)
            head.addWidget(label(c.title), 1)
            chip = label("対象" if c.ok else "対象外", "statusChip")
            chip.setProperty("tone", "ok" if c.ok else "off")
            repolish(chip)
            head.addWidget(chip)
            cl.addLayout(head)
            detail = label(c.detail, "cardHint")
            detail.setContentsMargins(12, 0, 14, 6)
            cl.addWidget(detail)
        note = label("年齢・学生かどうかなどの要件もあります。親の勤務先や税務署で確認してください。", "cardHint")
        note.setContentsMargins(12, 6, 12, 0)
        cl.addWidget(note)
        return card

    def _calc_card(self) -> Card:
        r = self.result
        card, cl = _card(f"{r.income_type.label}の計算")
        rows = [tax_return.Field("", "", "収入金額", r.revenue)]
        rows += [tax_return.Field("", "", f"　{name}", v) for name, v in r.expense_rows]
        rows.append(tax_return.Field("", "", "必要経費 計", r.expenses, total=True))
        rows.append(tax_return.Field("", "", "差引金額", r.profit, total=True, note="収入金額 − 必要経費"))
        for f in rows:
            cl.addWidget(FieldLine(f))
        return card

    # ---------------------------------------------------------------- actions
    def _set_income_type(self, value: IncomeType) -> None:
        if self.year is None:
            return
        self.ledger.set_income_type(self.year, value)
        self.refresh(self.year)

    def selected_slip_id(self) -> int | None:
        rows = self.slip_table.selectionModel().selectedRows() if self.slip_table.selectionModel() else []
        if not rows:
            return None
        return self.slip_table.item(rows[0].row(), 0).data(Qt.UserRole)

    def add_slip(self) -> int | None:
        dlg = SalarySlipDialog(self.ledger, self.year, parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.refresh(self.year)
            return dlg.saved_id
        return None

    def edit_slip(self) -> None:
        sid = self.selected_slip_id()
        if sid is None:
            return
        dlg = SalarySlipDialog(self.ledger, self.year, self.ledger.salary_slip(sid), parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.refresh(self.year)

    def delete_slip(self) -> None:
        sid = self.selected_slip_id()
        if sid is None:
            return
        s = self.ledger.salary_slip(sid)
        if QMessageBox.question(self, "源泉徴収票の削除", f"「{s.payer}」の源泉徴収票を削除しますか？") \
                != QMessageBox.Yes:
            return
        self.ledger.delete_salary_slip(sid)
        self.refresh(self.year)

    def export_csv(self, path: str | None = None) -> None:
        if self.result is None:
            return
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "CSVで保存", f"確定申告書_{self.year}年分.csv", "CSV (*.csv)")
        if path:
            write_return_csv(self.result, path)

    def export_pdf(self, path: str | None = None) -> None:
        if self.result is None:
            return
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "PDFで保存", f"確定申告書_{self.year}年分.pdf", "PDF (*.pdf)")
        if path:
            html_to_pdf(return_to_html(self.result), f"{self.year}年分 確定申告書 記入値", path)
