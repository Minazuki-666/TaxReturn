"""取引の入力・編集ダイアログ。

1枚の証憑（レシート・領収書）＝1取引。品目ごとに科目や家事按分を分けたいときは明細を追加する。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QDate, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from taxreturn.core.accounts import Category, Kind
from taxreturn.core.depreciation import SMALL_ASSET_LIMIT
from taxreturn.core import receipt_reader
from taxreturn.core.tax_return import salary_word
from taxreturn.core.ledger import (
    EVIDENCE_SUFFIXES,
    Ledger,
    LedgerError,
    LineDraft,
    Transaction,
    TransactionDraft,
    booked_amount,
    is_evidence_suffix,
)
from taxreturn.ui.widgets import DropZone, Segment, button, label, repolish

EVIDENCE_FILTER = "証憑ファイル (" + " ".join(f"*{x}" for x in sorted(EVIDENCE_SUFFIXES)) + ")"
MAX_YEN = 2_000_000_000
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

# 明細行の列幅（見出しと行で揃える）
W_ACCOUNT, W_AMOUNT, W_RATIO, W_BOOKED, W_REMOVE = 170, 130, 84, 96, 32


def _field(title: str, widget: QWidget, hint: str = "") -> QVBoxLayout:
    box = QVBoxLayout()
    box.setSpacing(6)
    box.addWidget(label(title, "fieldLabel"))
    box.addWidget(widget)
    if hint:
        box.addWidget(label(hint, "cardHint"))
    return box


def _yen_spin(minimum: int = 0) -> QSpinBox:
    s = QSpinBox(minimum=minimum, maximum=MAX_YEN, prefix="¥ ", singleStep=100)
    s.setGroupSeparatorShown(True)
    s.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return s


class LineRow(QWidget):
    """明細1行：科目・摘要・金額・事業割合・計上額。"""

    changed = Signal()
    remove_requested = Signal(object)

    def __init__(self, ledger: Ledger, kind: Kind, year: int | None = None):
        super().__init__()
        self.ledger = ledger
        self.year = year
        self.account_combo = QComboBox()
        self.account_combo.setFixedWidth(W_ACCOUNT)
        self.description_edit = QLineEdit(placeholderText="品名・内容（例：コピー用紙 A4 500枚）")
        self.amount_spin = _yen_spin()
        self.amount_spin.setFixedWidth(W_AMOUNT)
        self.ratio_spin = QSpinBox(minimum=0, maximum=100, value=100, suffix=" %")
        self.ratio_spin.setFixedWidth(W_RATIO)
        self.ratio_spin.setToolTip("家事と共用の支出は、事業で使う割合を入れます（家事按分）。")
        self.booked_label = label("")
        self.booked_label.setFixedWidth(W_BOOKED)
        self.booked_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.remove_button = button("✕", "ghost", tooltip="この明細を削除")
        self.remove_button.setFixedWidth(W_REMOVE)
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self))

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(self.account_combo)
        lay.addWidget(self.description_edit, 1)
        lay.addWidget(self.amount_spin)
        lay.addWidget(self.ratio_spin)
        lay.addWidget(self.booked_label)
        lay.addWidget(self.remove_button)

        self.reload_accounts(kind)
        self.amount_spin.valueChanged.connect(self._on_change)
        self.ratio_spin.valueChanged.connect(self._on_change)
        self.account_combo.currentIndexChanged.connect(lambda _: self.changed.emit())
        self._on_change()

    def reload_accounts(self, kind: Kind, year: int | None = None) -> None:
        """科目の候補を入れ直す。雑所得の年分では、事業でしか使わない科目を候補から外す。"""
        if year is not None:
            self.year = year
        income_type = self.ledger.year_settings(self.year).income_type if self.year else None
        current = self.account_combo.currentData()
        self.account_combo.blockSignals(True)
        self.account_combo.clear()
        for a in self.ledger.accounts(kind, include_auto=False, income_type=income_type):
            self.account_combo.addItem(a.name, a.id)
        self.account_combo.blockSignals(False)
        if current is not None and kind.allows(self.ledger.account(current).category):
            self.select_account(current)
        self.changed.emit()

    def select_account(self, account_id: int) -> None:
        """科目を選ぶ。候補から外した科目（以前に入力したもの）なら候補に足して選ぶ。"""
        idx = self.account_combo.findData(account_id)
        if idx < 0:
            self.account_combo.addItem(self.ledger.account(account_id).name, account_id)
            idx = self.account_combo.count() - 1
        self.account_combo.setCurrentIndex(idx)

    def set_single(self, single: bool) -> None:
        """明細が1行だけのときは、金額欄と削除ボタンを隠す（金額＝証憑の合計）。"""
        self.amount_spin.setVisible(not single)
        self.remove_button.setVisible(not single)

    def booked(self) -> int:
        return booked_amount(self.amount_spin.value(), self.ratio_spin.value())

    def is_asset(self) -> bool:
        a = self.account_combo.currentData()
        return a is not None and self.ledger.account(a).category is Category.ASSET

    def _on_change(self) -> None:
        self.booked_label.setText(f"¥{self.booked():,}")
        self.changed.emit()

    def draft(self) -> LineDraft:
        return LineDraft(
            account_id=self.account_combo.currentData(),
            amount=self.amount_spin.value(),
            description=self.description_edit.text(),
            business_ratio=self.ratio_spin.value(),
        )


class _ReadSignals(QObject):
    """別スレッドの読み取り結果を画面のスレッドに届ける。"""

    done = Signal(object)
    failed = Signal(str)


ReaderFactory = Callable[[], "receipt_reader.ReceiptReader | None"]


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
        # 親を持たせない：読み取り中にダイアログを閉じても、別スレッドからの通知先が消えないように
        self._read_signals = _ReadSignals()
        self._read_signals.done.connect(self._on_read_done)
        self._read_signals.failed.connect(self._on_read_failed)
        self.reading = False
        self.saved_id: int | None = None
        # 「源泉徴収票として入力」を選んで閉じたとき True。呼び出し元が源泉徴収票の入力を開く
        self.salary_requested = False
        self.rows: list[LineRow] = []
        # 証憑の変更内容: None=変更なし / Path=新しいファイル / "remove"=外す
        self._evidence_change: Path | str | None = None

        self.setWindowTitle("取引の編集" if tx else "取引の追加")
        self.setAcceptDrops(True)
        self.setMinimumWidth(780)

        # ---- 取引全体（証憑1枚分）
        self.date_edit = QDateEdit(calendarPopup=True)
        self.date_edit.setDisplayFormat("yyyy/MM/dd")
        self.kind_segment = Segment([(k.label, k) for k in (Kind.EXPENSE, Kind.INCOME)])
        self.counterparty_edit = QLineEdit(placeholderText="例：Amazon、〇〇文具店")
        self.total_spin = _yen_spin(minimum=0)
        self.total_spin.setObjectName("amount")
        self.memo_edit = QLineEdit(placeholderText="任意（例：注文番号）")

        top = QGridLayout()
        top.setHorizontalSpacing(16)
        top.setVerticalSpacing(14)
        top.addLayout(_field("取引日", self.date_edit), 0, 0)
        top.addLayout(_field("取引分類", self.kind_segment), 0, 1)
        top.addLayout(_field("取引先", self.counterparty_edit), 1, 0)
        top.addLayout(_field("証憑の合計（税込）", self.total_spin), 1, 1)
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
        self.add_line_button = button("＋ 明細を追加", "ghost",
                                      tooltip="1枚の領収書に複数の品目があるときに分けて記録します")
        self.add_line_button.clicked.connect(lambda: self.add_line())
        self.status_label = label("", "statusChip")
        lines_head = QHBoxLayout()
        lines_head.addWidget(label("明細", "sectionTitle"))
        lines_head.addSpacing(8)
        lines_head.addWidget(self.status_label)
        lines_head.addStretch(1)
        lines_head.addWidget(self.add_line_button)

        self.column_head = QWidget()
        ch = QHBoxLayout(self.column_head)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(8)
        heads = {}
        for text, width in (("科目", W_ACCOUNT), ("摘要", 0), ("金額", W_AMOUNT),
                            ("事業割合", W_RATIO), ("計上額", W_BOOKED), ("", W_REMOVE)):
            lb = label(text, "fieldLabel")
            heads[text] = lb
            if width:
                lb.setFixedWidth(width)
                if text == "計上額":
                    lb.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                ch.addWidget(lb)
            else:
                ch.addWidget(lb, 1)
        self.amount_head = heads["金額"]
        self.remove_head = heads[""]

        self.lines_box = QVBoxLayout()
        self.lines_box.setSpacing(8)
        self.single_hint = label(
            "品目ごとに科目や事業割合を分けたいときは「＋ 明細を追加」で分けます。", "cardHint"
        )
        self.asset_hint = label("", "statusChip")
        self.asset_hint.setProperty("tone", "warn")
        self.asset_hint.setWordWrap(True)
        self.asset_hint.setVisible(False)
        self.booked_total_label = label("", "sectionTitle")
        booked_row = QHBoxLayout()
        booked_row.setContentsMargins(0, 4, W_REMOVE + 8, 0)
        booked_row.addWidget(self.single_hint)
        booked_row.addStretch(1)
        booked_row.addWidget(label("計上額の合計", "cardHint"))
        booked_row.addSpacing(8)
        booked_row.addWidget(self.booked_total_label)

        # ---- 証憑
        self.drop_zone = DropZone()
        self.drop_zone.clicked.connect(self._pick_evidence)
        self.drop_zone.file_dropped.connect(self.set_evidence_file)
        self.remove_evidence_btn = button("外す", "ghost")
        self.remove_evidence_btn.clicked.connect(self._remove_evidence)
        self.read_button = button("✨ 読み取って入力", "primary",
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
        layout.addLayout(_field("証憑（レシート・領収書）", self.drop_zone))
        layout.addWidget(self.read_status)
        layout.addSpacing(12)
        layout.addLayout(top)
        layout.addWidget(self.salary_hint)
        layout.addSpacing(18)
        layout.addLayout(lines_head)
        layout.addSpacing(4)
        layout.addWidget(self.column_head)
        layout.addLayout(self.lines_box)
        layout.addLayout(booked_row)
        layout.addWidget(self.asset_hint)
        layout.addSpacing(10)
        layout.addLayout(_field("メモ", self.memo_edit))
        layout.addSpacing(18)
        layout.addLayout(footer)

        self.kind_segment.changed.connect(lambda _: self._on_kind_changed())
        self.date_edit.dateChanged.connect(self._on_date_changed)
        self.total_spin.valueChanged.connect(self._on_total_changed)

        self._load(tx, default_year)

    # ------------------------------------------------------------------ load
    def _load(self, tx: Transaction | None, default_year: int | None) -> None:
        if tx is None:
            today = QDate.currentDate()
            if default_year and default_year != today.year():
                today = QDate(default_year, 12, 31)
            self.date_edit.setDate(today)
            self.kind_segment.set_value(Kind.EXPENSE)
            self.add_line()
        else:
            d = tx.tx_date
            self.date_edit.setDate(QDate(d.year, d.month, d.day))
            self.kind_segment.set_value(tx.kind)
            self.counterparty_edit.setText(tx.counterparty)
            self.memo_edit.setText(tx.memo)
            self.total_spin.blockSignals(True)
            self.total_spin.setValue(tx.total)
            self.total_spin.blockSignals(False)
            for ln in tx.lines:
                row = self.add_line()
                row.select_account(ln.account.id)
                row.description_edit.setText(ln.description)
                row.amount_spin.setValue(ln.amount)
                row.ratio_spin.setValue(ln.business_ratio)
        self._refresh_lines()
        self._update_evidence()

    def kind(self) -> Kind:
        return self.kind_segment.value()

    def _on_date_changed(self, d) -> None:
        if self.rows and d.year() != self.rows[0].year:
            self._reload_accounts()

    def _on_kind_changed(self, salary: bool = False) -> None:
        self._reload_accounts()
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

    def _reload_accounts(self) -> None:
        for row in self.rows:
            row.reload_accounts(self.kind(), self.date_edit.date().year())

    # ----------------------------------------------------------------- lines
    def add_line(self) -> LineRow:
        row = LineRow(self.ledger, self.kind(), self.date_edit.date().year())
        if self.rows:
            # 残りの金額を新しい行に入れておく
            row.amount_spin.setValue(max(self.total_spin.value() - self._line_sum(), 0))
            row.account_combo.setCurrentIndex(self.rows[-1].account_combo.currentIndex())
        row.changed.connect(self._refresh_status)
        row.remove_requested.connect(self.remove_line)
        self.rows.append(row)
        self.lines_box.addWidget(row)
        self._refresh_lines()
        if len(self.rows) > 1:
            row.description_edit.setFocus()
        return row

    def remove_line(self, row: LineRow) -> None:
        if len(self.rows) <= 1:
            return
        self.rows.remove(row)
        self.lines_box.removeWidget(row)
        row.deleteLater()
        self._refresh_lines()

    def _line_sum(self) -> int:
        return sum(r.amount_spin.value() for r in self.rows)

    def _single(self) -> bool:
        return len(self.rows) == 1

    def _refresh_lines(self) -> None:
        single = self._single()
        for r in self.rows:
            r.set_single(single)
        self.amount_head.setVisible(not single)
        self.remove_head.setVisible(not single)
        self.single_hint.setVisible(single)
        if single:
            self._sync_single_amount()
        self._refresh_status()

    def _on_total_changed(self) -> None:
        if self._single():
            self._sync_single_amount()
        self._refresh_status()

    def _sync_single_amount(self) -> None:
        if self.rows:
            self.rows[0].amount_spin.setValue(self.total_spin.value())

    def _refresh_asset_hint(self) -> None:
        """「固定資産の購入」の使い方を案内する。"""
        asset_rows = [r for r in self.rows if r.is_asset()]
        if not asset_rows:
            self.asset_hint.setVisible(False)
            return
        small = [r for r in asset_rows if 0 < r.amount_spin.value() < SMALL_ASSET_LIMIT]
        if small:
            text = ("10万円未満の品物は少額減価償却資産として、買った年に全額を経費にできます。"
                    "科目は「消耗品費」などを選ぶのが一般的です。")
        else:
            text = ("「固定資産の購入」は経費に入りません。保存後に固定資産台帳へ登録すると、"
                    "耐用年数に分けて減価償却費として経費になります。")
        self.asset_hint.setText(text)
        self.asset_hint.setVisible(True)

    def _refresh_status(self) -> None:
        self._refresh_asset_hint()
        booked = sum(r.booked() for r in self.rows)
        self.booked_total_label.setText(f"¥{booked:,}")
        if self._single():
            self.status_label.setVisible(False)
            return
        diff = self.total_spin.value() - self._line_sum()
        self.status_label.setVisible(True)
        if diff == 0:
            self.status_label.setText(f"✓ 合計と一致（¥{self._line_sum():,}）")
            self.status_label.setProperty("tone", "ok")
        else:
            word = "不足" if diff > 0 else "超過"
            self.status_label.setText(f"明細の合計 ¥{self._line_sum():,}・{word} ¥{abs(diff):,}")
            self.status_label.setProperty("tone", "warn")
        repolish(self.status_label)

    # -------------------------------------------------------------- evidence
    def _update_evidence(self) -> None:
        change = self._evidence_change
        if isinstance(change, Path):
            self.drop_zone.set_file(change.name, "保存すると取り込まれます")
        elif change == "remove":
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
        self.read_status.setText(text)
        self.read_status.setProperty("tone", tone or "")
        repolish(self.read_status)
        self.read_status.setVisible(bool(text))

    def read_evidence(self, quiet_if_unset: bool = False) -> None:
        """証憑を別スレッドで読み取り、終わったら下書きとして入力欄に入れる。

        quiet_if_unset: 自動読み取りのとき、AI が未設定なら何も言わずにやめる。
        """
        path = self.evidence_file()
        if path is None or self.reading:
            return
        try:
            reader = self.reader_factory()
        except Exception as e:  # noqa: BLE001  設定の読み込み失敗なども画面に出す
            self._show_read_status(f"読み取りの準備に失敗しました：{e}", "warn")
            return
        if reader is None:
            if quiet_if_unset:
                return
            self._show_read_status(
                "読み取りには AI の API キーが必要です。左下の「設定」で使う AI とキーを登録してください。", "warn")
            return
        accounts = self.ledger.accounts(include_auto=False)
        self.reading = True
        self.read_button.setEnabled(False)
        self.read_button.setText("読み取り中…")
        self._show_read_status("証憑を読み取っています（数秒〜数十秒かかります）", None)
        signals = self._read_signals

        def work() -> None:
            try:
                signals.done.emit(reader.read(path, accounts))
            except receipt_reader.ReadError as e:
                signals.failed.emit(str(e))
            except Exception as e:  # noqa: BLE001  想定外の失敗も画面に出して入力を続けられるようにする
                signals.failed.emit(f"読み取りに失敗しました（{type(e).__name__}: {e}）")

        threading.Thread(target=work, daemon=True).start()

    def _finish_reading(self) -> None:
        self.reading = False
        self.read_button.setText("✨ 読み取って入力")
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
            d = draft.tx_date
            self.date_edit.setDate(QDate(d.year, d.month, d.day))
        self.kind_segment.set_value(draft.kind)
        if draft.counterparty:
            self.counterparty_edit.setText(draft.counterparty)
        while len(self.rows) > 1:
            self.remove_line(self.rows[-1])
        self.total_spin.setValue(draft.total)
        items = draft.items or [receipt_reader.ItemDraft(self.rows[0].account_combo.currentData(), "", draft.total)]
        for i, item in enumerate(items):
            row = self.rows[0] if i == 0 else self.add_line()
            row.select_account(item.account_id)
            row.description_edit.setText(item.description)
            row.amount_spin.setValue(item.amount)
        if len(self.rows) == 1:
            self._sync_single_amount()
        self._refresh_status()

    def _pick_evidence(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "証憑ファイルを選択", "", EVIDENCE_FILTER)
        if path:
            self.set_evidence_file(Path(path))

    def set_evidence_file(self, path: Path) -> None:
        if not is_evidence_suffix(path):
            self._show_read_status(
                f"この種類のファイル（{path.suffix or '拡張子なし'}）は証憑にできません。"
                "写真（JPEG・PNG・HEIC など）か PDF にしてください。", "warn")
            return
        self._evidence_change = path
        self._update_evidence()
        if self.auto_read:
            self.read_evidence(quiet_if_unset=True)

    def _remove_evidence(self) -> None:
        if isinstance(self._evidence_change, Path):
            self._evidence_change = None
        else:
            self._evidence_change = "remove"
        self._update_evidence()

    def dragEnterEvent(self, event):  # noqa: N802 (Qt の命名)
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):  # noqa: N802
        self.set_evidence_file(Path(event.mimeData().urls()[0].toLocalFile()))
        event.acceptProposedAction()

    # ------------------------------------------------------------------ save
    def draft(self) -> TransactionDraft:
        return TransactionDraft(
            tx_date=self.date_edit.date().toPython(),
            kind=self.kind(),
            lines=[r.draft() for r in self.rows],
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
                               *(r.description_edit.text() for r in self.rows))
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
                elif change == "remove":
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
