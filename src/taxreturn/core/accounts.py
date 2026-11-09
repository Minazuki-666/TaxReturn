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

# 研究奨励費（JST SPRING・大学のフェローシップなど）を受ける人向けの科目。v5 で追加した。
# 並び順は既存の科目のあいだに入るよう明示する（売上=10、福利厚生費=210、雑費=220）。
RESEARCH_ACCOUNTS: tuple[tuple[AccountSeed, float], ...] = (
    (AccountSeed("stipend", "研究奨励費", Category.INCOME), 5),
    (AccountSeed("tuition", "授業料", Category.EXPENSE), 211),
    (AccountSeed("books", "新聞図書費", Category.EXPENSE), 212),
    (AccountSeed("conference", "学会・研修費", Category.EXPENSE), 213),
)
RESEARCH_CODES = frozenset(a.code for a, _ in RESEARCH_ACCOUNTS)

# 事業所得でしか使わない科目。雑所得の年分では入力の候補から外す
BUSINESS_ONLY = frozenset({"household", "purchases", "wages", "outsourcing", "bad_debts"})


class IncomeType(str, Enum):
    """その年分の帳簿の所得区分。計算（収入 − 必要経費）は同じで、記入先だけが変わる。"""

    BUSINESS = "business"  # 事業所得（収支内訳書）
    MISC_BUSINESS = "misc_business"  # 雑所得（業務）：確定申告書 キ欄・⑧
    MISC_OTHER = "misc_other"  # 雑所得（その他）：確定申告書 ク欄・⑨

    @property
    def label(self) -> str:
        return {"business": "事業所得", "misc_business": "雑所得（業務）",
                "misc_other": "雑所得（その他）"}[self.value]

    @property
    def is_misc(self) -> bool:
        return self is not IncomeType.BUSINESS
