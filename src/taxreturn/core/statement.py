"""収支内訳書（一般用）の記入値を帳簿から組み立てる。

欄番号は国税庁「令和7年分 収支内訳書（一般用）」の様式・書き方に合わせている。
  https://www.nta.go.jp/taxes/shiraberu/shinkoku/tebiki/2025/pdf/034.pdf
令和8年分の様式（【令和８年分以降用】）でも 1ページ目の欄番号①〜㉑と科目の並びは変わらない（2027-01 確認）。
  様式 https://www.nta.go.jp/taxes/shiraberu/shinkoku/yoshiki/01/shinkokusho/pdf/r08/05.pdf
  書き方 https://www.nta.go.jp/taxes/shiraberu/shinkoku/tebiki/2026/pdf/034.pdf
  変わった点：2ページ目の売上先・仕入先の明細が各4行→3行、「新たに届出を行う事項」欄（廃業・評価方法の届出など）の追加。
様式は年分ごとに改訂されることがあるため、提出前に必ずその年分の様式と照らし合わせること。

1ページ目
  収入金額   ① 売上（収入）金額  ② 家事消費  ③ その他の収入  ④ 計（①〜③）
  売上原価   ⑤ 期首商品棚卸高  ⑥ 仕入金額  ⑦ 小計（⑤＋⑥）  ⑧ 期末商品棚卸高  ⑨ 差引原価（⑦−⑧）
             ⑩ 差引金額（④−⑨）
  経費       ⑪ 給料賃金 ⑫ 外注工賃 ⑬ 減価償却費 ⑭ 貸倒金 ⑮ 地代家賃 ⑯ 利子割引料
             その他の経費（租税公課〜福利厚生費、空欄、雑費） ⑰ 小計
             ⑱ 経費計（⑪〜⑰）
  ⑲ 専従者控除前の所得金額（⑩−⑱）  ⑳ 専従者控除  ㉑ 所得金額（⑲−⑳）
"""

from __future__ import annotations

from dataclasses import dataclass, field

from taxreturn.core.accounts import Category
from taxreturn.core.depreciation import Method
from taxreturn.core.ledger import Ledger

# 1ページ目で欄番号を持つ科目
NUMBERED = {
    "sales": "①",
    "household": "②",
    "other_income": "③",
    "purchases": "⑥",
    "wages": "⑪",
    "outsourcing": "⑫",
    "depreciation": "⑬",
    "bad_debts": "⑭",
    "rent": "⑮",
    "interest": "⑯",
}
MAIN_EXPENSES = ("wages", "outsourcing", "depreciation", "bad_debts", "rent", "interest")
OTHER_EXPENSES = ("taxes", "shipping", "utilities", "travel", "communication", "advertising",
                  "entertainment", "insurance", "repairs", "supplies", "welfare")


@dataclass(frozen=True)
class Line:
    """1ページ目の1行。"""

    section: str  # 収入金額 / 売上原価 / 経費 / 所得金額
    no: str  # 欄番号（その他の経費は空）
    label: str
    amount: int
    total: bool = False  # 計・小計などの集計行
    note: str = ""  # 計算式など


@dataclass(frozen=True)
class DepreciationRow:
    """2ページ目「減価償却費の計算」の1行。"""

    name: str
    quantity: str
    acquired: str  # 取得年月（例: 2026年4月）
    cost: int  # 取得価額
    base: int  # 償却の基礎になる金額
    method: str
    useful_life: str
    rate: str
    months: str  # 本年中の償却期間（例: 9/12）
    ordinary: int  # 本年分の普通償却費
    special: int  # 特別償却費
    total: int  # 本年分の償却費合計
    business_ratio: int
    expensed: int  # 本年分の必要経費算入額
    closing: int  # 未償却残高（期末残高）
    note: str = ""


@dataclass(frozen=True)
class PartyRow:
    """売上先・仕入先・地代家賃の支払先などの明細1行。"""

    name: str
    detail: str
    amount: int  # 本年中の金額
    expensed: int  # うち必要経費算入額（売上・仕入は amount と同じ）


@dataclass
class Statement:
    year: int
    lines: list[Line]
    depreciation: list[DepreciationRow]
    sales: list[PartyRow]
    purchases: list[PartyRow]
    rents: list[PartyRow]
    interests: list[PartyRow]
    warnings: list[str] = field(default_factory=list)

    def amount(self, no: str) -> int:
        for ln in self.lines:
            if ln.no == no:
                return ln.amount
        raise KeyError(no)


def _party_rows(ledger: Ledger, year: int, code: str) -> list[PartyRow]:
    """科目の明細を取引先ごとにまとめる（金額の大きい順）。"""
    groups: dict[str, list] = {}
    for tx in ledger.transactions(year):
        for ln in tx.lines:
            if ln.account.code != code:
                continue
            g = groups.setdefault(tx.counterparty or "（取引先なし）", [0, 0, []])
            g[0] += ln.amount
            g[1] += ln.booked_amount
            if ln.description and ln.description not in g[2]:
                g[2].append(ln.description)
    rows = [PartyRow(name, "、".join(desc[:3]) + ("ほか" if len(desc) > 3 else ""), a, b)
            for name, (a, b, desc) in groups.items()]
    rows.sort(key=lambda r: r.amount, reverse=True)
    return rows


