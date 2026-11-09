"""確定申告書（第一表・第二表）の記入値の画面と、源泉徴収票の入力。"""

from __future__ import annotations

from pathlib import Path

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
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import receipt_reader, tax_return
from taxreturn.core.accounts import IncomeType
from taxreturn.core.export import return_to_html, write_return_csv
from taxreturn.core.ledger import Ledger, LedgerError, SalarySlip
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
from taxreturn.ui.reading import (
    EVIDENCE_FILTER,
    READ_LABEL,
    READING_LABEL,
    ReaderFactory,
    ReadJob,
    accepts_single_file,
    dropped_file,
    prepare_reader,
    show_status,
    unsupported_file_message,
)
from taxreturn.ui.widgets import Card, DropZone, Segment, button, label, yen


INCOME_TYPE_HELP = {
    IncomeType.MISC_OTHER: "研究奨励費（JST SPRING・大学のフェローシップなど）は、JST・大学の案内で雑所得とされています。"
                           "「業務」か「その他」かは案内に明記がないため、不明なら大学の説明会や税務署で確認してください。",
    IncomeType.MISC_BUSINESS: "原稿料・講演料・副業など、営利目的で継続して得ている雑所得はこちらです。",
    IncomeType.BUSINESS: "事業として行っている場合です。収支内訳書（一般用）を作って添付します。",
}


