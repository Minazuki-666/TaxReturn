"""証憑（レシート・領収書の写真や PDF）から取引の下書きを読み取る。

読み取りの仕組みは ReceiptReader（read メソッドを持つもの）として差し替えられる。
使える AI の提供元（PROVIDERS）
  anthropic  Claude API（ClaudeReceiptReader、既定）
  openai     OpenAI（OpenAICompatibleReader、Chat Completions）
  gemini     Google Gemini（同上。Gemini の OpenAI 互換エンドポイントを使う）
  custom     その他の OpenAI 互換 API（URL を指定。OpenRouter や手元の Ollama など）
読み取った結果はあくまで下書きで、利用者が入力画面で確認・修正してから保存する。

API キーは提供元ごとの環境変数（ANTHROPIC_API_KEY など）か、データフォルダの config.json に保存した値を使う。
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Protocol

from taxreturn.core.accounts import Category, Kind
from taxreturn.core.ledger import Account

DEFAULT_MODEL = "claude-sonnet-5-5"  # 2026-11 の比較で正答率・速さ・費用の釣り合いが最もよかった
# サーバー側のフォールバック（fallbacks: "default"）を受け付けるモデル
FALLBACK_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-1"})
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".gif": "image/gif", ".webp": "image/webp"}
PDF_TYPE = "application/pdf"
# API に送る画像の目安：長辺 1568px を超えると API 側で縮小されるため、先に縮めて送る量を減らす
MAX_IMAGE_EDGE = 1568
MAX_IMAGE_BYTES = 3_500_000
MAX_PDF_BYTES = 30_000_000


class ReadError(Exception):
    """利用者に見せてよい読み取りエラー。"""


@dataclass(frozen=True)
class ItemDraft:
    account_id: int
    description: str
    amount: int


@dataclass
class ReceiptDraft:
    """読み取り結果（取引の下書き）。"""

    kind: Kind
    tx_date: date | None
    counterparty: str
    total: int
    items: list[ItemDraft]
    notes: list[str] = field(default_factory=list)  # 読み取りで不確かな点など


class ReceiptReader(Protocol):
    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft: ...


# ------------------------------------------------------------------ 設定
def config_path(data_dir: Path) -> Path:
    return Path(data_dir) / "config.json"


def load_config(data_dir: Path) -> dict:
    p = config_path(data_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(data_dir: Path, **values) -> None:
    """設定を保存する。値に None を渡したキーは消す。ファイルは本人だけが読めるようにする。"""
    cfg = load_config(data_dir)
    for k, v in values.items():
        if v is None or v == "":
            cfg.pop(k, None)
        else:
            cfg[k] = v
    p = config_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


@dataclass(frozen=True)
class Provider:
    """読み取りに使える AI の提供元。"""

    id: str
    label: str
    default_model: str
    models: tuple[tuple[str, str], ...]  # (モデル ID, 表示名)。利用者は一覧にないモデル ID も入力できる
    env: str | None = None  # API キーを読む環境変数
    base_url: str | None = None  # OpenAI 互換 API の URL（custom は利用者が入力）
    key_hint: str = ""
    key_page: str = ""  # API キーを発行するページ


PROVIDERS: dict[str, Provider] = {p.id: p for p in (
    Provider("anthropic", "Anthropic（Claude）", DEFAULT_MODEL, (
        ("claude-sonnet-5-5", "Claude Sonnet 5.5（精度・速さ・費用のバランス）"),
        ("claude-opus-5-5", "Claude Opus 5.5（最上位）"),
        ("claude-haiku-5-5", "Claude Haiku 5.5（最も安い）"),
    ), env="ANTHROPIC_API_KEY", key_hint="sk-ant-…", key_page="https://console.anthropic.com"),
    # OpenAI のモデル ID は https://developers.openai.com/api/docs/models の各モデルのページによる
    Provider("openai", "OpenAI（ChatGPT）", "gpt-6.1-terra", (
        ("gpt-6.1-terra", "Terra（GPT-6.1 Terra・バランス）"),
        ("gpt-6.1-sol", "Sol（GPT-6.1 Sol・最上位）"),
        ("gpt-6-luna", "Luna（GPT-6 Luna・速くて安い）"),
    ), env="OPENAI_API_KEY", base_url="https://api.openai.com/v1", key_hint="sk-…",
        key_page="https://platform.openai.com/api-keys"),
    # -latest は Google が常に最新版へ切り替える別名（https://ai.google.dev/gemini-api/docs/models）
    Provider("gemini", "Google（Gemini）", "gemini-flash-latest", (
        ("gemini-flash-latest", "Gemini Flash（最新版）"),
        ("gemini-flash-lite-latest", "Gemini Flash-Lite（最新版・安い）"),
    ), env="GEMINI_API_KEY", base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        key_hint="AIza…", key_page="https://aistudio.google.com/apikey"),
    Provider("custom", "その他（OpenAI 互換 API）", "", (), key_hint="不要な場合は空欄"),
)}
DEFAULT_PROVIDER = "anthropic"


def provider_id(data_dir: Path) -> str:
    pid = load_config(data_dir).get("provider")
    return pid if pid in PROVIDERS else DEFAULT_PROVIDER


def provider_settings(data_dir: Path, pid: str) -> dict:
    """提供元ごとに保存した設定（api_key, model, base_url）。古い形式（Anthropic のみ）も読む。"""
    cfg = load_config(data_dir)
    s = dict((cfg.get("providers") or {}).get(pid) or {})
    if pid == "anthropic":
        s.setdefault("api_key", cfg.get("anthropic_api_key"))
        s.setdefault("model", cfg.get("model"))
    return {k: v for k, v in s.items() if v}


def save_provider(data_dir: Path, pid: str, *, api_key: str | None = None, model: str | None = None,
                  base_url: str | None = None, select: bool = True) -> None:
    """提供元の設定を保存する（空の値は消す）。select なら読み取りにこの提供元を使う。"""
    if pid not in PROVIDERS:
        raise ValueError(pid)
    cfg = load_config(data_dir)
    providers = dict(cfg.get("providers") or {})
    s = {"api_key": api_key, "model": model, "base_url": base_url}
    if pid == "anthropic":  # 古い形式から移す
        cfg.pop("anthropic_api_key", None)
        cfg.pop("model", None)
    s = {k: v.strip() for k, v in s.items() if v and v.strip()}
    if s.get("model") == PROVIDERS[pid].default_model:
        s.pop("model")
    if s:
        providers[pid] = s
    else:
        providers.pop(pid, None)
    save_config(data_dir, providers=providers or None, provider=pid if select else cfg.get("provider"),
                anthropic_api_key=None, model=None)


def env_key(pid: str) -> str | None:
    env = PROVIDERS[pid].env
    return os.environ.get(env) or None if env else None


def api_key(data_dir: Path, pid: str | None = None) -> str | None:
    """API キー。環境変数があればそちらを優先する。"""
    pid = pid or provider_id(data_dir)
    return env_key(pid) or provider_settings(data_dir, pid).get("api_key") or None


# ------------------------------------------------------------------ 入力ファイル
def _shrink_image(path: Path) -> tuple[bytes, str]:
    """大きな写真は長辺 MAX_IMAGE_EDGE px の JPEG に縮める（HEIC など API が受け付けない形式も変換）。"""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage

    img = QImage(str(path))
    if img.isNull():
        raise ReadError(f"画像を開けませんでした（{path.suffix}）。JPEG・PNG・PDF のいずれかにしてください。")
    if max(img.width(), img.height()) > MAX_IMAGE_EDGE:
        img = img.scaled(MAX_IMAGE_EDGE, MAX_IMAGE_EDGE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPEG", 90)
    return bytes(data), "image/jpeg"


def content_block(path: Path) -> dict:
    """証憑ファイルを API に送るブロックにする。"""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        raw = path.read_bytes()
        if len(raw) > MAX_PDF_BYTES:
            raise ReadError("PDF が大きすぎます（30MB まで）。")
        return {"type": "document",
                "source": {"type": "base64", "media_type": PDF_TYPE,
                           "data": base64.standard_b64encode(raw).decode("ascii")}}
    raw, media = path.read_bytes(), IMAGE_TYPES.get(suffix)
    if media is None or len(raw) > MAX_IMAGE_BYTES:
        raw, media = _shrink_image(path)
    else:
        # 寸法が大きいだけの画像も縮める（送る量と時間を減らす）
        from PySide6.QtGui import QImageReader

        size = QImageReader(str(path)).size()
        if size.isValid() and max(size.width(), size.height()) > MAX_IMAGE_EDGE:
            raw, media = _shrink_image(path)
    return {"type": "image",
            "source": {"type": "base64", "media_type": media,
                       "data": base64.standard_b64encode(raw).decode("ascii")}}


MAX_PDF_PAGES = 3


def _pdf_page_images(path: Path) -> list[bytes]:
    """PDF の先頭ページ（最大 MAX_PDF_PAGES 枚）を JPEG にする。PDF を直接受け付けない API 向け。"""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
    from PySide6.QtPdf import QPdfDocument

    doc = QPdfDocument()
    if doc.load(str(path)) != QPdfDocument.Error.None_ or doc.pageCount() == 0:
        raise ReadError("PDF を開けませんでした。")
    out = []
    for i in range(min(doc.pageCount(), MAX_PDF_PAGES)):
        pt = doc.pagePointSize(i)
        scale = MAX_IMAGE_EDGE / max(pt.width(), pt.height(), 1)
        img = doc.render(i, QSize(max(1, round(pt.width() * scale)), max(1, round(pt.height() * scale))))
        if img.isNull():
            raise ReadError("PDF を画像にできませんでした。")
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.WriteOnly)
        img.convertToFormat(img.Format.Format_RGB32).save(buf, "JPEG", 90)
        out.append(bytes(data))
    doc.close()
    return out


def image_urls(path: Path) -> list[str]:
    """証憑を data URL の画像にする（OpenAI 互換 API 用。PDF はページごとの画像にする）。"""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        if path.stat().st_size > MAX_PDF_BYTES:
            raise ReadError("PDF が大きすぎます（30MB まで）。")
        pages = _pdf_page_images(path)
        return [f"data:image/jpeg;base64,{base64.standard_b64encode(b).decode('ascii')}" for b in pages]
    src = content_block(path)["source"]
    return [f"data:{src['media_type']};base64,{src['data']}"]


# ------------------------------------------------------------------ 指示と出力形式
SYSTEM_PROMPT = """\
あなたは日本の確定申告（白色申告）のための帳簿づけを手伝います。
渡されたレシート・領収書・請求書・支払通知書の画像または PDF を読み、帳簿に登録する取引の下書きを作ってください。

