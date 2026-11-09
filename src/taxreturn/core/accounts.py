"""勘定科目の初期マスタ。

収支内訳書（一般用）1ページ目の欄に対応させている。
欄番号は様式の改訂で変わることがあるため保持せず、並び順（sort_order）だけを持つ。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Category(str, Enum):
    """科目の区分。"""

    INCOME = "income"  # 収入金額
    COST = "cost"  # 売上原価（仕入）
    EXPENSE = "expense"  # 経費
    ASSET = "asset"  # 固定資産の購入（経費にせず、減価償却で毎年経費にする）

    @property
    def label(self) -> str:
        return {"income": "収入", "cost": "売上原価", "expense": "経費", "asset": "資産"}[self.value]


class Kind(str, Enum):
    """取引分類。入力画面で最初に選ぶ大分類。"""

    INCOME = "income"  # 収入
    EXPENSE = "expense"  # 支出（売上原価・経費）

    @property
    def label(self) -> str:
        return {"income": "収入", "expense": "支出"}[self.value]

    def allows(self, category: Category) -> bool:
        if self is Kind.INCOME:
            return category is Category.INCOME
        return category in (Category.COST, Category.EXPENSE, Category.ASSET)


@dataclass(frozen=True)
class AccountSeed:
    code: str
    name: str
    category: Category
    # 減価償却費のように、固定資産台帳から自動計算する科目は手入力を想定しない
    auto_only: bool = False


# 収支内訳書（一般用）の並び順
DEFAULT_ACCOUNTS: tuple[AccountSeed, ...] = (
    AccountSeed("sales", "売上（収入）金額", Category.INCOME),
    AccountSeed("household", "家事消費", Category.INCOME),
    AccountSeed("other_income", "その他の収入", Category.INCOME),
    AccountSeed("purchases", "仕入金額", Category.COST),
    AccountSeed("wages", "給料賃金", Category.EXPENSE),
    AccountSeed("outsourcing", "外注工賃", Category.EXPENSE),
    AccountSeed("depreciation", "減価償却費", Category.EXPENSE, auto_only=True),
    AccountSeed("bad_debts", "貸倒金", Category.EXPENSE),
    AccountSeed("rent", "地代家賃", Category.EXPENSE),
    AccountSeed("interest", "利子割引料", Category.EXPENSE),
    AccountSeed("taxes", "租税公課", Category.EXPENSE),
    AccountSeed("shipping", "荷造運賃", Category.EXPENSE),
    AccountSeed("utilities", "水道光熱費", Category.EXPENSE),
    AccountSeed("travel", "旅費交通費", Category.EXPENSE),
    AccountSeed("communication", "通信費", Category.EXPENSE),
    AccountSeed("advertising", "広告宣伝費", Category.EXPENSE),
    AccountSeed("entertainment", "接待交際費", Category.EXPENSE),
    AccountSeed("insurance", "損害保険料", Category.EXPENSE),
    AccountSeed("repairs", "修繕費", Category.EXPENSE),
    AccountSeed("supplies", "消耗品費", Category.EXPENSE),
    AccountSeed("welfare", "福利厚生費", Category.EXPENSE),
    AccountSeed("misc", "雑費", Category.EXPENSE),
    # 10万円以上の備品など。取引としては記録するが経費には入れず、固定資産台帳で償却する
    AccountSeed("fixed_asset", "固定資産の購入", Category.ASSET),
)
