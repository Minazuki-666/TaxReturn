"""帳簿で扱うデータの型（取引・明細・証憑・科目・固定資産・源泉徴収票など）。"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from datetime import date

from taxreturn.core import depreciation as dep
from taxreturn.core.accounts import Category, IncomeType, Kind

DEFAULT_INCOME_TYPE = IncomeType.MISC_OTHER


@dataclass
class YearSettings:
    """年ごとに手で入れる値。"""

    year: int
    opening_inventory: int = 0
    closing_inventory: int = 0
    family_deduction: int = 0
    income_type: IncomeType = DEFAULT_INCOME_TYPE


@dataclass(frozen=True)
class SalarySlip:
    """給与所得の源泉徴収票1枚（TA・RA・アルバイトなど、勤務先ごと）。"""

    id: int | None
    year: int
    payer: str
    payment: int  # 支払金額
    withholding: int = 0  # 源泉徴収税額
    social_insurance: int = 0  # 社会保険料等の金額
    memo: str = ""
    payer_ref: str = ""  # 支払者の法人番号（13桁）又は所在地。第二表の「所得の内訳」に書く


def normalize_payer_ref(text: str) -> str:
    """法人番号又は所在地を整える。数字だけ（全角・ハイフン・空白まじりも可）なら半角の数字にする。"""
    t = (text or "").strip()
    digits = unicodedata.normalize("NFKC", t).replace("-", "").replace(" ", "")
    return digits if digits.isdigit() else t


class LedgerError(Exception):
    """利用者に見せてよい入力エラー。"""


@dataclass(frozen=True)
class Account:
    id: int
    code: str
    name: str
    category: Category
    auto_only: bool
    is_system: bool


@dataclass(frozen=True)
class Evidence:
    id: int
    transaction_id: int
    sha256: str
    stored_path: str
    original_name: str
    size: int
    added_at: str


@dataclass
class LineDraft:
    """保存前の明細1行。"""

    account_id: int
    amount: int
    description: str = ""
    business_ratio: int = 100


@dataclass
class TransactionDraft:
    """入力画面から渡される、保存前の取引。

    total を省略すると明細の合計を証憑の合計とみなす。
    """

    tx_date: date
    kind: Kind
    lines: list[LineDraft]
    counterparty: str = ""
    memo: str = ""
    total: int | None = None

    @classmethod
    def single(cls, tx_date: date, kind: Kind, account_id: int, amount: int, *,
               description: str = "", counterparty: str = "", business_ratio: int = 100,
               memo: str = "") -> "TransactionDraft":
        """明細が1行だけの取引（レシート1枚に1品目）を作る。"""
        return cls(tx_date, kind, [LineDraft(account_id, amount, description, business_ratio)],
                   counterparty=counterparty, memo=memo)

    def resolved_total(self) -> int:
        return self.total if self.total is not None else sum(ln.amount for ln in self.lines)


@dataclass(frozen=True)
class Line:
    id: int
    line_no: int
    account: Account
    description: str
    amount: int
    business_ratio: int

    @property
    def booked_amount(self) -> int:
        """収支内訳書に計上する金額（金額 × 事業割合、1円未満切り捨て）。"""
        return booked_amount(self.amount, self.business_ratio)


@dataclass(frozen=True)
class Transaction:
    id: int
    tx_date: date
    kind: Kind
    counterparty: str
    total: int
    memo: str
    lines: tuple[Line, ...]
    evidence: Evidence | None = field(default=None)

    @property
    def booked_amount(self) -> int:
        """収支に計上する額。固定資産の購入は減価償却で経費にするので含めない。"""
        return sum(ln.booked_amount for ln in self.lines if ln.account.category is not Category.ASSET)

    @property
    def asset_amount(self) -> int:
        """固定資産の購入額（固定資産台帳で償却する分）。"""
        return sum(ln.amount for ln in self.lines if ln.account.category is Category.ASSET)

    @property
    def description(self) -> str:
        """一覧表示用：明細の摘要をつないだもの。"""
        return " ／ ".join(ln.description for ln in self.lines if ln.description)

    @property
    def account_label(self) -> str:
        """一覧表示用：科目が1つならその名前、複数なら「〇〇 ほか」。"""
        names = list(dict.fromkeys(ln.account.name for ln in self.lines))
        return names[0] if len(names) == 1 else f"{names[0]} ほか{len(names) - 1}科目"


@dataclass
class AssetDraft:
    """保存前の固定資産。"""

    name: str
    acquired_date: date
    cost: int
    method: dep.Method
    useful_life: int | None = None
    start_date: date | None = None  # 省略時は取得日
    business_ratio: int = 100
    quantity: str = ""
    disposed_date: date | None = None
    transaction_id: int | None = None
    memo: str = ""

    def spec(self) -> dep.AssetSpec:
        return dep.AssetSpec(
            cost=self.cost,
            start_date=self.start_date or self.acquired_date,
            method=self.method,
            useful_life=self.useful_life if self.method is dep.Method.STRAIGHT else None,
            business_ratio=self.business_ratio,
            disposed_date=self.disposed_date,
        )


@dataclass(frozen=True)
class FixedAsset:
    id: int
    name: str
    quantity: str
    acquired_date: date
    start_date: date
    cost: int
    method: dep.Method
    useful_life: int | None
    business_ratio: int
    disposed_date: date | None
    transaction_id: int | None
    memo: str

    def spec(self) -> dep.AssetSpec:
        return dep.AssetSpec(self.cost, self.start_date, self.method, self.useful_life,
                             self.business_ratio, self.disposed_date)

    def schedule(self, until_year: int | None = None) -> list[dep.YearRow]:
        return dep.schedule(self.spec(), until_year)

    def for_year(self, year: int) -> dep.YearRow | None:
        return dep.for_year(self.spec(), year)


@dataclass(frozen=True)
class BreakdownRow:
    """科目ごとの集計1行。"""

    account: Account
    amount: int  # 計上額（事業割合を反映）
    count: int  # 明細の件数（減価償却費は資産の数）
    share: float  # 経費合計に占める割合（0〜1）


def booked_amount(amount: int, business_ratio: int) -> int:
    return amount * business_ratio // 100