- kind: 利用者が支払ったものは "expense"、利用者が受け取ったお金の通知（研究奨励費の支払通知書、報酬の支払明細など）は "income"。
- date: 取引日（支払日・発行日）を YYYY-MM-DD で。和暦は西暦に直す。読めなければ空文字。
- counterparty: 取引先（店名・会社名・大学名など）。支店名は省いてよい。
- total: 証憑の合計金額（税込、円、整数）。ポイント値引き・クーポンを引いた後の実際の支払額。
- items: 明細。品目ごとに科目と摘要（品名）と金額（税込、円、整数）を入れる。
  - 金額の合計は必ず total と一致させる。値引き・送料・税の行は、関係する品目に含めるか独立した行にして合計を合わせる。
  - 品目が多い（6行以上）か科目がすべて同じなら、まとめて1行にしてよい。
  - account は与えられた科目一覧から最も合うものを選ぶ。判断できなければ「雑費」（収入なら「その他の収入」）。
  - 10万円以上の備品（パソコンなど）は「固定資産の購入」。
  - 研究者の場合の目安：書籍・論文の購入は「新聞図書費」、学会の参加費・年会費は「学会・研修費」、授業料は「授業料」、
    研究奨励費の支払通知は「研究奨励費」。
- notes: 読み取りに自信がない点、合計を合わせるために調整した点があれば日本語で短く。なければ空の配列。
- 写っていない情報を推測で埋めないこと。"""


def output_schema(account_names: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["expense", "income"]},
            "date": {"type": "string"},
            "counterparty": {"type": "string"},
            "total": {"type": "integer"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "account": {"type": "string", "enum": account_names},
                        "description": {"type": "string"},
                        "amount": {"type": "integer"},
                    },
                    "required": ["account", "description", "amount"],
                    "additionalProperties": False,
                },
            },
            "notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["kind", "date", "counterparty", "total", "items", "notes"],
        "additionalProperties": False,
    }


def selectable_accounts(accounts: list[Account]) -> list[Account]:
    """読み取りで選んでよい科目（自動計算の減価償却費は除く）。"""
    return [a for a in accounts if not a.auto_only]


def to_draft(data: dict, accounts: list[Account]) -> ReceiptDraft:
    """モデルの出力（JSON）を下書きにする。科目名は ID に直し、合計のずれは注記する。"""
    kind = Kind.INCOME if data.get("kind") == "income" else Kind.EXPENSE
    usable = [a for a in selectable_accounts(accounts) if kind.allows(a.category)]
    by_name = {a.name: a for a in usable}
    fallback_code = "other_income" if kind is Kind.INCOME else "misc"
    fallback = next((a for a in usable if a.code == fallback_code), usable[0] if usable else None)
    if fallback is None:
        raise ReadError("選べる科目がありません。")
    notes = [str(n) for n in data.get("notes") or [] if str(n).strip()]

    items: list[ItemDraft] = []
    discounts: list[tuple[int, str, int]] = []  # (直前の品目の位置, 摘要, 値引き額)
    for it in data.get("items") or []:
        amount = int(it.get("amount") or 0)
        desc = str(it.get("description", "")).strip()
        if amount < 0:  # 値引き・クーポンの行。明細は正の金額しか持てないので品目から引く
            discounts.append((len(items) - 1, desc, -amount))
            continue
        if amount == 0:
            continue
        a = by_name.get(it.get("account", ""))
        if a is None:
            notes.append(f"科目「{it.get('account', '')}」は{kind.label}に使えないため「{fallback.name}」にしました。")
            a = fallback
        items.append(ItemDraft(a.id, desc, amount))
    for pos, desc, off in discounts:
        label = f"「{desc}」" if desc else "値引き"
        left = off
        # 直前の品目から引き、足りなければ金額の大きい品目から順に引く
        order = ([pos] if 0 <= pos < len(items) else []) + sorted(
            (i for i in range(len(items)) if i != pos), key=lambda i: -items[i].amount)
        for i in order:
            take = min(left, items[i].amount)
            if take > 0:
                items[i] = ItemDraft(items[i].account_id, items[i].description, items[i].amount - take)
                left -= take
            if not left:
                break
        if left < off:
            notes.append(f"{label}（{off:,}円）を品目の金額から差し引きました。")
    items = [i for i in items if i.amount > 0]

    total = max(int(data.get("total") or 0), 0)
    if not items and total:
        items = [ItemDraft(fallback.id, "", total)]
    if not total:
        total = sum(i.amount for i in items)
    diff = total - sum(i.amount for i in items)
    if diff:
        notes.append(f"明細の合計が証憑の合計と {abs(diff):,}円 ずれています。明細を確認してください。")

    tx_date = None
    raw_date = str(data.get("date") or "").strip()
    if raw_date:
        try:
            tx_date = date.fromisoformat(raw_date)
        except ValueError:
            notes.append(f"日付「{raw_date}」を読み取れませんでした。")
    return ReceiptDraft(kind, tx_date, str(data.get("counterparty", "")).strip(), total, items, notes)


def _account_prompt(accounts: list[Account]) -> tuple[list[str], str]:
    usable = selectable_accounts(accounts)
    lines = "\n".join(f"- {a.name}（{'収入' if a.category is Category.INCOME else '支出'}）" for a in usable)
    return [a.name for a in usable], lines


USER_TEXT = "科目一覧:\n{accounts}\n\nこの証憑を読み取ってください。"


# ------------------------------------------------------------------ Claude API
class ClaudeReceiptReader:
    """Claude API で証憑を読む。出力は JSON スキーマで固定する（構造化出力）。"""

    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, timeout=120.0, max_retries=2)
        self.client = client
        self.model = model
        self.last_usage = None

    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft:
        import anthropic

        names, account_list = _account_prompt(accounts)
        request = dict(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{
                "role": "user",
                "content": [
                    content_block(path),
                    {"type": "text", "text": USER_TEXT.format(accounts=account_list)},
                ],
            }],
            output_config={"format": {"type": "json_schema", "schema": output_schema(names)}},
        )
        try:
            if self.model in FALLBACK_MODELS:
                # 安全上の理由で断られた場合は、サーバー側で別のモデルに切り替えて続ける
                response = self.client.beta.messages.create(
                    **request, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            else:
                # Haiku などサーバー側のフォールバックがないモデルは通常の呼び出し
                response = self.client.messages.create(**request)
        except anthropic.AuthenticationError as e:
            raise ReadError("API キーが正しくありません。設定を確認してください。") from e
        except anthropic.PermissionDeniedError as e:
            raise ReadError("この API キーではこのモデルを使えません。") from e
        except anthropic.RateLimitError as e:
            raise ReadError("API の利用上限に達しました。しばらく待ってからやり直してください。") from e
        except anthropic.BadRequestError as e:
            raise ReadError(f"ファイルを読み取れませんでした（{e.message}）。") from e
        except anthropic.APIStatusError as e:
            raise ReadError(f"API でエラーが起きました（{e.status_code}）。時間をおいてやり直してください。") from e
        except anthropic.APIConnectionError as e:
            raise ReadError("API に接続できませんでした。インターネット接続を確認してください。") from e

        if response.stop_reason == "refusal":
            raise ReadError("この証憑は読み取れませんでした。手で入力してください。")
        if response.stop_reason == "max_tokens":
            raise ReadError("読み取り結果が長すぎて途中で切れました。明細の少ない証憑で試してください。")
        self.last_usage = getattr(response, "usage", None)  # 評価用：使ったトークン数
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。") from e
        return to_draft(data, accounts)


# ------------------------------------------------------------------ OpenAI 互換 API
# (url, headers, body) を受けて (HTTP ステータス, 応答の JSON) を返す関数。テストでは偽物に差し替える
Transport = Callable[[str, dict, dict], tuple[int, dict]]


def _ssl_context():
    """OS の証明書ストアを使う SSL コンテキスト（配布用アプリの Mac では Python 既定の証明書が空のため）。"""
    import ssl

    try:
        import truststore
    except ImportError:
        return ssl.create_default_context()
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _urllib_transport(url: str, headers: dict, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180, context=_ssl_context()) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8"))
        except ValueError:
            payload = {}
        return e.code, payload if isinstance(payload, dict) else {}


def _error_message(payload: dict) -> str:
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, list) and err:
        err = err[0].get("error", err[0]) if isinstance(err[0], dict) else err[0]
    if isinstance(err, dict):
        return str(err.get("message") or "")
    return str(err or "")


class OpenAICompatibleReader:
    """OpenAI の Chat Completions 形式の API で証憑を読む（OpenAI・Gemini・その他の互換 API）。

    出力は response_format の JSON スキーマ（strict）で固定する。PDF はページごとの画像にして送る。
    """

    def __init__(self, api_key: str | None, model: str, base_url: str, transport: Transport | None = None):
        if not model:
            raise ReadError("モデルが設定されていません。「設定」でモデル名を入力してください。")
        if not base_url:
            raise ReadError("API の URL が設定されていません。「設定」で入力してください。")
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.transport = transport or _urllib_transport
        self.last_usage = None

    def request_body(self, path: Path, accounts: list[Account]) -> dict:
        names, account_list = _account_prompt(accounts)
        content = [{"type": "image_url", "image_url": {"url": u}} for u in image_urls(path)]
        content.append({"type": "text", "text": USER_TEXT.format(accounts=account_list)})
        return {
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "receipt", "strict": True, "schema": output_schema(names)}},
        }

    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft:
        body = self.request_body(path, accounts)
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            status, payload = self.transport(f"{self.base_url}/chat/completions", headers, body)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ReadError("API に接続できませんでした。インターネット接続と URL を確認してください。") from e
        if status != 200:
            detail = _error_message(payload)
            if status == 401:
                raise ReadError("API キーが正しくありません。設定を確認してください。")
            if status == 403:
                raise ReadError(f"この API キーではこのモデルを使えません。{detail}".strip())
            if status == 404:
                raise ReadError(f"モデル「{self.model}」または API の URL が見つかりません。設定を確認してください。")
            if status == 429:
                raise ReadError("API の利用上限に達しました。しばらく待ってからやり直してください。")
            if status == 400:
                raise ReadError(f"読み取れませんでした（{detail or 'リクエストが受け付けられませんでした'}）。"
                                "このモデルが画像や JSON 形式の出力に対応しているか確認してください。")
            raise ReadError(f"API でエラーが起きました（{status}）。時間をおいてやり直してください。")

        try:
            choice = payload["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。") from e
        if message.get("refusal"):
            raise ReadError("この証憑は読み取れませんでした。手で入力してください。")
        if choice.get("finish_reason") == "length":
            raise ReadError("読み取り結果が長すぎて途中で切れました。明細の少ない証憑で試してください。")
        usage = payload.get("usage") or {}
        self.last_usage = SimpleNamespace(input_tokens=usage.get("prompt_tokens", 0),
                                          output_tokens=usage.get("completion_tokens", 0))
        text = message.get("content") or ""
        if isinstance(text, list):  # 一部の互換 API は content を部品の配列で返す
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
        text = text.strip()
        if text.startswith("```"):  # JSON をコードブロックで囲んで返すモデルへの備え
            text = text.strip("`").removeprefix("json").strip()
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。") from e
        return to_draft(data, accounts)


def make_reader(pid: str, key: str | None, model: str | None = None, base_url: str | None = None,
                **kw) -> ReceiptReader:
    """提供元・キー・モデルから読み取りの仕組みを作る。"""
    p = PROVIDERS[pid]
    model = model or p.default_model
    if pid == "anthropic":
        return ClaudeReceiptReader(key or "", model, **kw)
    return OpenAICompatibleReader(key, model, base_url or p.base_url or "", **kw)


def default_reader(data_dir: Path) -> ReceiptReader | None:
    """設定された読み取りの仕組みを返す。必要な設定（API キーなど）がなければ None。"""
    pid = provider_id(data_dir)
    s = provider_settings(data_dir, pid)
    key = api_key(data_dir, pid)
    if pid == "custom":
        if not (s.get("base_url") and s.get("model")):
            return None
    elif not key:
        return None
    return make_reader(pid, key, s.get("model"), s.get("base_url"))
