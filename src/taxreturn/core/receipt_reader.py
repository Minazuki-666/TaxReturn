"""証憑（レシート・領収書の写真や PDF）から取引の下書きを読み取る。

読み取りの仕組みは ReceiptReader（read メソッドを持つもの）として差し替えられる。
既定は Claude API（ClaudeReceiptReader）。読み取った結果はあくまで下書きで、
利用者が入力画面で確認・修正してから保存する。

API キーは環境変数 ANTHROPIC_API_KEY か、データフォルダの config.json に保存した値を使う。
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

from taxreturn.core.accounts import Category, Kind
from taxreturn.core.ledger import Account

DEFAULT_MODEL = "claude-opus-5-5"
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


def api_key(data_dir: Path) -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or load_config(data_dir).get("anthropic_api_key") or None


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

        usable = selectable_accounts(accounts)
        names = [a.name for a in usable]
        account_list = "\n".join(
            f"- {a.name}（{'収入' if a.category is Category.INCOME else '支出'}）" for a in usable
        )
        request = dict(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{
                "role": "user",
                "content": [
                    content_block(path),
                    {"type": "text", "text": f"科目一覧:\n{account_list}\n\nこの証憑を読み取ってください。"},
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


def default_reader(data_dir: Path) -> ReceiptReader | None:
    """設定された読み取りの仕組みを返す。API キーがなければ None。"""
    key = api_key(data_dir)
    if not key:
        return None
    model = load_config(data_dir).get("model") or DEFAULT_MODEL
    return ClaudeReceiptReader(key, model)
