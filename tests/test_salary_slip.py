"""給与（源泉徴収票）の入力まわり：法人番号又は所在地、帳簿への入れ間違いの検出、源泉徴収票の読み取り。"""

import json
import sqlite3
from datetime import date

import pytest

from taxreturn.core import receipt_reader as rr
from taxreturn.core import tax_return
from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger, LedgerError, SalarySlip, TransactionDraft, normalize_payer_ref
from test_receipt_reader import FakeClient, FakeRunner, FakeTransport, chat_payload, fake_which, receipt  # noqa: F401

Y = 2026


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


def income(ledger, code, amount, cp="", desc=""):
    aid = next(a.id for a in ledger.accounts() if a.code == code)
    ledger.add_transaction(TransactionDraft.single(date(Y, 12, 25), Kind.INCOME, aid, amount,
                                                   counterparty=cp, description=desc))


# ------------------------------------------------------------------ 法人番号又は所在地
@pytest.mark.parametrize("text, expected", [
    ("１２３４５６７８９０１２３", "1234567890123"),
    ("1234-5678-90123", "1234567890123"),
    ("  札幌市北区北8条西5丁目 ", "札幌市北区北8条西5丁目"),
    ("", ""),
])
def test_normalize_payer_ref(text, expected):
    assert normalize_payer_ref(text) == expected


def test_payer_ref_saved_and_checked(ledger):
    sid = ledger.add_salary_slip(SalarySlip(None, Y, "北海道大学", 400_000, payer_ref="１２３４５６７８９０１２３"))
    assert ledger.salary_slip(sid).payer_ref == "1234567890123"
    with pytest.raises(LedgerError, match="13桁"):
        ledger.add_salary_slip(SalarySlip(None, Y, "塾", 1000, payer_ref="123456789012"))
    s = ledger.salary_slip(sid)
    ledger.update_salary_slip(SalarySlip(s.id, Y, s.payer, s.payment, payer_ref="札幌市北区"))
    assert ledger.salary_slip(sid).payer_ref == "札幌市北区"


def test_v5_database_gets_payer_ref(tmp_path):
    lg = Ledger(tmp_path / "data")
    lg.add_salary_slip(SalarySlip(None, Y, "塾", 600_000))
    lg.close()
    con = sqlite3.connect(tmp_path / "data" / "ledger.sqlite3")
    con.execute("ALTER TABLE salary_slips DROP COLUMN payer_ref")
    con.execute("PRAGMA user_version = 5")
    con.commit()
    con.close()
    lg = Ledger(tmp_path / "data")
    assert [s.payer_ref for s in lg.salary_slips(Y)] == [""]
    assert lg.conn.execute("PRAGMA user_version").fetchone()[0] == 6
    lg.close()


def test_second_table_has_payer_ref(ledger):
    ledger.add_salary_slip(SalarySlip(None, Y, "北海道大学（TA）", 400_000, payer_ref="1234567890123"))
    r = tax_return.build(ledger, Y)
    assert [(d.payer, d.payer_ref) for d in r.details] == [("北海道大学（TA）", "1234567890123")]
    assert not any("法人番号又は所在地" in w for w in r.warnings)


# ------------------------------------------------------------------ 帳簿への入れ間違い
@pytest.mark.parametrize("text, word", [
    ("塾のアルバイト代", "アルバイト"),
    ("TA 謝金", "TA"),
    ("ＴＡ（前期）", "TA"),
    ("北大RA", "RA"),
    ("12月分給与", "給与"),
    ("DATA 分析の報酬", None),
    ("研究奨励費", None),
    ("TAXI", None),
])
def test_salary_word(text, word):
    assert tax_return.salary_word(text) == word


