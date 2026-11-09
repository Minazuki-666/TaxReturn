"""収支内訳書の記入値を CSV と HTML（PDF 用）に書き出す。"""

from __future__ import annotations

import csv
import html
from pathlib import Path

from taxreturn.core.statement import Statement
from taxreturn.core.tax_return import TaxReturn

DEPRECIATION_HEADERS = (
    "減価償却資産の名称等", "面積又は数量", "取得年月", "取得価額", "償却の基礎になる金額", "償却方法",
    "耐用年数", "償却率", "本年中の償却期間", "本年分の普通償却費", "特別償却費", "本年分の償却費合計",
    "事業専用割合(%)", "本年分の必要経費算入額", "未償却残高（期末残高）", "摘要",
)


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """Excel が数式として実行しないようにする（CSV インジェクション対策）。

    = + - @ などで始まる文字列は先頭に ' を付ける。数値はそのまま。
    資産名・支払者名など利用者や AI が入れた文字が入るため。
    """
    if isinstance(value, str) and len(value) > 1 and value.startswith(_FORMULA_START):
        return "'" + value
    return value


class _SafeWriter:
    """csv.writer と同じ使い方で、文字列のセルに safe_cell をかけて書く。"""

    def __init__(self, f):
        self._w = csv.writer(f)

    def writerow(self, row) -> None:
        self._w.writerow([safe_cell(v) for v in row])


def _dep_values(r) -> tuple:
    return (r.name, r.quantity, r.acquired, r.cost, r.base, r.method, r.useful_life, r.rate, r.months,
            r.ordinary, r.special, r.total, r.business_ratio, r.expensed, r.closing, r.note)


def write_csv(st: Statement, path: Path | str) -> None:
    """Excel でそのまま開けるよう UTF-8（BOM 付き）で書き出す。"""
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = _SafeWriter(f)
        w.writerow([f"{st.year}年分 収支内訳書（一般用）記入値"])
        w.writerow([])
        w.writerow(["1ページ目"])
        w.writerow(["区分", "欄", "項目", "金額", "計算"])
        for ln in st.lines:
            w.writerow([ln.section, ln.no, ln.label, ln.amount, ln.note])
        w.writerow([])
        w.writerow(["2ページ目 減価償却費の計算"])
        w.writerow(DEPRECIATION_HEADERS)
        for r in st.depreciation:
            w.writerow(_dep_values(r))
        if st.depreciation:
            w.writerow(["計", "", "", "", "", "", "", "", "",
                        sum(r.ordinary for r in st.depreciation), 0,
                        sum(r.total for r in st.depreciation), "",
                        sum(r.expensed for r in st.depreciation),
                        sum(r.closing for r in st.depreciation), ""])
        for title, rows, cols in (
            ("2ページ目 売上（収入）金額の明細", st.sales, ("売上先", "内容", "売上（収入）金額")),
            ("2ページ目 仕入金額の明細", st.purchases, ("仕入先", "内容", "仕入金額")),
            ("2ページ目 地代家賃の内訳", st.rents, ("支払先", "賃借物件", "本年中の賃借料", "左のうち必要経費算入額")),
            ("2ページ目 利子割引料の内訳", st.interests, ("支払先", "内容", "本年中の利子割引料", "左のうち必要経費算入額")),
        ):
            w.writerow([])
            w.writerow([title])
            w.writerow(cols)
            for r in rows:
                vals = [r.name, r.detail, r.amount]
                if len(cols) == 4:
                    vals.append(r.expensed)
                w.writerow(vals)
        if st.warnings:
            w.writerow([])
            w.writerow(["確認事項"])
            for msg in st.warnings:
                w.writerow([msg])


def _yen(v: int) -> str:
    return f"{v:,}"


