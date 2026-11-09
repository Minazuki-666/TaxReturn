"""確定申告書（第一表・第二表）の記入値を帳簿と源泉徴収票から組み立てる。

想定しているのは、研究奨励費（JST SPRING・大学のフェローシップなど）を雑所得として受け取り、
TA・RA・アルバイトの給与もある人。事業所得の人にも同じ形で使える。

- 雑所得と事業所得は、どちらも「収入金額 − 必要経費」で計算は同じ。記入する欄だけが違う。
    事業所得          第一表 ア・①（収支内訳書を添付）
    雑所得（業務）    第一表 キ・⑧
    雑所得（その他）  第一表 ク・⑨
- 雑所得の赤字は0円として扱い、給与所得などとは損益通算しない（国税庁 タックスアンサー No.1500）。
- 給与は源泉徴収票の支払金額を合計して、給与所得控除後の金額を求める（tax_rules.salary_income）。
- 税額（所得控除・税額計算）は扱わない。e-Tax の確定申告書等作成コーナーで計算する。

欄の記号・番号は令和7年分の手引きに合わせている。
  https://www.nta.go.jp/taxes/shiraberu/shinkoku/tebiki/2025/03/order2/3-2_07.htm（雑所得）
  https://www.nta.go.jp/taxes/shiraberu/shinkoku/tebiki/2025/03/order2/3-2_06.htm（給与所得）
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from taxreturn.core import statement, tax_rules
from taxreturn.core.accounts import Category, IncomeType, Kind
from taxreturn.core.ledger import Ledger, SalarySlip


@dataclass(frozen=True)
class Field:
    """第一表の1欄。"""

    section: str  # 収入金額等 / 所得金額等 / 税金の計算 など
    no: str  # 欄の記号・番号（ア・①など）
    label: str
    amount: int
    total: bool = False
    note: str = ""


@dataclass(frozen=True)
class IncomeDetail:
    """第二表「所得の内訳」の1行。"""

    kind: str  # 所得の種類（給与・雑など）
    item: str  # 種目（給料・研究奨励費など）
    payer: str  # 給与などの支払者（名称）
    revenue: int  # 収入金額
    withholding: int  # 源泉徴収税額
    payer_ref: str = ""  # 支払者の法人番号又は所在地


@dataclass(frozen=True)
class Check:
    """扶養などの所得要件の判定（目安）。"""

    title: str
    ok: bool  # 要件を満たすか
    detail: str


@dataclass
class TaxReturn:
    year: int
    income_type: IncomeType
    # 帳簿（事業・雑）
    revenue: int  # 収入金額
    expenses: int  # 必要経費（売上原価＋経費）
    profit: int  # 収入金額 − 必要経費（赤字のときは負）
    expense_rows: list[tuple[str, int]]  # 必要経費の内訳（科目名, 金額）
    # 給与
    salary_slips: list[SalarySlip]
    salary_revenue: int
    salary_income: int
    withholding: int  # 源泉徴収税額の合計
    social_insurance: int  # 源泉徴収票の社会保険料等の金額の合計
    # 申告書
    fields: list[Field]
    details: list[IncomeDetail]
    total_income: int  # 合計所得金額
    checks: list[Check]
    warnings: list[str] = field(default_factory=list)

    def amount(self, no: str) -> int:
        for f in self.fields:
            if f.no == no:
                return f.amount
        raise KeyError(no)

    @property
    def book_income(self) -> int:
        """事業所得・雑所得の金額（赤字は0円）。"""
        return max(self.profit, 0)


_REVENUE_SYMBOL = {IncomeType.BUSINESS: "ア", IncomeType.MISC_BUSINESS: "キ", IncomeType.MISC_OTHER: "ク"}
_INCOME_NO = {IncomeType.BUSINESS: "①", IncomeType.MISC_BUSINESS: "⑧", IncomeType.MISC_OTHER: "⑨"}
_LABEL = {IncomeType.BUSINESS: "事業（営業等）", IncomeType.MISC_BUSINESS: "雑（業務）",
          IncomeType.MISC_OTHER: "雑（その他）"}


# 給与（TA・RA・アルバイトなど）らしい言葉。帳簿の収入に給与を入れてしまうのを防ぐ
_SALARY_WORDS = ("給与", "給料", "賃金", "時給", "アルバイト", "バイト", "パート", "源泉徴収票",
                 "ティーチングアシスタント", "ティーチング・アシスタント", "リサーチアシスタント", "リサーチ・アシスタント")
_SALARY_ABBR = re.compile(r"(?<![A-Za-z])(TA|RA)(?![A-Za-z])")


def salary_word(*texts: str) -> str | None:
    """文字列に給与らしい言葉があれば、その言葉を返す（なければ None）。"""
    for text in texts:
        t = unicodedata.normalize("NFKC", text or "")
        for w in _SALARY_WORDS:
            if w in t:
                return w
        m = _SALARY_ABBR.search(t)
        if m:
            return m.group(1)
    return None


def salary_like_transactions(ledger: Ledger, year: int) -> list[tuple[str, str]]:
    """帳簿の収入のうち、給与らしい取引の（取引先, 見つかった言葉）。"""
    out = []
    for tx in ledger.transactions(year):
        if tx.kind is not Kind.INCOME:
            continue
        word = salary_word(tx.counterparty, tx.memo, *(ln.description for ln in tx.lines))
        if word:
            out.append((tx.counterparty or "（取引先なし）", word))
    return out


def _income_details(ledger: Ledger, year: int, kind_label: str) -> list[IncomeDetail]:
    """収入の明細を（科目, 支払者）ごとにまとめる。"""
    groups: dict[tuple[str, str], int] = {}
    for tx in ledger.transactions(year):
        if tx.kind is not Kind.INCOME:
            continue
        for ln in tx.lines:
            if ln.account.category is not Category.INCOME:
                continue
            key = (ln.account.name, tx.counterparty or "（支払者なし）")
            groups[key] = groups.get(key, 0) + ln.booked_amount
    rows = [IncomeDetail(kind_label, item, payer, v, 0) for (item, payer), v in groups.items()]
    rows.sort(key=lambda r: r.revenue, reverse=True)
    return rows


def build(ledger: Ledger, year: int) -> TaxReturn:
    settings = ledger.year_settings(year)
    it = settings.income_type
    rules = tax_rules.rules(year)
    st = statement.build(ledger, year)

    # 帳簿の所得：収入（④）− 売上原価（⑨）− 経費（⑱）。専従者控除は事業所得だけのもの
    revenue = st.amount("④")
    expenses = st.amount("⑨") + st.amount("⑱")
    profit = revenue - expenses
    if it is IncomeType.BUSINESS:
        profit -= settings.family_deduction
    book_income = max(profit, 0) if it.is_misc else profit
    expense_rows = [(ln.label, ln.amount) for ln in st.lines
                    if ln.section == "経費" and not ln.total and ln.amount]
    if st.amount("⑨"):
        expense_rows.insert(0, ("売上原価", st.amount("⑨")))

    # 給与
    slips = ledger.salary_slips(year)
    salary_revenue = sum(s.payment for s in slips)
    salary_income = tax_rules.salary_income(year, salary_revenue)
    withholding = sum(s.withholding for s in slips)
    social = sum(s.social_insurance for s in slips)

    # 第一表
    fields: list[Field] = []
    sym, no, name = _REVENUE_SYMBOL[it], _INCOME_NO[it], _LABEL[it]
    fields.append(Field("収入金額等", sym, name, revenue))
    fields.append(Field("収入金額等", "オ", "給与", salary_revenue, note="源泉徴収票の支払金額の合計"))
    fields.append(Field("所得金額等", no, name, book_income,
                        note="収入金額 − 必要経費" + ("（赤字は0円）" if it.is_misc else "")))
    fields.append(Field("所得金額等", "⑥", "給与", salary_income, note="給与所得控除後の金額"))
    if it.is_misc:
        fields.append(Field("所得金額等", "⑩", "雑の計", book_income, total=True, note="⑦＋⑧＋⑨"))
    total_income = max(book_income, 0) + salary_income if it.is_misc else book_income + salary_income
    fields.append(Field("所得金額等", "⑫", "合計", total_income, total=True,
                        note="①から⑥までの計＋⑩＋⑪"))
    fields.append(Field("税金の計算", "㊾", "源泉徴収税額", withholding, note="源泉徴収票の源泉徴収税額の合計"))
    fields.append(Field("所得から差し引かれる金額", "⑬", "社会保険料控除（源泉徴収票の分）", social,
                        note="国民年金・国民健康保険など自分で払った分は別に足す"))

    # 第二表 所得の内訳
    details = [IncomeDetail("給与", "給料", s.payer, s.payment, s.withholding, s.payer_ref) for s in slips]
    if it.is_misc:
        details += _income_details(ledger, year, _LABEL[it])

    # 扶養などの判定（目安）
    other_than_salary = max(book_income, 0)
    checks = [
        Check("親の扶養控除の対象（扶養親族）", total_income <= rules.dependent_limit,
              f"合計所得金額 {rules.dependent_limit:,}円以下"),
        Check("特定親族特別控除の対象（19〜22歳）",
              rules.dependent_limit < total_income <= rules.specific_relative_limit,
              f"合計所得金額 {rules.dependent_limit + 1:,}〜{rules.specific_relative_limit:,}円（親の控除額は段階的）"),
        Check("勤労学生控除", total_income <= rules.working_student_limit and other_than_salary
              <= rules.working_student_other_limit,
              f"合計所得金額 {rules.working_student_limit:,}円以下、かつ給与以外の所得 "
              f"{rules.working_student_other_limit:,}円以下"),
    ]

    warnings: list[str] = []
    salary_like = salary_like_transactions(ledger, year)
    if salary_like:
        shown = "、".join(f"{cp}（{w}）" for cp, w in salary_like[:3]) + ("ほか" if len(salary_like) > 3 else "")
        warnings.append(
            f"帳簿の収入に給与のような取引が {len(salary_like)} 件あります：{shown}。"
            f"TA・RA・アルバイトなどの給与は、取引ではなく下の「源泉徴収票を追加」から入れてください。"
            f"帳簿に入れたままだと{_LABEL[it]}の収入に入り、給与所得控除が引かれません。")
    if not rules.known:
        warnings.append(f"{year}年分の給与所得控除・所得要件は未収録のため、近い年分の値で計算しています。")
    if it.is_misc and profit < 0:
        warnings.append(f"雑所得が {profit:,}円の赤字です。赤字は0円として扱い、給与所得とは相殺できません。")
    if it.is_misc and settings.family_deduction:
        warnings.append("専従者控除は事業所得だけの制度のため、雑所得の計算には入れていません。")
    if it is IncomeType.MISC_BUSINESS and revenue > 3_000_000:
        warnings.append(
            f"業務に係る雑所得の収入金額が300万円を超えています。{year + 2}年分は現金預金取引等関係書類の保存が必要です"
            f"（1,000万円を超えると {year + 2}年分に収支内訳書の添付も必要）。"
        )
    if any(not s.payer_ref for s in slips):
        warnings.append("第二表の「所得の内訳」には支払者の法人番号又は所在地も書きます。"
                        "源泉徴収票の編集で入力してください。")
    for msg in st.warnings:
        if it.is_misc and (msg.startswith("様式に欄のない") or msg.startswith("専従者控除が")):
            continue  # 収支内訳書の様式に関する注意は雑所得では不要
        warnings.append(msg)

    return TaxReturn(
        year=year, income_type=it, revenue=revenue, expenses=expenses, profit=profit,
        expense_rows=expense_rows, salary_slips=slips, salary_revenue=salary_revenue,
        salary_income=salary_income, withholding=withholding, social_insurance=social,
        fields=fields, details=details, total_income=total_income, checks=checks, warnings=warnings,
    )
