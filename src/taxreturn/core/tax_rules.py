"""年分ごとに変わる所得税の規定（給与所得控除と、扶養などの所得要件）。

令和7年度・令和8年度の税制改正で、給与所得控除の最低保障額と扶養親族等の所得要件が
年分ごとに変わったため、年分をキーにして持つ。

出典
  令和7年分  国税庁「令和7年度税制改正による所得税の基礎控除の見直し等について」
             https://www.nta.go.jp/users/gensen/2025kiso/index.htm
             確定申告の手引き 給与所得の計算 https://www.nta.go.jp/taxes/shiraberu/shinkoku/tebiki/2025/03/order2/3-2_06.htm
  令和8・9年分 国税庁「令和8年分 年末調整のしかた」Ⅰ 昨年と比べて変わった点
             https://www.nta.go.jp/publication/pamph/gensen/nencho2026/pdf/102.pdf
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class YearRules:
    year: int
    salary_min_deduction: int  # 給与所得控除の最低保障額
    salary_min_until: int  # この金額未満なら「収入 − 最低保障額」で計算する
    dependent_limit: int  # 扶養親族・同一生計配偶者の合計所得金額の上限
    specific_relative_limit: int  # 特定親族特別控除の対象となる合計所得金額の上限
    working_student_limit: int  # 勤労学生控除の合計所得金額の上限
    working_student_other_limit: int = 100_000  # 勤労学生：給与所得等以外の所得の上限
    known: bool = True  # False のときは、規定を収録していない年分に近い年の値を使っている


_R7 = dict(salary_min_deduction=650_000, salary_min_until=1_900_000,
           dependent_limit=580_000, specific_relative_limit=1_230_000, working_student_limit=850_000)
_R8 = dict(salary_min_deduction=740_000, salary_min_until=2_200_000,
           dependent_limit=620_000, specific_relative_limit=1_230_000, working_student_limit=890_000)
_RULES = {2025: _R7, 2026: _R8, 2027: _R8}
FIRST_YEAR, LAST_YEAR = min(_RULES), max(_RULES)


def rules(year: int) -> YearRules:
    if year in _RULES:
        return YearRules(year, **_RULES[year])
    near = FIRST_YEAR if year < FIRST_YEAR else LAST_YEAR
    return YearRules(year, **_RULES[near], known=False)


def salary_income(year: int, revenue: int) -> int:
    """給与等の収入金額（源泉徴収票の支払金額の合計）から給与所得の金額を求める。

    660万円未満は所得税法別表第五（4,000円刻みの表）によるため、手引きの計算式
    （収入金額 ÷ 4 の千円未満を切り捨てた B を使う式）で同じ値を出す。
    所得金額調整控除（収入850万円超など）は扱わない。
    """
    r = rules(year)
    a = revenue
    if a < r.salary_min_deduction + 1000:
        return 0  # 別表第五：65万1千円未満（令和8・9年分は74万1千円未満）は0円
    if a < r.salary_min_until:
        income = a - r.salary_min_deduction
        if r.salary_min_until == 2_200_000 and a >= 2_191_000:
            # 令和8・9年分の特例：219万1千円〜220万円未満は表の刻みに合わせる（145.1万〜145.6万円）
            income = max(1_451_000, a // 4000 * 4000 - r.salary_min_deduction)
        return max(income, 0)
    b = a // 4 // 1000 * 1000
    if a < 3_600_000:
        return b * 28 // 10 - 80_000
    if a < 6_600_000:
        return b * 32 // 10 - 440_000
    if a < 8_500_000:
        return a * 9 // 10 - 1_100_000
    return a - 1_950_000