def to_html(st: Statement) -> str:
    """PDF 用の HTML。Qt の QTextDocument で描ける範囲の CSS だけを使う。"""
    e = html.escape
    out = [
        "<html><head><style>",
        "body { font-size: 9pt; }",
        "h1 { font-size: 15pt; margin: 0 0 4px 0; }",
        "h2 { font-size: 11pt; margin: 14px 0 4px 0; }",
        "table { border-collapse: collapse; }",
        "th, td { border: 1px solid #98A2B3; padding: 3px 6px; }",
        "th { background: #F2F4F7; font-weight: bold; }",
        "td.num { text-align: right; }",
        "tr.total td { font-weight: bold; background: #F9FAFB; }",
        ".muted { color: #667085; }",
        "</style></head><body>",
        f"<h1>{st.year}年分 収支内訳書（一般用） 記入値</h1>",
        "<p class='muted'>このソフトで帳簿から計算した値です。提出時は国税庁の様式に転記し、"
        "欄の配置がその年分の様式と一致しているか確認してください。</p>",
    ]
    if st.warnings:
        out.append("<h2>確認事項</h2><ul>")
        out += [f"<li>{e(m)}</li>" for m in st.warnings]
        out.append("</ul>")

    out.append("<h2>1ページ目</h2><table width='100%'>")
    out.append("<tr><th>区分</th><th>欄</th><th>項目</th><th>金額（円）</th><th>計算</th></tr>")
    for ln in st.lines:
        cls = " class='total'" if ln.total else ""
        out.append(
            f"<tr{cls}><td>{e(ln.section)}</td><td align='center'>{e(ln.no)}</td><td>{e(ln.label)}</td>"
            f"<td class='num' align='right'>{_yen(ln.amount)}</td><td class='muted'>{e(ln.note)}</td></tr>"
        )
    out.append("</table>")

    out.append("<h2 style='page-break-before: always'>2ページ目 減価償却費の計算</h2>")
    if st.depreciation:
        heads = ("名称", "数量", "取得年月", "取得価額", "償却の基礎", "方法", "耐用年数", "償却率",
                 "期間", "普通償却費", "特別償却費", "償却費計", "事業割合", "必要経費算入額", "未償却残高", "摘要")
        out.append("<table width='100%'><tr>" + "".join(f"<th>{h}</th>" for h in heads) + "</tr>")
        for r in st.depreciation:
            cells = []
            for v in _dep_values(r):
                if isinstance(v, int):
                    cells.append(f"<td class='num' align='right'>{_yen(v)}</td>")
                else:
                    cells.append(f"<td>{e(str(v))}</td>")
            out.append("<tr>" + "".join(cells) + "</tr>")
        out.append(
            "<tr class='total'><td colspan='9'>計</td>"
            f"<td align='right'>{_yen(sum(r.ordinary for r in st.depreciation))}</td><td align='right'>0</td>"
            f"<td align='right'>{_yen(sum(r.total for r in st.depreciation))}</td><td></td>"
            f"<td align='right'>{_yen(sum(r.expensed for r in st.depreciation))}</td>"
            f"<td align='right'>{_yen(sum(r.closing for r in st.depreciation))}</td><td></td></tr></table>"
        )
    else:
        out.append("<p class='muted'>この年に償却する資産はありません。</p>")

    for title, rows, cols, with_exp in (
        ("売上（収入）金額の明細", st.sales, ("売上先", "内容", "金額（円）"), False),
        ("仕入金額の明細", st.purchases, ("仕入先", "内容", "金額（円）"), False),
        ("地代家賃の内訳", st.rents, ("支払先", "賃借物件", "本年中の賃借料", "左のうち必要経費算入額"), True),
        ("利子割引料の内訳", st.interests, ("支払先", "内容", "本年中の利子割引料", "左のうち必要経費算入額"), True),
    ):
        if not rows:
            continue
        out.append(f"<h2>2ページ目 {title}</h2><table width='100%'><tr>")
        out += [f"<th>{c}</th>" for c in cols]
        out.append("</tr>")
        for r in rows:
            out.append(f"<tr><td>{e(r.name)}</td><td>{e(r.detail)}</td>"
                       f"<td class='num' align='right'>{_yen(r.amount)}</td>"
                       + (f"<td class='num' align='right'>{_yen(r.expensed)}</td>" if with_exp else "")
                       + "</tr>")
        out.append("</table>")
    out.append("</body></html>")
    return "\n".join(out)


# ---------------------------------------------------------------- 確定申告書
RETURN_NOTE = ("帳簿と源泉徴収票から計算した値です。所得控除と税額は e-Tax の確定申告書等作成コーナーで"
               "計算してください。欄の記号・番号は令和7年分の手引きに合わせています。")


