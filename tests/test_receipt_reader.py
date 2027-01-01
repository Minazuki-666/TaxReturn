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
from taxreturn.core.accounts import Category, Kind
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
    assert kw["model"] == "claude-sonnet-5-6"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    enum = kw["output_config"]["format"]["schema"]["properties"]["items"]["items"]["properties"]["account"]["enum"]
    assert "研究奨励費" in enum and "減価償却費" not in enum
    content = kw["messages"][0]["content"]
    assert content[0]["type"] == "image" and "科目一覧" in content[1]["text"]
    assert kw["fallbacks"] == "default"


@pytest.mark.parametrize("client, msg", [
    (FakeClient(stop_reason="refusal"), "読み取れません"),
    (FakeClient(stop_reason="schema_enforcement_failed"), "決まった形"),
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
    rr.save_config(tmp_path, anthropic_api_key="sk-test", model="claude-sonnet-5-5", local_only=False)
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
    rr.ClaudeReceiptReader("k", model="claude-sonnet-5-6", client=client).read(receipt, ledger.accounts())
    assert client.calls[2]["fallbacks"] == "default"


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


# ------------------------------------------------------------------ 他社の API（OpenAI 互換）
class FakeTransport:
    def __init__(self, status=200, payload=None, error=None):
        self.calls = []
        self.status, self.payload, self.error = status, payload, error

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        if self.error:
            raise self.error
        return self.status, self.payload


def chat_payload(content, finish="stop", refusal=None):
    return {"choices": [{"finish_reason": finish,
                         "message": {"role": "assistant", "content": content, "refusal": refusal}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 150}}


def test_openai_reader_request_and_result(ledger, receipt):
    t = FakeTransport(payload=chat_payload(json.dumps(amazon_json(), ensure_ascii=False)))
    reader = rr.make_reader("openai", "sk-x", transport=t)
    d = reader.read(receipt, ledger.accounts())
    assert d.total == 8427 and len(d.items) == 2
    url, headers, body = t.calls[0]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-x"
    assert body["model"] == "gpt-6.1-terra"
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    user = body["messages"][1]["content"]
    assert user[0]["type"] == "image_url" and user[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "科目一覧" in user[1]["text"] and body["messages"][0]["role"] == "system"
    assert (reader.last_usage.input_tokens, reader.last_usage.output_tokens) == (1200, 150)


def test_gemini_and_custom_urls(ledger, receipt):
    t = FakeTransport(payload=chat_payload("```json\n" + json.dumps(amazon_json()) + "\n```"))
    rr.make_reader("gemini", "AIza", transport=t).read(receipt, ledger.accounts())
    assert t.calls[0][0] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert t.calls[0][2]["model"] == "gemini-flash-latest"
    rr.make_reader("custom", None, "qwen-vl", "http://localhost:11434/v1/", transport=t).read(
        receipt, ledger.accounts())
    assert t.calls[1][0] == "http://localhost:11434/v1/chat/completions"
    assert "Authorization" not in t.calls[1][1]
    with pytest.raises(rr.ReadError, match="URL"):
        rr.make_reader("custom", None, "qwen-vl", "")


def test_pdf_becomes_page_images(qtbot, tmp_path, ledger):
    from PySide6.QtGui import QPageSize, QPainter, QPdfWriter

    pdf = tmp_path / "r.pdf"
    w = QPdfWriter(str(pdf))
    w.setPageSize(QPageSize(QPageSize.A6))
    p = QPainter(w)
    p.drawText(100, 100, "領収書")
    w.newPage()
    p.drawText(100, 100, "2枚目")
    p.end()
    urls = rr.image_urls(pdf)
    assert len(urls) == 2 and all(u.startswith("data:image/jpeg;base64,") for u in urls)


@pytest.mark.parametrize("transport, msg", [
    (FakeTransport(401, {"error": {"message": "bad key"}}), "API キー"),
    (FakeTransport(404, {}), "見つかりません"),
    (FakeTransport(429, {}), "上限"),
    (FakeTransport(400, {"error": {"message": "image input not supported"}}), "image input not supported"),
    (FakeTransport(500, {}), "500"),
    (FakeTransport(error=__import__("urllib").error.URLError("down")), "接続"),
    (FakeTransport(payload=chat_payload(None, refusal="no")), "読み取れません"),
    (FakeTransport(payload=chat_payload("{", finish="length")), "長すぎ"),
    (FakeTransport(payload=chat_payload("not json")), "解釈できません"),
    (FakeTransport(payload={"choices": []}), "解釈できません"),
])
def test_openai_reader_errors(ledger, receipt, transport, msg):
    with pytest.raises(rr.ReadError, match=msg):
        rr.make_reader("openai", "k", transport=transport).read(receipt, ledger.accounts())


def test_provider_config(tmp_path, monkeypatch):
    for env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    rr.save_config(tmp_path, local_only=False)
    rr.save_provider(tmp_path, "gemini", api_key="AIza-1", model="gemini-flash-latest")
    assert rr.provider_id(tmp_path) == "gemini"
    assert rr.provider_settings(tmp_path, "gemini") == {"api_key": "AIza-1"}  # 既定モデルは保存しない
    reader = rr.default_reader(tmp_path)
    assert isinstance(reader, rr.OpenAICompatibleReader) and reader.model == "gemini-flash-latest"
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-env")
    assert rr.api_key(tmp_path) == "AIza-env"
    rr.save_provider(tmp_path, "custom", model="m")  # URL がないと使えない
    assert rr.default_reader(tmp_path) is None


def test_provider_model_choices():
    ids = lambda pid: [m for m, _ in rr.PROVIDERS[pid].models]  # noqa: E731
    assert ids("openai")[:3] == ["latest:terra", "latest:sol", "latest:luna"]
    assert {"gpt-6.1-terra", "gpt-6.2-sol", "gpt-6-luna"} <= set(ids("openai"))
    assert ids("gemini") == ["gemini-flash-latest", "gemini-flash-lite-latest"]
    assert ids("anthropic")[0] == "latest:sonnet" and rr.DEFAULT_MODEL in ids("anthropic")
    assert ids("claude_code")[0] == "" and ids("codex") == [""]
    for p in rr.PROVIDERS.values():
        assert not p.models or p.default_model in ids(p.id)
        for family, fixed in p.fallbacks:
            assert f"latest:{family}" in ids(p.id) and fixed in ids(p.id)


# ------------------------------------------------------------------ 最新モデルの自動選択
@pytest.fixture(autouse=True)
def clear_latest_cache():
    rr._latest_cache.clear()
    yield
    rr._latest_cache.clear()


def test_pick_latest():
    models = [("claude-sonnet-5-5", 100), ("claude-opus-5-5", 120), ("claude-sonnet-6", 200),
              ("claude-haiku-5-5", 300), ("claude-sonnet-5-5-20261001", 150)]
    assert rr.pick_latest(models, "sonnet") == "claude-sonnet-6"
    assert rr.pick_latest(models, "opus") == "claude-opus-5-5"
    assert rr.pick_latest([("gpt-6-luna", 1), ("gpt-6.1-terra", 5), ("gpt-6.2-terra", 9)], "terra") == "gpt-6.2-terra"
    assert rr.pick_latest(models, "fable") is None


def test_resolve_model_uses_cache_and_fallback():
    calls = []

    def fetch():
        calls.append(1)
        return [("claude-sonnet-6", 2), ("claude-sonnet-5-5", 1)]

    assert rr.resolve_model("anthropic", "claude-opus-5-5", fetch) == ("claude-opus-5-5", None)
    assert rr.resolve_model("anthropic", "latest:sonnet", fetch) == ("claude-sonnet-6", None)
    assert rr.resolve_model("anthropic", "latest:sonnet", fetch) == ("claude-sonnet-6", None)
    assert len(calls) == 1  # 2回目は一覧を取り直さない

    def broken():
        raise OSError("offline")

    model, note = rr.resolve_model("openai", "latest:sol", broken)
    assert model == "gpt-6.2-sol" and "調べられなかった" in note
    with pytest.raises(rr.ReadError, match="見つかりません"):
        rr.resolve_model("custom", "latest:foo", broken)


def test_claude_reader_resolves_latest(ledger, receipt):
    client = FakeClient(json.dumps(amazon_json(), ensure_ascii=False))
    client.models = SimpleNamespace(list=lambda limit: [
        SimpleNamespace(id="claude-sonnet-6", created_at=__import__("datetime").datetime(2026, 11, 1)),
        SimpleNamespace(id="claude-sonnet-5-5", created_at=__import__("datetime").datetime(2026, 5, 1)),
    ])
    reader = rr.ClaudeReceiptReader("k", "latest:sonnet", client=client)
    d = reader.read(receipt, ledger.accounts())
    assert client.calls[0]["model"] == "claude-sonnet-6" == reader.used_model
    assert client.calls[0]["fallbacks"] == "default" and d.notes == []


def test_claude_reader_latest_falls_back_with_note(ledger, receipt):
    client = FakeClient(json.dumps(amazon_json(), ensure_ascii=False))  # models.list がない
    d = rr.ClaudeReceiptReader("k", "latest:haiku", client=client).read(receipt, ledger.accounts())
    assert client.calls[0]["model"] == "claude-haiku-5-5"
    assert "fallbacks" not in client.calls[0]
    assert any("claude-haiku-5-5" in n for n in d.notes)


def test_openai_reader_resolves_latest(ledger, receipt):
    t = FakeTransport(payload=chat_payload(json.dumps(amazon_json())))
    reader = rr.make_reader("openai", "sk", transport=t,
                            models_fetcher=lambda: [("gpt-6.1-terra", 1), ("gpt-6.2-terra", 2), ("gpt-7-sol", 3)])
    assert reader.model == "latest:terra"
    reader.read(receipt, ledger.accounts())
    assert t.calls[0][2]["model"] == "gpt-6.2-terra"


# ------------------------------------------------------------------ Claude Code・Codex
class FakeRunner:
    def __init__(self, code=0, out="", err="", write=None):
        self.calls = []
        self.code, self.out, self.err, self.write = code, out, err, write

    def __call__(self, args, stdin, cwd):
        self.calls.append((args, stdin, cwd, sorted(p.name for p in cwd.iterdir())))
        if self.write:
            (cwd / "result.json").write_text(self.write, encoding="utf-8")
        return self.code, self.out, self.err


@pytest.fixture
def fake_which(monkeypatch):
    monkeypatch.setattr(rr.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")


def test_claude_code_reader(ledger, receipt, fake_which):
    out = json.dumps({"type": "result", "is_error": False, "result": "",
                      "structured_output": amazon_json(), "usage": {"input_tokens": 10, "output_tokens": 5}})
    run = FakeRunner(out=out)
    reader = rr.make_reader("claude_code", None, runner=run)
    d = reader.read(receipt, ledger.accounts())
    assert d.total == 8427 and len(d.items) == 2
    args, stdin, cwd, files = run.calls[0]
    assert args[:4] == ["/usr/bin/claude", "-p", "--output-format", "json"]
    schema = json.loads(args[args.index("--json-schema") + 1])
    assert "研究奨励費" in schema["properties"]["items"]["items"]["properties"]["account"]["enum"]
    assert args[args.index("--tools") + 1] == "Read" and "--model" not in args  # 既定（最新）を使う
    # 読めるのは作業フォルダだけ。利用者の設定・MCP サーバーは読み込まない
    assert args[args.index("--allowedTools") + 1] == "Read(./**)"
    assert args[args.index("--setting-sources") + 1] == "" and "--strict-mcp-config" in args
    assert files == ["receipt.png"] and "receipt.png" in stdin and "科目一覧" in stdin
    assert not cwd.exists()  # 一時フォルダは片づける
    rr.make_reader("claude_code", None, "opus", runner=run).read(receipt, ledger.accounts())
    assert run.calls[1][0][-2:] == ["--model", "opus"]


@pytest.mark.parametrize("run, msg", [
    (FakeRunner(code=1, out=json.dumps({"is_error": True, "result": "Not logged in · Please run /login"})), "ログイン"),
    (FakeRunner(out=json.dumps({"is_error": False, "result": "sorry"})), "読み取れません"),
    (FakeRunner(code=2, out="", err="boom"), "boom"),
])
def test_claude_code_errors(ledger, receipt, fake_which, run, msg):
    with pytest.raises(rr.ReadError, match=msg):
        rr.make_reader("claude_code", None, runner=run).read(receipt, ledger.accounts())


def test_cli_missing_command(ledger, receipt, monkeypatch):
    monkeypatch.setattr(rr.shutil, "which", lambda cmd: None)
    with pytest.raises(rr.ReadError, match="claude コマンドが見つかりません"):
        rr.make_reader("claude_code", None).read(receipt, ledger.accounts())
    with pytest.raises(rr.ReadError, match="codex コマンドが見つかりません"):
        rr.make_reader("codex", None).read(receipt, ledger.accounts())


def test_codex_reader(ledger, receipt, fake_which):
    run = FakeRunner(write=json.dumps(amazon_json(), ensure_ascii=False))
    d = rr.make_reader("codex", None, runner=run).read(receipt, ledger.accounts())
    assert d.total == 8427
    args, stdin, cwd, files = run.calls[0]
    assert args[:3] == ["/usr/bin/codex", "exec", "--skip-git-repo-check"]
    assert args[args.index("--sandbox") + 1] == "read-only" and args[-1] == "-"
    assert args[args.index("--image") + 1].endswith("receipt.png")
    assert "--model" not in args and "schema.json" in files and "科目一覧" in stdin
    with pytest.raises(rr.ReadError, match="終了コード 1"):
        rr.make_reader("codex", None, runner=FakeRunner(code=1, err="error: something")).read(
            receipt, ledger.accounts())


def test_codex_pdf_pages_become_images(qtbot, tmp_path, ledger, fake_which):
    from PySide6.QtGui import QPageSize, QPainter, QPdfWriter

    pdf = tmp_path / "r.pdf"
    w = QPdfWriter(str(pdf))
    w.setPageSize(QPageSize(QPageSize.A6))
    p = QPainter(w)
    p.drawText(100, 100, "領収書")
    p.end()
    run = FakeRunner(write=json.dumps(amazon_json()))
    rr.make_reader("codex", None, runner=run).read(pdf, ledger.accounts())
    assert "receipt-p1.jpg" in run.calls[0][3]


def test_cli_providers_need_no_key(tmp_path, monkeypatch):
    for env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    rr.save_config(tmp_path, local_only=False)
    rr.save_provider(tmp_path, "claude_code")
    assert isinstance(rr.default_reader(tmp_path), rr.ClaudeCodeReader)
    rr.save_provider(tmp_path, "codex", model="gpt-6.1-terra")
    reader = rr.default_reader(tmp_path)
    assert isinstance(reader, rr.CodexReader) and reader.model == "gpt-6.1-terra"



# ------------------------------------------------------------------ 外部送信しない設定
@pytest.mark.parametrize("url, local", [
    ("http://localhost:11434/v1", True), ("http://127.0.0.1:1234/v1", True), ("http://[::1]:8080/v1", True),
    ("http://192.168.1.20:11434/v1", True), ("http://10.0.0.5/v1", True), ("http://mybox.local:11434/v1", True),
    ("https://openrouter.ai/api/v1", False), ("https://api.openai.com/v1", False), ("", False), (None, False),
])
def test_is_local_url(url, local):
    assert rr.is_local_url(url) is local


def test_local_only_blocks_cloud_by_default(tmp_path, ledger, receipt, monkeypatch):
    for env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    assert rr.local_only(tmp_path)  # 初期値は「外部に送らない」
    for pid in ("anthropic", "openai", "gemini", "claude_code", "codex"):
        rr.save_provider(tmp_path, pid, api_key="k" if rr.PROVIDERS[pid].needs_key else None)
        reader = rr.default_reader(tmp_path)
        assert isinstance(reader, rr.BlockedReader) and not rr.reader_ready(tmp_path)
        with pytest.raises(rr.ReadError, match="外部に送信しない"):
            reader.read(receipt, ledger.accounts())
    rr.save_provider(tmp_path, "custom", model="qwen-vl", base_url="https://openrouter.ai/api/v1")
    assert isinstance(rr.default_reader(tmp_path), rr.BlockedReader)
    rr.save_provider(tmp_path, "custom", model="qwen-vl", base_url="http://localhost:11434/v1")
    assert isinstance(rr.default_reader(tmp_path), rr.OpenAICompatibleReader) and rr.reader_ready(tmp_path)
    rr.save_config(tmp_path, local_only=False)
    rr.save_provider(tmp_path, "anthropic", api_key="k")
    assert isinstance(rr.default_reader(tmp_path), rr.ClaudeReceiptReader)


# ------------------------------------------------------------------ 安全確認
@pytest.mark.parametrize("url, ok", [
    ("https://api.example.com/v1", True),
    ("http://localhost:11434/v1", True),
    ("http://192.168.1.10:8080/v1", True),
    ("http://api.example.com/v1", False),  # インターネット上の http は暗号化されない
    ("file:///etc/passwd", False),
    ("ftp://example.com", False),
])
def test_check_api_url(url, ok):
    if ok:
        rr.check_api_url(url)
    else:
        with pytest.raises(rr.ReadError):
            rr.check_api_url(url)
        with pytest.raises(rr.ReadError):
            rr.OpenAICompatibleReader("key", "m", url)


def test_windows_batch_rejects_unsafe_account_names(ledger, receipt, monkeypatch):
    """npm 版（claude.cmd）を呼ぶとき、cmd.exe が解釈する記号を含む科目名は渡さない。"""
    monkeypatch.setattr(rr.sys, "platform", "win32")
    monkeypatch.setattr(rr.shutil, "which", lambda cmd: rf"C:\npm\{cmd}.CMD")
    out = json.dumps({"is_error": False, "structured_output": amazon_json(), "usage": {}})
    run = FakeRunner(out=out)
    rr.make_reader("claude_code", None, runner=run).read(receipt, ledger.accounts())
    assert len(run.calls) == 1  # 既定の科目だけなら呼べる（JSON の " は問題にしない）
    ledger.add_account("会費&calc", Category.EXPENSE)
    with pytest.raises(rr.ReadError, match="&"):
        rr.make_reader("claude_code", None, runner=run).read(receipt, ledger.accounts())
    assert len(run.calls) == 1  # コマンドは呼ばれていない


def test_exe_is_not_restricted(ledger, receipt, monkeypatch):
    monkeypatch.setattr(rr.sys, "platform", "win32")
    monkeypatch.setattr(rr.shutil, "which", lambda cmd: rf"C:\bin\{cmd}.exe")
    ledger.add_account("会費&calc", Category.EXPENSE)
    run = FakeRunner(out=json.dumps({"is_error": False, "structured_output": amazon_json(), "usage": {}}))
    rr.make_reader("claude_code", None, runner=run).read(receipt, ledger.accounts())
    assert len(run.calls) == 1
