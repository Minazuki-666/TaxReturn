"""取引の入力・編集ダイアログ。

1枚の証憑（レシート・領収書）＝1取引。品目ごとに科目や家事按分を分けたいときは明細を追加する。
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Kind
from taxreturn.core import receipt_reader
from taxreturn.core.tax_return import salary_word
from taxreturn.core.ledger import (
    Ledger,
    LedgerError,
    Transaction,
    TransactionDraft,
)
from taxreturn.ui.forms import date_edit, field, qdate, yen_spin
from taxreturn.ui.line_editor import LinesEditor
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
from taxreturn.ui.widgets import DropZone, Segment, button, label, repolish

# 証憑の変更内容：None＝変更なし／Path＝新しいファイルを取り込む／REMOVE＝外す
REMOVE: Final = "remove"
EvidenceChange = Path | Literal["remove"] | None

SALARY_HINT = ("TA・RA・アルバイトなどの給与は、ここ（帳簿の収入）ではなく「確定申告書」画面の源泉徴収票に入れます。"
               "帳簿に入れると雑所得などの収入になり、給与所得控除が引かれません。")


def ask_salary(parent: QWidget, word: str) -> str:
    """給与らしい収入を保存しようとしたときに確かめる。"slip"（源泉徴収票へ）/ "save" / "cancel" を返す。"""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle("給与ではありませんか？")
    box.setText(f"「{word}」とあるため、給与（TA・RA・アルバイトなど）のようです。")
    box.setInformativeText(
        "給与は帳簿の収入ではなく、源泉徴収票として入力します（給与所得控除が引かれます）。\n"
        "給与ではない収入（研究奨励費・謝金・原稿料など）なら、このまま保存してください。")
    slip = box.addButton("源泉徴収票として入力", QMessageBox.AcceptRole)
    save = box.addButton("このまま保存", QMessageBox.DestructiveRole)
    box.addButton("キャンセル", QMessageBox.RejectRole)
    box.setDefaultButton(slip)
    box.exec()
    clicked = box.clickedButton()
    return "slip" if clicked is slip else "save" if clicked is save else "cancel"



class TransactionDialog(QDialog):
    """取引1件を入力する。保存を押すとその場で帳簿に保存し、失敗したら閉じずにエラーを出す。"""

    def __init__(self, ledger: Ledger, tx: Transaction | None = None, parent: QWidget | None = None,
                 default_year: int | None = None, reader_factory: ReaderFactory | None = None,
                 auto_read: bool | None = None):
        super().__init__(parent)
        self.ledger = ledger
        self.tx = tx
        # 証憑の読み取りの仕組み（テストでは差し替える）
        self.reader_factory = reader_factory or (lambda: receipt_reader.default_reader(ledger.data_dir))
        # 証憑を入れたらすぐ読み取るか（設定画面で選ぶ）
        self.auto_read = (bool(receipt_reader.load_config(ledger.data_dir).get("auto_read"))
                          if auto_read is None else auto_read)
        self._read_job = ReadJob()
        self._read_job.done.connect(self._on_read_done)
        self._read_job.failed.connect(self._on_read_failed)
        self.reading = False
        self.saved_id: int | None = None
        # 「源泉徴収票として入力」を選んで閉じたとき True。呼び出し元が源泉徴収票の入力を開く
        self.salary_requested = False
        self._evidence_change: EvidenceChange = None

        self.setWindowTitle("取引の編集" if tx else "取引の追加")
        self.setAcceptDrops(True)
        self.setMinimumWidth(780)

        # ---- 取引全体（証憑1枚分）
        self.date_edit = date_edit()
        self.kind_segment = Segment([(k.label, k) for k in (Kind.EXPENSE, Kind.INCOME)])
        self.counterparty_edit = QLineEdit(placeholderText="例：Amazon、〇〇文具店")
        self.total_spin = yen_spin()
        self.total_spin.setObjectName("amount")
        self.memo_edit = QLineEdit(placeholderText="任意（例：注文番号）")

        top = QGridLayout()
        top.setHorizontalSpacing(16)
        top.setVerticalSpacing(14)
        top.addLayout(field("取引日", self.date_edit), 0, 0)
        top.addLayout(field("取引分類", self.kind_segment), 0, 1)
        top.addLayout(field("取引先", self.counterparty_edit), 1, 0)
        top.addLayout(field("証憑の合計（税込）", self.total_spin), 1, 1)
        top.setColumnStretch(0, 1)
        top.setColumnStretch(1, 1)

        # ---- 収入を選んだときの、給与の入れ先の案内
        self.salary_hint = QWidget()
        sh = QHBoxLayout(self.salary_hint)
        sh.setContentsMargins(0, 8, 0, 0)
        self.salary_hint_label = label(SALARY_HINT, "statusChip")
        self.salary_hint_label.setWordWrap(True)
        self.salary_button = button("源泉徴収票の入力へ", "ghost",
                                    tooltip="この画面を閉じて、確定申告書の画面で源泉徴収票を追加します")
        self.salary_button.clicked.connect(self.switch_to_salary)
        sh.addWidget(self.salary_hint_label, 1)
        sh.addWidget(self.salary_button)
        self.salary_hint.setVisible(False)

        # ---- 明細
        self.lines = LinesEditor(ledger, self.kind, lambda: self.date_edit.date().year(),
                                 self.total_spin.value)

        # ---- 証憑
        self.drop_zone = DropZone()
        self.drop_zone.clicked.connect(self._pick_evidence)
        self.drop_zone.file_dropped.connect(self.set_evidence_file)
        self.remove_evidence_btn = button("外す", "ghost")
        self.remove_evidence_btn.clicked.connect(self._remove_evidence)
        self.read_button = button(READ_LABEL, "primary",
                                  tooltip="証憑の写真・PDF から取引日・取引先・金額・明細を読み取り、下書きとして入れます")
        self.read_button.clicked.connect(lambda: self.read_evidence())
        self.drop_zone.trailing.addWidget(self.read_button)
        self.drop_zone.trailing.addWidget(self.remove_evidence_btn)
        self.read_status = label("", "statusChip")
        self.read_status.setWordWrap(True)
        self.read_status.setVisible(False)

        # ---- ヘッダーとフッター
        title = label("取引を編集" if tx else "取引を追加", "pageTitle")
        sub = label("レシート・領収書1枚につき1件。品目が複数あるときは明細で分けます。", "pageSubtitle")
        self.cancel_button = button("キャンセル")
        self.cancel_button.clicked.connect(self.reject)
        self.save_button = button("保存", "primary")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.save_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 22)
        layout.setSpacing(6)
        layout.addWidget(title)
        layout.addWidget(sub)
        layout.addSpacing(14)
        # 証憑を先に入れて「読み取って入力」できるよう、いちばん上に置く
        layout.addLayout(field("証憑（レシート・領収書）", self.drop_zone))
        layout.addWidget(self.read_status)
        layout.addSpacing(12)
        layout.addLayout(top)
        layout.addWidget(self.salary_hint)
        layout.addSpacing(18)
        self.lines.add_to(layout)
        layout.addSpacing(10)
        layout.addLayout(field("メモ", self.memo_edit))
        layout.addSpacing(18)
        layout.addLayout(footer)

        self.kind_segment.changed.connect(lambda _: self._on_kind_changed())
        self.date_edit.dateChanged.connect(self._on_date_changed)
        self.total_spin.valueChanged.connect(lambda _: self.lines.total_changed())

        self._load(tx, default_year)

    # ------------------------------------------------------------------ load
    def _load(self, tx: Transaction | None, default_year: int | None) -> None:
        if tx is None:
            today = QDate.currentDate()
            if default_year and default_year != today.year():
                today = QDate(default_year, 12, 31)
            self.date_edit.setDate(today)
            self.kind_segment.set_value(Kind.EXPENSE)
            self.lines.add_line()
        else:
            self.date_edit.setDate(qdate(tx.tx_date))
            self.kind_segment.set_value(tx.kind)
            self.counterparty_edit.setText(tx.counterparty)
            self.memo_edit.setText(tx.memo)
            self.total_spin.blockSignals(True)
            self.total_spin.setValue(tx.total)
            self.total_spin.blockSignals(False)
            for ln in tx.lines:
                row = self.lines.add_line()
                row.select_account(ln.account.id)
                row.description_edit.setText(ln.description)
                row.amount_spin.setValue(ln.amount)
                row.ratio_spin.setValue(ln.business_ratio)
        self.lines.refresh()
        self._update_evidence()

    def kind(self) -> Kind:
        return self.kind_segment.value()

    def _on_date_changed(self, d) -> None:
        self.lines.year_changed(d.year())

    def _on_kind_changed(self, salary: bool = False) -> None:
        self.lines.reload_accounts()
        income = self.kind() is Kind.INCOME
        self.salary_hint.setVisible(income or salary)
        self.salary_hint_label.setProperty("tone", "warn" if salary else "")
        repolish(self.salary_hint_label)

    def switch_to_salary(self) -> None:
        """取引は保存せずに閉じ、源泉徴収票の入力に切り替える（証憑のファイルは引き継ぐ）。"""
        self.salary_requested = True
        self.reject()

    def salary_file(self) -> Path | None:
        """源泉徴収票の読み取りに引き継ぐファイル（この画面で新しく選んだもの）。"""
        return self._evidence_change if isinstance(self._evidence_change, Path) else None

    # -------------------------------------------------------------- evidence
    def _update_evidence(self) -> None:
        change = self._evidence_change
        if isinstance(change, Path):
            self.drop_zone.set_file(change.name, "保存すると取り込まれます")
        elif change == REMOVE:
            self.drop_zone.set_file(None, "保存すると証憑が外れます（ファイルは退避されます）")
        elif self.tx is not None and self.tx.evidence is not None:
            self.drop_zone.set_file(self.tx.evidence.original_name)
        else:
            self.drop_zone.set_file(None)
        has = isinstance(change, Path) or (
            change is None and self.tx is not None and self.tx.evidence is not None
        )
        self.remove_evidence_btn.setVisible(has)
        self.read_button.setVisible(has)
        self.read_button.setEnabled(has and not self.reading)

    def evidence_file(self) -> Path | None:
        """いま付いている証憑ファイル（新しく選んだもの、なければ保存済みのもの）。"""
        change = self._evidence_change
        if isinstance(change, Path):
            return change
        if change is None and self.tx is not None and self.tx.evidence is not None:
            try:
                return self.ledger.evidence_path(self.tx.evidence)
            except LedgerError:
                return None
        return None

    # ------------------------------------------------------------ 読み取り
    def _show_read_status(self, text: str, tone: str | None) -> None:
        show_status(self.read_status, text, tone)

    def read_evidence(self, quiet_if_unset: bool = False) -> None:
        """証憑を別スレッドで読み取り、終わったら下書きとして入力欄に入れる。

        quiet_if_unset: 自動読み取りのとき、AI が未設定なら何も言わずにやめる。
        """
        path = self.evidence_file()
        if path is None or self.reading:
            return
        reader = prepare_reader(
            self.reader_factory, self._show_read_status, quiet_if_unset=quiet_if_unset,
            unset_message="読み取りには AI の API キーが必要です。左下の「設定」で使う AI とキーを登録してください。")
        if reader is None:
            return
        accounts = self.ledger.accounts(include_auto=False)
        self.reading = True
        self.read_button.setEnabled(False)
        self.read_button.setText(READING_LABEL)
        self._show_read_status("証憑を読み取っています（数秒〜数十秒かかります）", None)
        self._read_job.start(lambda: reader.read(path, accounts))

    def _finish_reading(self) -> None:
        self.reading = False
        self.read_button.setText(READ_LABEL)
        self._update_evidence()

    def _on_read_failed(self, message: str) -> None:
        self._finish_reading()
        self._show_read_status(message, "warn")

    def _on_read_done(self, draft: receipt_reader.ReceiptDraft) -> None:
        self._finish_reading()
        self.apply_draft(draft)
        notes = "・".join(draft.notes)
        text = "読み取った内容を入れました。保存する前に確認してください。"
        if draft.salary:
            notes = "給与の源泉徴収票・明細のようです。給与は「源泉徴収票の入力へ」から入れてください" + (
                f"・{notes}" if notes else "")
        self._show_read_status(text + (f"　⚠️ {notes}" if notes else ""), "warn" if notes else "ok")
        self._on_kind_changed(salary=draft.salary)

    def apply_draft(self, draft: receipt_reader.ReceiptDraft) -> None:
        """読み取り結果を入力欄に入れる（保存はしない）。"""
        if draft.tx_date is not None:
            self.date_edit.setDate(qdate(draft.tx_date))
        self.kind_segment.set_value(draft.kind)
        if draft.counterparty:
            self.counterparty_edit.setText(draft.counterparty)
        rows = self.lines.rows
        while len(rows) > 1:
            self.lines.remove_line(rows[-1])
        self.total_spin.setValue(draft.total)
        items = draft.items or [receipt_reader.ItemDraft(rows[0].account_combo.currentData(), "", draft.total)]
        for i, item in enumerate(items):
            row = rows[0] if i == 0 else self.lines.add_line()
            row.select_account(item.account_id)
            row.description_edit.setText(item.description)
            row.amount_spin.setValue(item.amount)
        if len(rows) == 1:
            self.lines.sync_single_amount()
        self.lines.refresh_status()

    def _pick_evidence(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "証憑ファイルを選択", "", EVIDENCE_FILTER)
        if path:
            self.set_evidence_file(Path(path))

    def set_evidence_file(self, path: Path) -> None:
        problem = unsupported_file_message(path, "証憑にできません")
        if problem:
            self._show_read_status(problem, "warn")
            return
        self._evidence_change = path
        self._update_evidence()
        if self.auto_read:
            self.read_evidence(quiet_if_unset=True)

    def _remove_evidence(self) -> None:
        if isinstance(self._evidence_change, Path):
            self._evidence_change = None
        else:
            self._evidence_change = REMOVE
        self._update_evidence()

    def dragEnterEvent(self, event):  # noqa: N802 (Qt の命名)
        if accepts_single_file(event):
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        self.set_evidence_file(dropped_file(event))
        event.acceptProposedAction()

    # ------------------------------------------------------------------ save
    def draft(self) -> TransactionDraft:
        return TransactionDraft(
            tx_date=self.date_edit.date().toPython(),
            kind=self.kind(),
            lines=self.lines.drafts(),
            counterparty=self.counterparty_edit.text(),
            memo=self.memo_edit.text(),
            total=self.total_spin.value(),
        )

    def _save(self) -> None:
        change = self._evidence_change
        if self.total_spin.value() <= 0:
            QMessageBox.warning(self, "保存できません", "証憑の合計金額を入力してください。")
            self.total_spin.setFocus()
            return
        if self.kind() is Kind.INCOME:
            word = salary_word(self.counterparty_edit.text(), self.memo_edit.text(),
                               *self.lines.line_texts())
            # 編集で、以前に「このまま保存」を選んだ取引の言葉が変わっていなければ、もう聞かない
            asked = self.tx is not None and self.tx.kind is Kind.INCOME and word == salary_word(
                self.tx.counterparty, self.tx.memo, *(ln.description for ln in self.tx.lines))
            if word and not asked:
                answer = ask_salary(self, word)
                if answer == "slip":
                    self.switch_to_salary()
                    return
                if answer != "save":
                    return
        try:
            if self.tx is None:
                evidence = change if isinstance(change, Path) else None
                self.saved_id = self.ledger.add_transaction(self.draft(), evidence_file=evidence)
            else:
                self.ledger.update_transaction(self.tx.id, self.draft())
                self.saved_id = self.tx.id
                if isinstance(change, Path):
                    self.ledger.attach_evidence(self.tx.id, change, replace=True)
                elif change == REMOVE:
                    self.ledger.detach_evidence(self.tx.id)
        except LedgerError as e:
            QMessageBox.warning(self, "保存できません", str(e))
            if self.saved_id is not None:
                # 取引の更新は済んでいるので、最新の状態で編集を続けられるようにする
                self.tx = self.ledger.transaction(self.saved_id)
                self._evidence_change = None
                self._update_evidence()
            return
        self.accept()

    def keyPressEvent(self, event):  # noqa: N802
        # 入力欄で Enter を押しても誤って保存しないようにする（Ctrl+Enter で保存）
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ControlModifier:
                self._save()
                return
            if not isinstance(self.focusWidget(), QPushButton):
                self.focusNextChild()
                return
        super().keyPressEvent(event)