def build(ledger: Ledger, year: int) -> Statement:
    settings = ledger.year_settings(year)

    by_code: dict[str, int] = {}
    custom: dict[str, int] = {}
    for tx in ledger.transactions(year):
        for ln in tx.lines:
            a = ln.account
            if a.category is Category.ASSET:
                continue
            if a.code == "stipend":
                # 研究奨励費は売上（収入）金額に含める（業務に係る雑所得で収支内訳書を使う場合）
                by_code["sales"] = by_code.get("sales", 0) + ln.booked_amount
            elif a.is_system and (a.code in NUMBERED or a.code in OTHER_EXPENSES or a.code == "misc"):
                by_code[a.code] = by_code.get(a.code, 0) + ln.booked_amount
            else:
                # 様式に欄のない科目（独自の科目、授業料などの研究向け科目）は空欄に書く
                custom[a.name] = custom.get(a.name, 0) + ln.booked_amount
    by_code["depreciation"] = ledger.depreciation_total(year)

    def amt(code: str) -> int:
        return by_code.get(code, 0)

    names = {a.code: a.name for a in ledger.accounts()}
    lines: list[Line] = []

    # 収入金額
    for code in ("sales", "household", "other_income"):
        lines.append(Line("収入金額", NUMBERED[code], names[code], amt(code)))
    l4 = amt("sales") + amt("household") + amt("other_income")
    lines.append(Line("収入金額", "④", "計", l4, total=True, note="①＋②＋③"))

    # 売上原価
    l5, l6, l8 = settings.opening_inventory, amt("purchases"), settings.closing_inventory
    l7 = l5 + l6
    l9 = l7 - l8
    lines += [
        Line("売上原価", "⑤", "期首商品（製品）棚卸高", l5),
        Line("売上原価", "⑥", "仕入金額（製品製造原価）", l6),
        Line("売上原価", "⑦", "小計", l7, total=True, note="⑤＋⑥"),
        Line("売上原価", "⑧", "期末商品（製品）棚卸高", l8),
        Line("売上原価", "⑨", "差引原価", l9, total=True, note="⑦−⑧"),
    ]
    l10 = l4 - l9
    lines.append(Line("売上原価", "⑩", "差引金額", l10, total=True, note="④−⑨"))

    # 経費
    for code in MAIN_EXPENSES:
        lines.append(Line("経費", NUMBERED[code], names[code], amt(code)))
    l17 = 0
    for code in OTHER_EXPENSES:
        lines.append(Line("経費", "", names[code], amt(code)))
        l17 += amt(code)
    for name, v in custom.items():
        lines.append(Line("経費", "", name, v, note="空欄に記入"))
        l17 += v
    lines.append(Line("経費", "", names["misc"], amt("misc")))
    l17 += amt("misc")
    lines.append(Line("経費", "⑰", "小計", l17, total=True, note="その他の経費の計"))
    l18 = sum(amt(c) for c in MAIN_EXPENSES) + l17
    lines.append(Line("経費", "⑱", "経費計", l18, total=True, note="⑪〜⑰の計"))

    # 所得金額
    l19 = l10 - l18
    l20 = settings.family_deduction
    lines += [
        Line("所得金額", "⑲", "専従者控除前の所得金額", l19, total=True, note="⑩−⑱"),
        Line("所得金額", "⑳", "専従者控除", l20),
        Line("所得金額", "㉑", "所得金額", l19 - l20, total=True, note="⑲−⑳"),
    ]

    # 2ページ目：減価償却費の計算
    dep_rows: list[DepreciationRow] = []
    for a in ledger.assets():
        r = a.for_year(year)
        if r is None:
            continue
        straight = a.method is Method.STRAIGHT
        dep_rows.append(DepreciationRow(
            name=a.name if straight else f"{a.name}（一括償却資産）",
            quantity=a.quantity,
            acquired=f"{a.acquired_date.year}年{a.acquired_date.month}月",
            cost=a.cost,
            base=a.cost,
            method="定額法" if straight else "−",
            useful_life=f"{a.useful_life}年" if straight else "−",
            rate=r.rate if straight else "1/3",
            months=f"{r.months}/12" if straight else "−",
            ordinary=r.depreciation,
            special=0,
            total=r.depreciation,
            business_ratio=a.business_ratio,
            expensed=r.expensed,
            closing=r.closing,
            note=f"{a.disposed_date:%Y/%m/%d}処分" if a.disposed_date else "",
        ))

    warnings: list[str] = []
    if len(custom) > 2:
        warnings.append(
            f"様式に欄のない経費科目が {len(custom)} 個あります。様式の空欄に収まらない場合は雑費にまとめるなど調整してください。"
        )
    if l20 and l19 > 0 and l20 > l19:
        warnings.append("専従者控除が専従者控除前の所得金額を超えています。控除額を確認してください。")
    pending = ledger.asset_purchases()
    if any(tx.tx_date.year <= year for tx, _ in pending):
        warnings.append("固定資産台帳に登録していない「固定資産の購入」があります。減価償却費に反映されていません。")
    missing = ledger.totals(year)["missing_evidence"]
    if missing:
        warnings.append(f"証憑が未添付の取引が {missing} 件あります。")

    return Statement(
        year=year,
        lines=lines,
        depreciation=dep_rows,
        sales=_party_rows(ledger, year, "sales") + _party_rows(ledger, year, "stipend"),
        purchases=_party_rows(ledger, year, "purchases"),
        rents=_party_rows(ledger, year, "rent"),
        interests=_party_rows(ledger, year, "interest"),
        warnings=warnings,
    )