class SalarySlipDialog(QDialog):
    """源泉徴収票1枚ぶんの入力。写真・PDF から読み取って下書きを入れることもできる。"""

    def __init__(self, ledger: Ledger, year: int, slip: SalarySlip | None = None,
                 parent: QWidget | None = None, reader_factory: ReaderFactory | None = None,
                 file: Path | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.year = year
        self.slip = slip
        self.saved_id: int | None = None
        self.reader_factory = reader_factory or (lambda: receipt_reader.default_reader(ledger.data_dir))
        self.file: Path | None = None
        self.reading = False
        self._read_job = ReadJob()
        self._read_job.done.connect(self._on_read_done)
        self._read_job.failed.connect(self._on_read_failed)
        self.setWindowTitle("源泉徴収票の編集" if slip else "源泉徴収票を追加")
        self.setMinimumWidth(560)
        self.setAcceptDrops(True)

        # ---- 写真・PDF から読み取る
        self.drop_zone = DropZone()
        self.drop_zone.clicked.connect(self._pick_file)
        self.drop_zone.file_dropped.connect(self.set_file)
        self.read_button = button(READ_LABEL, "primary",
                                  tooltip="源泉徴収票の写真・PDF から支払者・支払金額・源泉徴収税額などを読み取ります")
        self.read_button.clicked.connect(lambda: self.read_file())
        self.drop_zone.trailing.addWidget(self.read_button)
        self.read_status = label("", "statusChip")
        self.read_status.setWordWrap(True)
        self.read_status.hide()
        self._update_file()

        self.payer_edit = QLineEdit(placeholderText="例：北海道大学（TA）")
        self.payer_ref_edit = QLineEdit(placeholderText="例：1234567890123（13桁）、または 札幌市北区北8条西5丁目")
        self.payment_spin = yen_spin(step=1000)
        self.payment_spin.setObjectName("amount")
        self.withholding_spin = yen_spin(step=1000)
        self.social_spin = yen_spin(step=1000)
        self.memo_edit = QLineEdit(placeholderText="任意")
        self.error_label = label("", "statusChip")
        self.error_label.setProperty("tone", "warn")
        self.error_label.hide()

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        rows = (("支払者（勤務先）の名称", self.payer_edit),
                ("支払者の法人番号又は所在地（第二表に書きます）", self.payer_ref_edit),
                ("支払金額", self.payment_spin),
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
        sub = label("勤務先（TA・RA・アルバイトなど）ごとに1枚ずつ入力します。"
                    "金額は源泉徴収票の同じ名前の欄をそのまま写してください。", "cardHint")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        lay.addSpacing(8)
        lay.addWidget(self.drop_zone)
        lay.addWidget(self.read_status)
        lay.addSpacing(4)
        lay.addLayout(grid)
        lay.addSpacing(12)
        lay.addLayout(footer)

        if slip is not None:
            self.payer_edit.setText(slip.payer)
            self.payment_spin.setValue(slip.payment)
            self.withholding_spin.setValue(slip.withholding)
            self.social_spin.setValue(slip.social_insurance)
            self.memo_edit.setText(slip.memo)
            self.payer_ref_edit.setText(slip.payer_ref)
        if file is not None:
            self.set_file(Path(file))
            self.read_file(quiet_if_unset=True)

    # ------------------------------------------------------------ 読み取り
    def _update_file(self) -> None:
        if self.file is not None:
            self.drop_zone.set_file(self.file.name, "読み取りに使うだけで、ファイルは保存しません")
        else:
            self.drop_zone.set_file(None, "源泉徴収票の写真か PDF をドロップすると読み取れます（任意）")
            self.drop_zone.title.setText("ここに源泉徴収票をドロップ")
        self.read_button.setVisible(self.file is not None)
        self.read_button.setEnabled(self.file is not None and not self.reading)

    def _show_read_status(self, text: str, tone: str | None) -> None:
        show_status(self.read_status, text, tone)

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "源泉徴収票のファイルを選択", "", EVIDENCE_FILTER)
        if path:
            self.set_file(Path(path))

    def set_file(self, path: Path) -> None:
        problem = unsupported_file_message(path, "読み取れません")
        if problem:
            self._show_read_status(problem, "warn")
            return
        self.file = path
        self._update_file()

    def dragEnterEvent(self, event):  # noqa: N802 (Qt の命名)
        if accepts_single_file(event):
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        self.set_file(dropped_file(event))
        event.acceptProposedAction()

    def read_file(self, quiet_if_unset: bool = False) -> None:
        """源泉徴収票を別スレッドで読み取り、終わったら入力欄に入れる（保存はしない）。"""
        if self.file is None or self.reading:
            return
        reader = prepare_reader(
            self.reader_factory, self._show_read_status, quiet_if_unset=quiet_if_unset,
            unset_message="読み取りには AI の設定が必要です。左下の「設定」で使う AI を登録してください。")
        if reader is None:
            return
        self.reading = True
        self.read_button.setText(READING_LABEL)
        self._update_file()
        self._show_read_status("源泉徴収票を読み取っています（数秒〜数十秒かかります）", None)
        path = self.file
        self._read_job.start(lambda: reader.read_slip(path))

    def _finish_reading(self) -> None:
        self.reading = False
        self.read_button.setText(READ_LABEL)
        self._update_file()

    def _on_read_failed(self, message: str) -> None:
        self._finish_reading()
        self._show_read_status(message, "warn")

    def _on_read_done(self, draft: receipt_reader.SlipDraft) -> None:
        self._finish_reading()
        self.apply_draft(draft)
        notes = list(draft.notes)
        if draft.year is not None and draft.year != self.year:
            notes.insert(0, f"{draft.year}年分の源泉徴収票のようです（いまは {self.year}年分を入力中）")
        text = "読み取った内容を入れました。保存する前に源泉徴収票と見比べてください。"
        self._show_read_status(text + (f"　⚠️ {'・'.join(notes)}" if notes else ""), "warn" if notes else "ok")

    def apply_draft(self, draft: receipt_reader.SlipDraft) -> None:
        if draft.payer:
            self.payer_edit.setText(draft.payer)
        if draft.payer_ref:
            self.payer_ref_edit.setText(draft.payer_ref)
        self.payment_spin.setValue(draft.payment)
        self.withholding_spin.setValue(draft.withholding)
        self.social_spin.setValue(draft.social_insurance)

    # ------------------------------------------------------------------ save
    def _save(self) -> None:
        s = SalarySlip(self.slip.id if self.slip else None, self.year, self.payer_edit.text(),
                       self.payment_spin.value(), self.withholding_spin.value(), self.social_spin.value(),
                       self.memo_edit.text().strip(), self.payer_ref_edit.text())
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


def field_line(f: tax_return.Field) -> FormLine:
    """第一表の1欄：記号・項目・金額。"""
    return FormLine(f.no, f.label, f.amount, total=f.total, note=f.note)


class ReturnPage(QWidget):
    add_label: str | None = None
    exportable = True

    @staticmethod
    def subtitle(year: int) -> str:
        return f"{year}年分 確定申告書（第一表・第二表）に記入する値"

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
        self.add_slip_button.clicked.connect(lambda: self.add_slip())
        self.edit_slip_button = button("編集")
        self.edit_slip_button.clicked.connect(self.edit_slip)
        self.delete_slip_button = button("削除", "danger")
        self.delete_slip_button.clicked.connect(self.delete_slip)
        self.slip_empty = label("給与（TA・RA・アルバイトなど）は「取引」ではなくここに、勤務先から受け取った源泉徴収票を"
                                "入力します。源泉徴収票の写真・PDF から読み取ることもできます。", "muted")
        self.slip_empty.setWordWrap(True)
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
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(transparent_scroll(self.body))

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

    def _render(self) -> None:
        r = self.result
        clear_layout(self.warnings_layout)
        for msg in r.warnings:
            w = label(f"⚠️  {msg}")
            w.setWordWrap(True)
            self.warnings_layout.addWidget(w)
        self.warnings_card.setVisible(bool(r.warnings))

        clear_layout(self.result_box)
        # 第一表（左）と所得の計算（右）
        cols = QHBoxLayout()
        cols.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(16)
        for section in dict.fromkeys(f.section for f in r.fields):
            card, cl = section_card(section)
            for f in r.fields:
                if f.section == section:
                    cl.addWidget(field_line(f))
            left.addWidget(card)
        left.addStretch(1)
        right = QVBoxLayout()
        right.setSpacing(16)
        right.addWidget(self._calc_card())
        right.addStretch(1)
        cols.addLayout(left, 1)
        cols.addLayout(right, 1)
        self.result_box.addWidget(label("第一表", "pageSubtitle"))
        self.result_box.addLayout(cols)

        self.result_box.addWidget(label("第二表", "pageSubtitle"))
        card, cl = section_card("所得の内訳（所得税及び復興特別所得税の源泉徴収税額）")
        if r.details:
            cl.addWidget(amount_table(["所得の種類", "種目", "給与などの支払者", "法人番号又は所在地", "収入金額", "源泉徴収税額"],
                                [[d.kind, d.item, d.payer, d.payer_ref, d.revenue, d.withholding]
                                 for d in r.details],
                                {4, 5}))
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

    def _calc_card(self) -> Card:
        r = self.result
        card, cl = section_card(f"{r.income_type.label}の計算")
        rows = [tax_return.Field("", "", "収入金額", r.revenue)]
        rows += [tax_return.Field("", "", f"　{name}", v) for name, v in r.expense_rows]
        rows.append(tax_return.Field("", "", "必要経費 計", r.expenses, total=True))
        rows.append(tax_return.Field("", "", "差引金額", r.profit, total=True, note="収入金額 − 必要経費"))
        for f in rows:
            cl.addWidget(field_line(f))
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

    def add_slip(self, file: Path | None = None) -> int | None:
        dlg = SalarySlipDialog(self.ledger, self.year, parent=self, file=file)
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
            path = ask_save_path(self, "CSV", f"確定申告書_{self.year}年分.csv")
        if path:
            write_return_csv(self.result, path)

    def export_pdf(self, path: str | None = None) -> None:
        if self.result is None:
            return
        if path is None:
            path = ask_save_path(self, "PDF", f"確定申告書_{self.year}年分.pdf")
        if path:
            html_to_pdf(return_to_html(self.result), f"{self.year}年分 確定申告書 記入値", path)
