"""取引の明細（科目・摘要・金額・事業割合）を入力する欄。

明細が1行だけのときは、金額欄を隠して証憑の合計をそのまま入れる。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QSpinBox, QVBoxLayout, QWidget

from taxreturn.core.accounts import Category, Kind
from taxreturn.core.depreciation import SMALL_ASSET_LIMIT
from taxreturn.core.ledger import Ledger, LineDraft, booked_amount
from taxreturn.ui.forms import yen_spin
from taxreturn.ui.widgets import button, label, repolish

# 明細行の列幅（見出しと行で揃える）
W_ACCOUNT, W_AMOUNT, W_RATIO, W_BOOKED, W_REMOVE = 170, 130, 84, 96, 32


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
        self.amount_spin = yen_spin()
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


class LinesEditor:
    """明細の見出し・行・計上額の合計・合計との差・固定資産の案内。

    部品は add_to() で入力画面のレイアウトに直接並べる（入力画面の余白の配分を変えないため）。
    kind・year・total は取引全体の入力欄から読む（取引分類・年分・証憑の合計）。
    """

    def __init__(self, ledger: Ledger, kind: Callable[[], Kind], year: Callable[[], int],
                 total: Callable[[], int]):
        self.ledger = ledger
        self._kind = kind
        self._year = year
        self._total = total
        self.rows: list[LineRow] = []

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

        self._lines_head, self._booked_row = lines_head, booked_row

    def add_to(self, layout: QVBoxLayout) -> None:
        """入力画面のレイアウトに、見出し・列見出し・行・合計・案内の順で並べる。"""
        layout.addLayout(self._lines_head)
        layout.addSpacing(4)
        layout.addWidget(self.column_head)
        layout.addLayout(self.lines_box)
        layout.addLayout(self._booked_row)
        layout.addWidget(self.asset_hint)

    def reload_accounts(self) -> None:
        """取引分類・年分が変わったら科目の候補を入れ直す。"""
        for row in self.rows:
            row.reload_accounts(self._kind(), self._year())

    def year_changed(self, year: int) -> None:
        if self.rows and year != self.rows[0].year:
            self.reload_accounts()

    def line_texts(self) -> list[str]:
        return [r.description_edit.text() for r in self.rows]

    def drafts(self) -> list[LineDraft]:
        return [r.draft() for r in self.rows]

    def add_line(self) -> LineRow:
        row = LineRow(self.ledger, self._kind(), self._year())
        if self.rows:
            # 残りの金額を新しい行に入れておく
            row.amount_spin.setValue(max(self._total() - self._line_sum(), 0))
            row.account_combo.setCurrentIndex(self.rows[-1].account_combo.currentIndex())
        row.changed.connect(self.refresh_status)
        row.remove_requested.connect(self.remove_line)
        self.rows.append(row)
        self.lines_box.addWidget(row)
        self.refresh()
        if len(self.rows) > 1:
            row.description_edit.setFocus()
        return row

    def remove_line(self, row: LineRow) -> None:
        if len(self.rows) <= 1:
            return
        self.rows.remove(row)
        self.lines_box.removeWidget(row)
        row.deleteLater()
        self.refresh()

    def _line_sum(self) -> int:
        return sum(r.amount_spin.value() for r in self.rows)

    def single(self) -> bool:
        return len(self.rows) == 1

    def refresh(self) -> None:
        single = self.single()
        for r in self.rows:
            r.set_single(single)
        self.amount_head.setVisible(not single)
        self.remove_head.setVisible(not single)
        self.single_hint.setVisible(single)
        if single:
            self.sync_single_amount()
        self.refresh_status()

    def total_changed(self) -> None:
        if self.single():
            self.sync_single_amount()
        self.refresh_status()

    def sync_single_amount(self) -> None:
        if self.rows:
            self.rows[0].amount_spin.setValue(self._total())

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

    def refresh_status(self) -> None:
        self._refresh_asset_hint()
        booked = sum(r.booked() for r in self.rows)
        self.booked_total_label.setText(f"¥{booked:,}")
        if self.single():
            self.status_label.setVisible(False)
            return
        diff = self._total() - self._line_sum()
        self.status_label.setVisible(True)
        if diff == 0:
            self.status_label.setText(f"✓ 合計と一致（¥{self._line_sum():,}）")
            self.status_label.setProperty("tone", "ok")
        else:
            word = "不足" if diff > 0 else "超過"
            self.status_label.setText(f"明細の合計 ¥{self._line_sum():,}・{word} ¥{abs(diff):,}")
            self.status_label.setProperty("tone", "warn")
        repolish(self.status_label)
