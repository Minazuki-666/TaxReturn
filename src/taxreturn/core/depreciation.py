"""減価償却の計算（個人・平成19年4月1日以後に取得した資産）。

対応している方法：
- 定額法（個人の法定償却方法）
    各年の償却費 = 取得価額 × 定額法の償却率 × その年に業務に使った月数 / 12
    - 月数は事業に使い始めた月から数え、1月未満の端数は1月とする
    - 未償却残高が1円（備忘価額）になるまで償却する。最終年は「期首の未償却残高 − 1円」
- 一括償却資産（取得価額10万円以上20万円未満）
    使った年から3年間、取得価額の3分の1ずつ。月割りしない。途中で処分しても3年間続ける

必要経費に入れるのは「償却費 × 事業専用割合」。未償却残高は償却費の全額で減らす。

端数の扱い（法令に明文の定めが見当たらないため、市販ソフトで一般的な扱いにしている）：
- 償却費の1円未満は切り上げ
- 必要経費算入額（償却費 × 事業専用割合）の1円未満は切り捨て

参考: 国税庁 No.2106 定額法と定率法による減価償却
      https://www.nta.go.jp/taxes/shiraberu/taxanswer/shotoku/2106.htm
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

# 取得価額の区分（国税庁 No.2100）
SMALL_ASSET_LIMIT = 100_000  # 10万円未満は少額減価償却資産（全額をその年の経費）
LUMP_SUM_LIMIT = 200_000  # 20万円未満は一括償却資産を選べる


class Method(str, Enum):
    STRAIGHT = "straight"  # 定額法
    LUMP3 = "lump3"  # 一括償却資産（3年均等）

    @property
    def label(self) -> str:
        return {"straight": "定額法", "lump3": "一括償却（3年）"}[self.value]


class AssetClass(str, Enum):
    """取得価額による区分。"""

    SMALL = "small"  # 少額減価償却資産：資産にせず消耗品費などで全額経費
    LUMP_OR_STRAIGHT = "lump_or_straight"  # 一括償却か定額法を選べる
    STRAIGHT_ONLY = "straight_only"  # 定額法のみ


def classify(cost: int) -> AssetClass:
    if cost < SMALL_ASSET_LIMIT:
        return AssetClass.SMALL
    if cost < LUMP_SUM_LIMIT:
        return AssetClass.LUMP_OR_STRAIGHT
    return AssetClass.STRAIGHT_ONLY


def straight_rate_milli(useful_life: int) -> int:
    """定額法の償却率を千分率の整数で返す（例：10年 → 100 = 0.100）。

    平成19年4月1日以後取得分の償却率は 1 / 耐用年数 を小数第3位に切り上げた値
    （耐用年数省令 別表第八）。
    """
    if useful_life < 2:
        raise ValueError("耐用年数は2年以上で指定してください。")
    return -(-1000 // useful_life)


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


@dataclass(frozen=True)
class AssetSpec:
    cost: int  # 取得価額
    start_date: date  # 事業に使い始めた日
    method: Method
    useful_life: int | None = None  # 耐用年数（定額法のとき必須）
    business_ratio: int = 100  # 事業専用割合（%）
    disposed_date: date | None = None  # 売却・除却した日


@dataclass(frozen=True)
class YearRow:
    """1年分の償却。収支内訳書2ページ目「減価償却費の計算」の1行に対応する。"""

    year: int
    months: int  # 本年中の償却期間（月）
    rate_milli: int | None  # 償却率（千分率）。一括償却は None
    opening: int  # 期首の未償却残高
    depreciation: int  # 本年分の償却費
    business_ratio: int  # 事業専用割合
    expensed: int  # 本年分の必要経費算入額
    closing: int  # 期末の未償却残高

    @property
    def rate(self) -> str:
        return f"0.{self.rate_milli:03d}" if self.rate_milli is not None else "1/3"


def validate(spec: AssetSpec) -> None:
    if spec.cost <= 0:
        raise ValueError("取得価額は1円以上で入力してください。")
    if not 0 <= spec.business_ratio <= 100:
        raise ValueError("事業専用割合は0〜100%で入力してください。")
    if spec.method is Method.STRAIGHT:
        if spec.useful_life is None:
            raise ValueError("定額法では耐用年数を入力してください。")
        straight_rate_milli(spec.useful_life)
    if spec.method is Method.LUMP3 and not SMALL_ASSET_LIMIT <= spec.cost < LUMP_SUM_LIMIT:
        raise ValueError("一括償却資産にできるのは取得価額10万円以上20万円未満の資産です。")
    if spec.disposed_date is not None and spec.disposed_date < spec.start_date:
        raise ValueError("処分日は使い始めた日より後にしてください。")


def schedule(spec: AssetSpec, until_year: int | None = None) -> list[YearRow]:
    """使い始めた年から until_year（省略時は償却が終わるまで）の償却表を返す。"""
    validate(spec)
    if spec.method is Method.LUMP3:
        rows = _lump3(spec)
    else:
        rows = _straight(spec)
    if until_year is not None:
        rows = [r for r in rows if r.year <= until_year]
    return rows


def for_year(spec: AssetSpec, year: int) -> YearRow | None:
    """指定した年の償却。その年に償却がなければ None。"""
    for r in schedule(spec, until_year=year):
        if r.year == year:
            return r
    return None


def _expensed(depreciation: int, ratio: int) -> int:
    return depreciation * ratio // 100


def _straight(spec: AssetSpec) -> list[YearRow]:
    assert spec.useful_life is not None
    rate = straight_rate_milli(spec.useful_life)
    rows: list[YearRow] = []
    book = spec.cost
    year = spec.start_date.year
    while book > 1:
        months = 12
        if year == spec.start_date.year:
            months = 13 - spec.start_date.month
        disposed = spec.disposed_date
        if disposed is not None:
            if year > disposed.year:
                break
            if year == disposed.year:
                start_month = spec.start_date.month if year == spec.start_date.year else 1
                months = disposed.month - start_month + 1
        dep = _ceil_div(spec.cost * rate * months, 1000 * 12)
        dep = min(dep, book - 1)  # 1円（備忘価額）を残す
        rows.append(
            YearRow(
                year=year,
                months=months,
                rate_milli=rate,
                opening=book,
                depreciation=dep,
                business_ratio=spec.business_ratio,
                expensed=_expensed(dep, spec.business_ratio),
                closing=book - dep,
            )
        )
        book -= dep
        year += 1
    return rows


def _lump3(spec: AssetSpec) -> list[YearRow]:
    per_year = _ceil_div(spec.cost, 3)
    rows: list[YearRow] = []
    book = spec.cost
    for i in range(3):
        dep = per_year if i < 2 else book
        rows.append(
            YearRow(
                year=spec.start_date.year + i,
                months=12,
                rate_milli=None,
                opening=book,
                depreciation=dep,
                business_ratio=spec.business_ratio,
                expensed=_expensed(dep, spec.business_ratio),
                closing=book - dep,
            )
        )
        book -= dep
    return rows


# よく使う資産の法定耐用年数（耐用年数省令 別表第一）。入力画面の候補として使う。
COMMON_USEFUL_LIVES: tuple[tuple[str, int], ...] = (
    ("パソコン（サーバー用を除く）", 4),
    ("サーバー用のパソコン", 5),
    ("プリンター・複合機などの事務機器", 5),
    ("カメラ・映像機器", 5),
    ("スマートフォン・携帯電話", 10),
    ("事務机・椅子（金属製）", 15),
    ("事務机・椅子（金属製以外）", 8),
    ("普通自動車（新車）", 6),
    ("軽自動車（新車）", 4),
)
