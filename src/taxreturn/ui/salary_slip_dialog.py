"""源泉徴収票（給与所得）1枚ぶんの入力ダイアログ。写真・PDF から読み取って下書きを入れることもできる。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core import receipt_reader
from taxreturn.core.ledger import Ledger, LedgerError, SalarySlip
from taxreturn.ui.forms import yen_spin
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
from taxreturn.ui.widgets import DropZone, button, label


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