def write_return_csv(r: TaxReturn, path: Path | str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = _SafeWriter(f)
        w.writerow([f"{r.year}年分 確定申告書 記入値（{r.income_type.label}＋給与所得）"])
        w.writerow([RETURN_NOTE])
        w.writerow([])
        w.writerow(["第一表"])
        w.writerow(["区分", "欄", "項目", "金額", "計算"])
        for fl in r.fields:
            w.writerow([fl.section, fl.no, fl.label, fl.amount, fl.note])
        w.writerow([])
        w.writerow(["第二表 所得の内訳"])
        w.writerow(["所得の種類", "種目", "支払者の名称", "法人番号又は所在地", "収入金額", "源泉徴収税額"])
        for d in r.details:
            w.writerow([d.kind, d.item, d.payer, d.payer_ref, d.revenue, d.withholding])
        w.writerow([])
        w.writerow([f"{r.income_type.label}の計算"])
        w.writerow(["収入金額", r.revenue])
        for name, v in r.expense_rows:
            w.writerow([f"必要経費：{name}", v])
        w.writerow(["必要経費 計", r.expenses])
        w.writerow(["差引金額", r.profit])
        w.writerow([])
        w.writerow(["扶養などの判定（目安）", "合計所得金額", r.total_income])
        for c in r.checks:
            w.writerow([c.title, "対象" if c.ok else "対象外", c.detail])
        if r.warnings:
            w.writerow([])
            w.writerow(["確認事項"])
            for msg in r.warnings:
                w.writerow([msg])


def return_to_html(r: TaxReturn) -> str:
    e = html.escape
    out = [
        "<html><head><style>",
        "body { font-size: 9pt; }",
        "h1 { font-size: 15pt; margin: 0 0 4px 0; }",
        "h2 { font-size: 11pt; margin: 14px 0 4px 0; }",
        "table { border-collapse: collapse; }",
        "th, td { border: 1px solid #98A2B3; padding: 3px 6px; }",
        "th { background: #F2F4F7; font-weight: bold; }",
        "tr.total td { font-weight: bold; background: #F9FAFB; }",
        ".muted { color: #667085; }",
        "</style></head><body>",
        f"<h1>{r.year}年分 確定申告書 記入値（{e(r.income_type.label)}＋給与所得）</h1>",
        f"<p class='muted'>{e(RETURN_NOTE)}</p>",
    ]
    if r.warnings:
        out.append("<h2>確認事項</h2><ul>")
        out += [f"<li>{e(m)}</li>" for m in r.warnings]
        out.append("</ul>")
    out.append("<h2>第一表</h2><table width='100%'>")
    out.append("<tr><th>区分</th><th>欄</th><th>項目</th><th>金額（円）</th><th>計算</th></tr>")
    for fl in r.fields:
        cls = " class='total'" if fl.total else ""
        out.append(f"<tr{cls}><td>{e(fl.section)}</td><td align='center'>{e(fl.no)}</td><td>{e(fl.label)}</td>"
                   f"<td align='right'>{_yen(fl.amount)}</td><td class='muted'>{e(fl.note)}</td></tr>")
    out.append("</table>")
    out.append("<h2>第二表 所得の内訳</h2>")
    if r.details:
        out.append("<table width='100%'><tr><th>所得の種類</th><th>種目</th><th>支払者の名称</th><th>法人番号又は所在地</th>"
                   "<th>収入金額（円）</th><th>源泉徴収税額（円）</th></tr>")
        for d in r.details:
            out.append(f"<tr><td>{e(d.kind)}</td><td>{e(d.item)}</td><td>{e(d.payer)}</td><td>{e(d.payer_ref)}</td>"
                       f"<td align='right'>{_yen(d.revenue)}</td><td align='right'>{_yen(d.withholding)}</td></tr>")
        out.append("</table>")
    else:
        out.append("<p class='muted'>記入する所得はありません。</p>")
    out.append(f"<h2>{e(r.income_type.label)}の計算</h2><table width='60%'>")
    out.append(f"<tr><td>収入金額</td><td align='right'>{_yen(r.revenue)}</td></tr>")
    for name, v in r.expense_rows:
        out.append(f"<tr><td>必要経費：{e(name)}</td><td align='right'>{_yen(v)}</td></tr>")
    out.append(f"<tr class='total'><td>必要経費 計</td><td align='right'>{_yen(r.expenses)}</td></tr>")
    out.append(f"<tr class='total'><td>差引金額</td><td align='right'>{_yen(r.profit)}</td></tr></table>")
    out.append(f"<h2>扶養などの判定（目安） 合計所得金額 {_yen(r.total_income)}円</h2><table width='100%'>")
    for c in r.checks:
        out.append(f"<tr><td>{e(c.title)}</td><td>{'対象' if c.ok else '対象外'}</td>"
                   f"<td class='muted'>{e(c.detail)}</td></tr>")
    out.append("</table></body></html>")
    return "\n".join(out)
