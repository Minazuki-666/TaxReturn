"""証憑の読み取り（API は呼ばず、偽のクライアントで確認する）。"""

import json
import os
import stat
from datetime import date
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from PySide6.QtGui import QColor, QImage

from taxreturn.core import receipt_reader as rr
from taxreturn.core.accounts import Kind
from taxreturn.core.ledger import Ledger


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


def acc(ledger, code):
    return next(a for a in ledger.accounts() if a.code == code)


def amazon_json(**over):
    data = {
        "kind": "expense", "date": "2026-10-13", "counterparty": "Amazon", "total": 8427,
        "items": [
            {"account": "消耗品費", "description": "プロテインシェイカー", "amount": 840},
            {"account": "新聞図書費", "description": "統計学の教科書", "amount": 7587},
        ],
        "notes": [],
    }
    data.update(over)
    return data


class FakeClient:
    def __init__(self, text="", stop_reason="end_turn", error=None):
        self.calls = []
        self.text, self.stop_reason, self.error = text, stop_reason, error
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop_reason,
                               content=[SimpleNamespace(type="text", text=self.text)])


@pytest.fixture
def receipt(tmp_path):
    p = tmp_path / "r.png"
    img = QImage(40, 60, QImage.Format_RGB32)
    img.fill(QColor("white"))
    img.save(str(p))
    return p


# ------------------------------------------------------------------ 下書きへの変換
def test_to_draft_maps_accounts(ledger):
    d = rr.to_draft(amazon_json(), ledger.accounts())
    assert d.kind is Kind.EXPENSE
    assert d.tx_date == date(2026, 10, 13)
    assert d.counterparty == "Amazon" and d.total == 8427
    assert [(i.account_id, i.description, i.amount) for i in d.items] == [
        (acc(ledger, "supplies").id, "プロテインシェイカー", 840),
        (acc(ledger, "books").id, "統計学の教科書", 7587),
    ]
    assert d.notes == []


def test_to_draft_notes_mismatch_and_bad_values(ledger):
    d = rr.to_draft(amazon_json(total=9000, date="令和8年", items=[
        {"account": "売上（収入）金額", "description": "x", "amount": 8000},  # 支出に使えない科目
        {"account": "消耗品費", "description": "zero", "amount": 0},
    ]), ledger.accounts())
    assert d.tx_date is None
    assert [i.account_id for i in d.items] == [acc(ledger, "misc").id]
    assert any("1,000円" in n for n in d.notes)
    assert any("令和8年" in n for n in d.notes)
    assert any("雑費" in n for n in d.notes)


def test_to_draft_income_without_items(ledger):
    d = rr.to_draft({"kind": "income", "date": "", "counterparty": "北海道大学", "total": 200000,
                     "items": [], "notes": ["月額の支払通知"]}, ledger.accounts())
    assert d.kind is Kind.INCOME
    assert [(i.account_id, i.amount) for i in d.items] == [(acc(ledger, "other_income").id, 200000)]
    assert d.notes == ["月額の支払通知"]


# ------------------------------------------------------------------ 送るファイル
def test_content_block_png_and_pdf(tmp_path, receipt):
    b = rr.content_block(receipt)
    assert b["type"] == "image" and b["source"]["media_type"] == "image/png"
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    b = rr.content_block(pdf)
    assert b["type"] == "document" and b["source"]["media_type"] == "application/pdf"


def test_large_image_is_shrunk_to_jpeg(tmp_path):
    p = tmp_path / "big.png"
    img = QImage(3000, 4000, QImage.Format_RGB32)
    img.fill(QColor("white"))
    img.save(str(p))
    b = rr.content_block(p)
    assert b["source"]["media_type"] == "image/jpeg"
    import base64

    out = QImage.fromData(base64.b64decode(b["source"]["data"]))
    assert max(out.width(), out.height()) == rr.MAX_IMAGE_EDGE


def test_unreadable_image_raises(tmp_path):
    p = tmp_path / "x.heic"
    p.write_bytes(b"not an image")
    with pytest.raises(rr.ReadError, match="開けません"):
        rr.content_block(p)