def test_salary_in_ledger_is_warned_and_counted_as_misc(ledger):
    """Jun さんが確認した状況：バイト代を帳簿の収入に入れると、雑所得に入って給与所得控除が引かれない。"""
    income(ledger, "stipend", 2_400_000, cp="JST")
    income(ledger, "other_income", 600_000, cp="塾", desc="アルバイト代")
    r = tax_return.build(ledger, Y)
    assert r.amount("ク") == 3_000_000 and r.amount("オ") == 0
    assert any("給与のような取引が 1 件" in w and "塾（アルバイト）" in w for w in r.warnings)


def test_salary_as_slip_gets_salary_deduction(ledger):
    income(ledger, "stipend", 2_400_000, cp="JST")
    ledger.add_salary_slip(SalarySlip(None, Y, "塾", 600_000, payer_ref="札幌市"))
    r = tax_return.build(ledger, Y)
    assert (r.amount("ク"), r.amount("オ"), r.amount("⑥"), r.total_income) == (2_400_000, 600_000, 0, 2_400_000)
    assert not any("給与のような" in w for w in r.warnings)


# ------------------------------------------------------------------ 源泉徴収票の読み取り
def slip_json(**over):
    data = {"year": 2026, "payer": "国立大学法人北海道大学", "payer_ref": "1234567890123",
            "payment": 412_000, "withholding": 0, "social_insurance": 0, "notes": []}
    data.update(over)
    return data


def test_to_slip_draft():
    d = rr.to_slip_draft(slip_json())
    assert (d.year, d.payer, d.payer_ref, d.payment, d.withholding, d.social_insurance, d.notes) == (
        2026, "国立大学法人北海道大学", "1234567890123", 412_000, 0, 0, [])


def test_to_slip_draft_drops_my_number_and_flags_problems():
    d = rr.to_slip_draft(slip_json(year=0, payer_ref="1234 5678 9012", payment=0, withholding=5000))
    assert d.year is None and d.payer_ref == ""
    assert any("個人番号" in n for n in d.notes)
    assert any("支払金額を読み取れません" in n for n in d.notes)
    assert any("支払金額より大きく" in n for n in d.notes)


def test_claude_reads_slip(receipt):  # noqa: F811
    client = FakeClient(json.dumps(slip_json(), ensure_ascii=False))
    d = rr.ClaudeReceiptReader("k", client=client).read_slip(receipt)
    assert d.payment == 412_000
    kw = client.calls[0]
    assert "源泉徴収票" in kw["system"] and kw["output_config"]["format"]["schema"] is rr.SLIP_SCHEMA


def test_openai_reads_slip(receipt):  # noqa: F811
    t = FakeTransport(payload=chat_payload(json.dumps(slip_json(), ensure_ascii=False)))
    d = rr.make_reader("openai", "sk-x", transport=t).read_slip(receipt)
    assert d.payer == "国立大学法人北海道大学"
    body = t.calls[0][2]
    assert body["response_format"]["json_schema"]["name"] == "salary_slip"


def test_cli_reads_slip(receipt, fake_which):  # noqa: F811
    out = json.dumps({"is_error": False, "structured_output": slip_json(), "usage": {}})
    run = FakeRunner(out=out)
    d = rr.make_reader("claude_code", None, runner=run).read_slip(receipt)
    assert d.payment == 412_000
    args, stdin, _cwd, _files = run.calls[0]
    assert "源泉徴収票" in stdin and json.loads(args[args.index("--json-schema") + 1]) == rr.SLIP_SCHEMA
    run = FakeRunner(write=json.dumps(slip_json()))
    assert rr.make_reader("codex", None, runner=run).read_slip(receipt).payment == 412_000


def test_blocked_reader_refuses_slip(receipt):  # noqa: F811
    with pytest.raises(rr.ReadError, match="外部に送信しない"):
        rr.BlockedReader("Claude").read_slip(receipt)


def test_receipt_schema_flags_salary(ledger):
    assert "salary" in rr.output_schema(["雑費"])["required"]
    data = {"kind": "income", "date": "", "counterparty": "塾", "total": 50_000, "items": [],
            "salary": True, "notes": []}
    assert rr.to_draft(data, ledger.accounts()).salary is True