# ------------------------------------------------------------------ Claude API
def test_claude_reader_request_and_result(ledger, receipt):
    client = FakeClient(json.dumps(amazon_json(), ensure_ascii=False))
    reader = rr.ClaudeReceiptReader("k", client=client)
    d = reader.read(receipt, ledger.accounts())
    assert d.total == 8427 and len(d.items) == 2
    kw = client.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    enum = kw["output_config"]["format"]["schema"]["properties"]["items"]["items"]["properties"]["account"]["enum"]
    assert "研究奨励費" in enum and "減価償却費" not in enum
    content = kw["messages"][0]["content"]
    assert content[0]["type"] == "image" and "科目一覧" in content[1]["text"]
    assert kw["fallbacks"] == "default"


@pytest.mark.parametrize("client, msg", [
    (FakeClient(stop_reason="refusal"), "読み取れません"),
    (FakeClient("not json"), "解釈できません"),
    (FakeClient(error=anthropic.AuthenticationError(
        "bad", response=httpx2.Response(401, request=httpx2.Request("POST", "https://x")), body=None)),
     "API キー"),
    (FakeClient(error=anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))), "接続"),
])
def test_claude_reader_errors(ledger, receipt, client, msg):
    with pytest.raises(rr.ReadError, match=msg):
        rr.ClaudeReceiptReader("k", client=client).read(receipt, ledger.accounts())


# ------------------------------------------------------------------ 設定
def test_config_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert rr.api_key(tmp_path) is None and rr.default_reader(tmp_path) is None
    rr.save_config(tmp_path, anthropic_api_key="sk-test", model="claude-sonnet-5-5")
    assert rr.api_key(tmp_path) == "sk-test"
    if os.name == "posix":
        assert stat.S_IMODE(rr.config_path(tmp_path).stat().st_mode) == 0o600
    reader = rr.default_reader(tmp_path)
    assert isinstance(reader, rr.ClaudeReceiptReader) and reader.model == "claude-sonnet-5-5"
    rr.save_config(tmp_path, anthropic_api_key=None)
    assert rr.api_key(tmp_path) is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert rr.api_key(tmp_path) == "sk-env"


def test_haiku_has_no_server_fallback(ledger, receipt):
    client = FakeClient(json.dumps(amazon_json(), ensure_ascii=False))
    rr.ClaudeReceiptReader("k", model="claude-haiku-5-5", client=client).read(receipt, ledger.accounts())
    assert "fallbacks" not in client.calls[0] and "betas" not in client.calls[0]
    rr.ClaudeReceiptReader("k", model="claude-sonnet-5-5", client=client).read(receipt, ledger.accounts())
    assert client.calls[1]["fallbacks"] == "default"


def test_to_draft_folds_discount_lines(ledger):
    d = rr.to_draft(amazon_json(total=8127, items=[
        {"account": "消耗品費", "description": "プロテインシェイカー", "amount": 840},
        {"account": "新聞図書費", "description": "統計学の教科書", "amount": 7587},
        {"account": "雑費", "description": "クーポン", "amount": -300},
    ]), ledger.accounts())
    assert [(i.account_id, i.amount) for i in d.items] == [
        (acc(ledger, "supplies").id, 840), (acc(ledger, "books").id, 7287)]
    assert sum(i.amount for i in d.items) == d.total
    assert any("クーポン" in n and "300円" in n for n in d.notes)
    assert not any("ずれ" in n for n in d.notes)


def test_to_draft_discount_larger_than_previous_item(ledger):
    d = rr.to_draft(amazon_json(total=7427, items=[
        {"account": "新聞図書費", "description": "統計学の教科書", "amount": 7587},
        {"account": "消耗品費", "description": "プロテインシェイカー", "amount": 840},
        {"account": "消耗品費", "description": "値引き", "amount": -1000},
    ]), ledger.accounts())
    assert [i.amount for i in d.items] == [7427]  # 値引きで 0円になった品目は消える
    assert all(i.amount > 0 for i in d.items) and sum(i.amount for i in d.items) == 7427
