"""証憑（レシート・領収書の写真や PDF）から取引の下書きを読み取る。

読み取りの仕組みは ReceiptReader（read メソッドを持つもの）として差し替えられる。
使える AI の提供元（PROVIDERS）
  anthropic  Claude API（ClaudeReceiptReader、既定）
  openai     OpenAI（OpenAICompatibleReader、Chat Completions）
  gemini     Google Gemini（同上。Gemini の OpenAI 互換エンドポイントを使う）
  custom     その他の OpenAI 互換 API（URL を指定。OpenRouter や手元の Ollama など）
  claude_code  手元の Claude Code（claude コマンド）。Claude のサブスクリプションのログインで読む
  codex        手元の Codex CLI（codex コマンド）。ChatGPT のログインで読む
モデルに「latest:<系統>」を指定すると、読み取りのたびに API のモデル一覧から最新版を選ぶ。
読み取った結果はあくまで下書きで、利用者が入力画面で確認・修正してから保存する。

API キーは提供元ごとの環境変数（ANTHROPIC_API_KEY など）か、OS の資格情報ストア（keystore）に保存した値を使う。
資格情報ストアが使えない環境では、データフォルダの config.json に保存する。
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Protocol

from taxreturn.core import keystore
from taxreturn.core.accounts import Category, Kind
from taxreturn.core.models import Account

# 2026-11 の比較で正答率・速さ・費用の釣り合いが最もよかった Sonnet の系統。最新版を選べなかったときにも使う
# （2027-01 に同じ料金の Sonnet 5.6 へ更新。https://platform.claude.com/docs/en/about-claude/pricing ）
DEFAULT_MODEL = "claude-sonnet-5-6"
LATEST = "latest:"  # 「latest:sonnet」のように書くと、その系統の最新版を自動で選ぶ
# サーバー側のフォールバック（fallbacks: "default"）を受け付けるモデル
FALLBACK_MODELS = frozenset({"claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5",
                             "claude-fable-5-2", "claude-fable-5-1"})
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
    salary: bool = False  # 給与の源泉徴収票・給与明細らしい（帳簿ではなく源泉徴収票として入れるもの）


@dataclass
class SlipDraft:
    """給与所得の源泉徴収票の読み取り結果（下書き）。"""

    year: int | None  # 年分（令和8年分なら 2026）
    payer: str  # 支払者の氏名又は名称
    payer_ref: str  # 支払者の法人番号又は所在地
    payment: int  # 支払金額
    withholding: int  # 源泉徴収税額
    social_insurance: int  # 社会保険料等の金額
    notes: list[str] = field(default_factory=list)


class ReceiptReader(Protocol):
    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft: ...

    def read_slip(self, path: Path) -> SlipDraft: ...


@dataclass(frozen=True)
class Task:
    """AI への依頼1種類：指示・ファイルに添える文・出力の JSON スキーマ。"""

    name: str
    system: str
    text: str
    schema: dict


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
    command: str | None = None  # 手元のコマンドで読む提供元（Claude Code・Codex）のコマンド名
    fallbacks: tuple[tuple[str, str], ...] = ()  # latest:<系統> で一覧を取れなかったときに使うモデル

    @property
    def is_cli(self) -> bool:
        return self.command is not None

    @property
    def needs_key(self) -> bool:
        return not self.is_cli and self.id != "custom"


PROVIDERS: dict[str, Provider] = {p.id: p for p in (
    Provider("anthropic", "Anthropic（Claude API）", "latest:sonnet", (
        ("latest:sonnet", "Sonnet の最新版（自動）"),
        ("latest:opus", "Opus の最新版（自動）"),
        ("latest:haiku", "Haiku の最新版（自動）"),
        ("claude-sonnet-5-6", "Claude Sonnet 5.6（固定）"),
        ("claude-opus-5-6", "Claude Opus 5.6（固定）"),
        ("claude-haiku-5-5", "Claude Haiku 5.5（固定）"),
    ), env="ANTHROPIC_API_KEY", key_hint="sk-ant-…", key_page="https://console.anthropic.com",
        fallbacks=(("sonnet", "claude-sonnet-5-6"), ("opus", "claude-opus-5-6"), ("haiku", "claude-haiku-5-5"))),
    # OpenAI のモデル ID は https://developers.openai.com/api/docs/models の各モデルのページによる
    Provider("openai", "OpenAI（API）", "latest:terra", (
        ("latest:terra", "Terra の最新版（自動・バランス）"),
        ("latest:sol", "Sol の最新版（自動・最上位）"),
        ("latest:luna", "Luna の最新版（自動・速くて安い）"),
        ("gpt-6.1-terra", "GPT-6.1 Terra（固定）"),
        ("gpt-6.2-sol", "GPT-6.2 Sol（固定）"),
        ("gpt-6-luna", "GPT-6 Luna（固定）"),
    ), env="OPENAI_API_KEY", base_url="https://api.openai.com/v1", key_hint="sk-…",
        key_page="https://platform.openai.com/api-keys",
        fallbacks=(("terra", "gpt-6.1-terra"), ("sol", "gpt-6.2-sol"), ("luna", "gpt-6-luna"))),
    # -latest は Google が常に最新版へ切り替える別名（https://ai.google.dev/gemini-api/docs/models）
    Provider("gemini", "Google（Gemini）", "gemini-flash-latest", (
        ("gemini-flash-latest", "Gemini Flash（最新版）"),
        ("gemini-flash-lite-latest", "Gemini Flash-Lite（最新版・安い）"),
    ), env="GEMINI_API_KEY", base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        key_hint="AIza…", key_page="https://aistudio.google.com/apikey"),
    Provider("custom", "その他（OpenAI 互換 API）", "", (), key_hint="不要な場合は空欄"),
    # 手元のコマンド。モデルを指定しなければ、各コマンドの既定（その時点の最新）を使う
    Provider("claude_code", "Claude Code（Claude のサブスクリプション）", "", (
        ("", "自動（Claude Code の既定）"),
        ("sonnet", "Sonnet の最新版"),
        ("opus", "Opus の最新版"),
        ("haiku", "Haiku の最新版"),
    ), command="claude", key_page="https://code.claude.com/docs/en/setup"),
    Provider("codex", "Codex（ChatGPT のサブスクリプション）", "", (
        ("", "自動（Codex の既定）"),
    ), command="codex", key_page="https://developers.openai.com/codex/cli"),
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
    stored = keystore.get_key(pid)  # OS の資格情報ストアにあればそちらを使う
    if stored:
        s["api_key"] = stored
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
    # API キーは OS の資格情報ストアに入れ、config.json には書かない（使えない環境だけ config.json）
    if keystore.set_key(pid, s.get("api_key")):
        s.pop("api_key", None)
    if s:
        providers[pid] = s
    else:
        providers.pop(pid, None)
    save_config(data_dir, providers=providers or None, provider=pid if select else cfg.get("provider"),
                anthropic_api_key=None, model=None)


def migrate_keys(data_dir: Path) -> int:
    """config.json に平文で残っている API キーを OS の資格情報ストアに移す。移した数を返す。"""
    if not keystore.available():
        return 0
    cfg = load_config(data_dir)
    providers = {k: dict(v) for k, v in (cfg.get("providers") or {}).items() if isinstance(v, dict)}
    legacy = cfg.get("anthropic_api_key")  # 古い形式（Anthropic のみ）
    if legacy and not providers.get("anthropic", {}).get("api_key"):
        providers.setdefault("anthropic", {})["api_key"] = legacy
    moved = []
    for pid, s in providers.items():
        if pid in PROVIDERS and s.get("api_key") and keystore.set_key(pid, s["api_key"]):
            s.pop("api_key")
            moved.append(pid)
    if moved:
        providers = {k: v for k, v in providers.items() if v}
        save_config(data_dir, providers=providers or None,
                    anthropic_api_key=None if "anthropic" in moved else legacy)
    return len(moved)


def env_key(pid: str) -> str | None:
    env = PROVIDERS[pid].env
    return os.environ.get(env) or None if env else None


def api_key(data_dir: Path, pid: str | None = None) -> str | None:
    """API キー。環境変数があればそちらを優先する。"""
    pid = pid or provider_id(data_dir)
    return env_key(pid) or provider_settings(data_dir, pid).get("api_key") or None


# ------------------------------------------------------------------ 最新モデルの自動選択
_latest_cache: dict[tuple[str, str], str] = {}


def latest_family(model: str | None) -> str | None:
    return model[len(LATEST):] if model and model.startswith(LATEST) else None


def pick_latest(models: list[tuple[str, float]], family: str) -> str | None:
    """(モデル ID, 公開日時) の一覧から、系統名を含む最新のモデルを選ぶ。

    日付つきの版（…-20261001 など）と別名が並ぶときは、公開日時が新しいほうを選ぶ。
    """
    cands = [(created, mid) for mid, created in models if family in mid.lower().split("-")
             or f"-{family}" in mid.lower()]
    return max(cands)[1] if cands else None


def resolve_model(pid: str, model: str, fetch: Callable[[], list[tuple[str, float]]],
                  cache_key: str = "") -> tuple[str, str | None]:
    """latest:<系統> を実際のモデル ID にする。返り値は (モデル ID, 利用者への注記)。"""
    family = latest_family(model)
    if family is None:
        return model, None
    key = (pid + cache_key, family)
    if key in _latest_cache:
        return _latest_cache[key], None
    fallback = dict(PROVIDERS[pid].fallbacks).get(family)
    try:
        found = pick_latest(fetch(), family)
    except Exception:  # noqa: BLE001  一覧が取れなくても読み取りは続ける
        found = None
    if found:
        _latest_cache[key] = found
        return found, None
    if fallback:
        return fallback, f"最新のモデルを調べられなかったため {fallback} を使いました。"
    raise ReadError(f"「{family}」の最新モデルが見つかりませんでした。設定でモデルを選び直してください。")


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
- salary: 給与所得の源泉徴収票や給与明細（TA・RA・アルバイトなどの給与）なら true、それ以外は false。
  給与は帳簿ではなく源泉徴収票として別に入力するため。true でもほかの項目はできるだけ埋める。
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
            "salary": {"type": "boolean"},
            "notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["kind", "date", "counterparty", "total", "items", "salary", "notes"],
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
    return ReceiptDraft(kind, tx_date, str(data.get("counterparty", "")).strip(), total, items, notes,
                        salary=data.get("salary") is True)


def _account_prompt(accounts: list[Account]) -> tuple[list[str], str]:
    usable = selectable_accounts(accounts)
    lines = "\n".join(f"- {a.name}（{'収入' if a.category is Category.INCOME else '支出'}）" for a in usable)
    return [a.name for a in usable], lines


USER_TEXT = "科目一覧:\n{accounts}\n\nこの証憑を読み取ってください。"


def receipt_task(accounts: list[Account]) -> Task:
    names, account_list = _account_prompt(accounts)
    return Task("receipt", SYSTEM_PROMPT, USER_TEXT.format(accounts=account_list), output_schema(names))


# ------------------------------------------------------------------ 源泉徴収票
SLIP_PROMPT = """\
あなたは日本の確定申告の準備を手伝います。
渡された「給与所得の源泉徴収票」の画像または PDF を読み、次の欄の値をそのまま写してください。

- year: 何年分の源泉徴収票か（西暦の整数。「令和8年分」なら 2026）。読めなければ 0。
- payer: 「支払者」欄の「氏名又は名称」（例：国立大学法人北海道大学）。
- payer_ref: 支払者の「個人番号又は法人番号」欄の法人番号（13桁の数字）。法人番号が書かれていなければ、
  支払者の「住所（居所）又は所在地」。どちらもなければ空文字。個人番号（12桁）は写さないこと。
- payment: 「支払金額」（円、整数）。
- withholding: 「源泉徴収税額」（円、整数）。空欄なら 0。
- social_insurance: 「社会保険料等の金額」（円、整数）。空欄なら 0。
- notes: 読み取りに自信がない点、源泉徴収票ではなさそうな場合などを日本語で短く。なければ空の配列。
- 金額欄は「内」書きの小さな数字ではなく、欄の主な金額を読むこと。
- 写っていない情報を推測で埋めないこと。"""

SLIP_SCHEMA = {
    "type": "object",
    "properties": {
        "year": {"type": "integer"},
        "payer": {"type": "string"},
        "payer_ref": {"type": "string"},
        "payment": {"type": "integer"},
        "withholding": {"type": "integer"},
        "social_insurance": {"type": "integer"},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["year", "payer", "payer_ref", "payment", "withholding", "social_insurance", "notes"],
    "additionalProperties": False,
}

SLIP_TASK = Task("salary_slip", SLIP_PROMPT, "この源泉徴収票を読み取ってください。", SLIP_SCHEMA)


def to_slip_draft(data: dict) -> SlipDraft:
    """モデルの出力（JSON）を源泉徴収票の下書きにする。"""
    notes = [str(n) for n in data.get("notes") or [] if str(n).strip()]

    def money(key: str) -> int:
        try:
            return max(int(data.get(key) or 0), 0)
        except (TypeError, ValueError):
            notes.append(f"{key} を数値として読み取れませんでした。")
            return 0

    try:
        year = int(data.get("year") or 0)
    except (TypeError, ValueError):
        year = 0
    ref = str(data.get("payer_ref") or "").strip()
    digits = ref.replace("-", "").replace(" ", "")
    if digits.isdigit() and len(digits) == 12:  # 個人番号は保存しない
        notes.append("支払者の番号が12桁（個人番号）だったため入れていません。所在地を入力してください。")
        ref = ""
    d = SlipDraft(year if 1989 <= year <= 2100 else None, str(data.get("payer") or "").strip(), ref,
                  money("payment"), money("withholding"), money("social_insurance"), notes)
    if not d.payment:
        d.notes.append("支払金額を読み取れませんでした。")
    if d.withholding > d.payment or d.social_insurance > d.payment:
        d.notes.append("源泉徴収税額か社会保険料等の金額が支払金額より大きくなっています。確認してください。")
    return d


# ------------------------------------------------------------------ Claude API
class ClaudeReceiptReader:
    """Claude API で証憑を読む。出力は JSON スキーマで固定する（構造化出力）。"""

    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, timeout=120.0, max_retries=2)
        self.client = client
        self.model = model
        self.used_model: str | None = None  # 実際に使ったモデル（latest: を解決した後）
        self.last_usage = None

    def _list_models(self) -> list[tuple[str, float]]:
        out = []
        for m in self.client.models.list(limit=100):
            created = getattr(m, "created_at", None)
            out.append((m.id, created.timestamp() if hasattr(created, "timestamp") else 0.0))
        return out

    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft:
        data, note = self.ask(path, receipt_task(accounts))
        draft = to_draft(data, accounts)
        if note:
            draft.notes.append(note)
        return draft

    def read_slip(self, path: Path) -> SlipDraft:
        data, note = self.ask(path, SLIP_TASK)
        draft = to_slip_draft(data)
        if note:
            draft.notes.append(note)
        return draft

    def ask(self, path: Path, task: Task) -> tuple[dict, str | None]:
        """ファイルと依頼を送り、(出力の JSON, 利用者への注記) を返す。"""
        import anthropic

        model, note = resolve_model("anthropic", self.model, self._list_models)
        self.used_model = model
        request = dict(
            model=model,
            max_tokens=16000,
            system=task.system,
            messages=[{
                "role": "user",
                "content": [
                    content_block(path),
                    {"type": "text", "text": task.text},
                ],
            }],
            output_config={"format": {"type": "json_schema", "schema": task.schema}},
        )
        try:
            if model in FALLBACK_MODELS or latest_family(self.model) in ("sonnet", "opus"):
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
        if response.stop_reason == "schema_enforcement_failed":
            # Sonnet 5.6・Opus 5.6 以降は、出力が JSON スキーマに合わなかったときにこの理由で止まる（やり直せば通ることがある）
            raise ReadError("読み取り結果が決まった形になりませんでした。もう一度試してください。")
        if response.stop_reason == "max_tokens":
            raise ReadError("読み取り結果が長すぎて途中で切れました。明細の少ない証憑で試してください。")
        self.last_usage = getattr(response, "usage", None)  # 評価用：使ったトークン数
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。") from e
        if not isinstance(data, dict):
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。")
        return data, note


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

    def __init__(self, api_key: str | None, model: str, base_url: str, transport: Transport | None = None,
                 pid: str = "custom", models_fetcher: Callable[[], list[tuple[str, float]]] | None = None):
        if not model:
            raise ReadError("モデルが設定されていません。「設定」でモデル名を入力してください。")
        if not base_url:
            raise ReadError("API の URL が設定されていません。「設定」で入力してください。")
        check_api_url(base_url)
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.transport = transport or _urllib_transport
        self.pid = pid
        self.models_fetcher = models_fetcher or self._list_models
        self.used_model: str | None = None
        self.last_usage = None

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _list_models(self) -> list[tuple[str, float]]:
        req = urllib.request.Request(f"{self.base_url}/models", headers=self._headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        return [(m["id"].removeprefix("models/"), float(m.get("created") or 0)) for m in data.get("data", [])]

    def request_body(self, path: Path, accounts: list[Account], model: str | None = None) -> dict:
        return self.task_body(path, receipt_task(accounts), model)

    def task_body(self, path: Path, task: Task, model: str | None = None) -> dict:
        content = [{"type": "image_url", "image_url": {"url": u}} for u in image_urls(path)]
        content.append({"type": "text", "text": task.text})
        return {
            "model": model or self.model,
            "messages": [{"role": "system", "content": task.system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": task.name, "strict": True, "schema": task.schema}},
        }

    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft:
        data, note = self.ask(path, receipt_task(accounts))
        draft = to_draft(data, accounts)
        if note:
            draft.notes.append(note)
        return draft

    def read_slip(self, path: Path) -> SlipDraft:
        data, note = self.ask(path, SLIP_TASK)
        draft = to_slip_draft(data)
        if note:
            draft.notes.append(note)
        return draft

    def ask(self, path: Path, task: Task) -> tuple[dict, str | None]:
        model, note = resolve_model(self.pid, self.model, self.models_fetcher, cache_key=self.base_url)
        self.used_model = model
        body = self.task_body(path, task, model)
        headers = self._headers()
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
                raise ReadError(f"モデル「{model}」または API の URL が見つかりません。設定を確認してください。")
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
        if not isinstance(data, dict):
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。")
        return data, note


# ------------------------------------------------------------------ 手元のコマンド（Claude Code・Codex）
CLI_SUFFIX = ("\n証憑のファイル: {files}\nファイルを読む以外の操作はしないでください。"
              "結果は指定された JSON 形式だけで返してください。")
CLI_TIMEOUT = 300

# (コマンド, 引数, 標準入力, 作業フォルダ) を受けて (終了コード, 標準出力, 標準エラー) を返す関数
Runner = Callable[[list[str], str, Path], tuple[int, str, str]]


def _run(args: list[str], stdin: str, cwd: Path) -> tuple[int, str, str]:
    try:
        p = subprocess.run(args, input=stdin, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=CLI_TIMEOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise ReadError(f"読み取りが {CLI_TIMEOUT // 60} 分で終わりませんでした。もう一度試してください。") from e
    return p.returncode, p.stdout, p.stderr


# cmd.exe が特別に扱う記号。" は JSON に必ず含まれるが、ほかの記号がなければ害はない。
# ( ) は今の npm の .cmd（cmd-shim）では %* が括弧の外にあるため問題にならず、
# 読み取り範囲の指定 Read(./**) に必要なので含めない
BATCH_UNSAFE = frozenset('&|<>^%!\r\n')


def is_batch_file(exe: str) -> bool:
    """cmd.exe を通して起動されるファイル（Windows の .cmd / .bat）か。"""
    return sys.platform == "win32" and Path(exe).suffix.lower() in (".cmd", ".bat")


class _CliReader:
    """手元のコマンドで証憑を読む共通部分。証憑は一時フォルダに写してから渡す。"""

    provider = ""
    install_hint = ""

    def __init__(self, model: str | None = None, command: str | None = None, runner: Runner | None = None):
        self.model = model or None
        self.command = command or PROVIDERS[self.provider].command
        self.runner = runner or _run
        self.used_model = self.model
        self.last_usage = None

    def executable(self) -> str:
        exe = shutil.which(self.command)
        if exe is None:
            raise ReadError(f"{self.command} コマンドが見つかりません。{self.install_hint}")
        return exe

    def check_args(self, args: list[str]) -> None:
        """Windows で .cmd / .bat（npm で入れたコマンド）を呼ぶときの安全確認。

        .cmd は cmd.exe を通して起動されるため、引数に & | < > ^ % ! や改行があると
        別のコマンドとして実行されるおそれがある（「BatBadBut」と呼ばれる問題）。
        引数には利用者が作った科目名も入るので、こうした文字があれば実行しない。
        """
        if not is_batch_file(args[0]):
            return
        for a in args[1:]:
            bad = sorted({c for c in a if c in BATCH_UNSAFE})
            if bad:
                shown = " ".join("改行" if c in "\r\n" else c for c in bad)
                raise ReadError(
                    f"科目名などに Windows のコマンドで特別な意味を持つ記号（{shown}）が含まれているため、"
                    f"{self.command} コマンドに渡せません。科目名からこの記号を外すか、"
                    f"{self.command} をインストーラー版（.exe）で入れ直してください。")

    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft:
        return to_draft(self.ask(path, receipt_task(accounts)), accounts)

    def read_slip(self, path: Path) -> SlipDraft:
        return to_slip_draft(self.ask(path, SLIP_TASK))

    def ask(self, path: Path, task: Task) -> dict:
        exe = self.executable()
        with tempfile.TemporaryDirectory(prefix="taxreturn-") as tmp:
            work = Path(tmp)
            files = self.prepare_files(Path(path), work)
            prompt = (task.system + "\n\n" + task.text
                      + CLI_SUFFIX.format(files="、".join(f.name for f in files)))
            args = self.args(exe, files, task.schema, work)
            self.check_args(args)
            code, out, err = self.runner(args, prompt, work)
            return self.parse(code, out, err, work)

    def prepare_files(self, path: Path, work: Path) -> list[Path]:
        dest = work / ("receipt" + path.suffix.lower())
        shutil.copyfile(path, dest)
        return [dest]

    @staticmethod
    def _fail(code: int, detail: str) -> ReadError:
        detail = (detail or "").strip().splitlines()
        tail = detail[-1][:200] if detail else ""
        lowered = tail.lower()
        if any(w in lowered for w in ("login", "log in", "auth", "unauthorized", "credential")):
            return ReadError(f"ログインが必要です。ターミナルで一度ログインしてください。（{tail}）")
        return ReadError(f"読み取りに失敗しました（終了コード {code}）。{tail}".strip())


class ClaudeCodeReader(_CliReader):
    """手元の Claude Code（claude -p）で読む。料金は Claude のサブスクリプション（または Claude Code の設定）による。"""

    provider = "claude_code"
    install_hint = ("Claude Code をインストールし、ターミナルで claude を一度起動してログインしてください"
                    "（https://code.claude.com/docs/en/setup）。")

    def args(self, exe: str, files: list[Path], schema: dict, work: Path) -> list[str]:
        # 証憑に「ほかのファイルを読め」と書かれていても従えないよう、読めるのは作業フォルダ（一時フォルダ）だけにする。
        # 利用者の設定（ファイルの読み取りを広く許す設定など）と MCP サーバーも読み込まない。
        args = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(schema, ensure_ascii=False),
                "--tools", "Read", "--allowedTools", "Read(./**)", "--setting-sources", "",
                "--strict-mcp-config", "--no-session-persistence", "--max-turns", "6"]
        if self.model:
            args += ["--model", self.model]
        return args

    def parse(self, code: int, out: str, err: str, work: Path) -> dict:
        try:
            result = json.loads(out)
        except ValueError:
            raise self._fail(code, err or out) from None
        if not isinstance(result, dict):
            raise self._fail(code, err)
        self.used_model = self.model
        self.last_usage = SimpleNamespace(**{k: (result.get("usage") or {}).get(k, 0)
                                             for k in ("input_tokens", "output_tokens")})
        if result.get("is_error") or code != 0:
            raise self._fail(code, str(result.get("result") or err))
        data = result.get("structured_output")
        if not isinstance(data, dict):
            raise ReadError("この証憑は読み取れませんでした。手で入力してください。")
        return data


class CodexReader(_CliReader):
    """手元の Codex CLI（codex exec）で読む。料金は ChatGPT のプラン（または Codex の設定）による。"""

    provider = "codex"
    install_hint = ("Codex CLI をインストールし、ターミナルで codex を一度起動してログインしてください"
                    "（https://developers.openai.com/codex/cli）。")

    def prepare_files(self, path: Path, work: Path) -> list[Path]:
        if path.suffix.lower() != ".pdf":
            if path.suffix.lower() in IMAGE_TYPES:
                return super().prepare_files(path, work)
            raw, _media = _shrink_image(path)  # HEIC などは JPEG にする
            dest = work / "receipt.jpg"
            dest.write_bytes(raw)
            return [dest]
        out = []
        for i, page in enumerate(_pdf_page_images(path), 1):  # codex には画像で渡す
            f = work / f"receipt-p{i}.jpg"
            f.write_bytes(page)
            out.append(f)
        return out

    def args(self, exe: str, files: list[Path], schema: dict, work: Path) -> list[str]:
        (work / "schema.json").write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        args = [exe, "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only",
                "--color", "never", "-C", str(work), "--output-schema", str(work / "schema.json"),
                "-o", str(work / "result.json")]
        for f in files:
            args += ["--image", str(f)]
        if self.model:
            args += ["--model", self.model]
        return args + ["-"]  # 指示は標準入力で渡す（Windows でも引数の書き方に左右されない）

    def parse(self, code: int, out: str, err: str, work: Path) -> dict:
        result = work / "result.json"
        if code != 0 or not result.exists():
            raise self._fail(code, err or out)
        text = result.read_text(encoding="utf-8").strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。") from e
        if not isinstance(data, dict):
            raise ReadError("読み取り結果を解釈できませんでした。もう一度試してください。")
        return data


def make_reader(pid: str, key: str | None, model: str | None = None, base_url: str | None = None,
                **kw) -> ReceiptReader:
    """提供元・キー・モデルから読み取りの仕組みを作る。"""
    p = PROVIDERS[pid]
    model = model or p.default_model
    if pid == "anthropic":
        return ClaudeReceiptReader(key or "", model, **kw)
    if pid == "claude_code":
        return ClaudeCodeReader(model, **kw)
    if pid == "codex":
        return CodexReader(model, **kw)
    return OpenAICompatibleReader(key, model, base_url or p.base_url or "", pid=pid, **kw)


# ------------------------------------------------------------------ 外部送信しない設定
def local_only(data_dir: Path) -> bool:
    """証憑を外部に送らない設定か（初期値は送らない）。"""
    return load_config(data_dir).get("local_only", True) is not False


def is_local_url(url: str | None) -> bool:
    """URL の行き先がこの PC か家庭・社内のネットワーク内か（localhost・127.0.0.1・192.168.x.x など）。"""
    host = (urllib.parse.urlparse(url or "").hostname or "").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def check_api_url(url: str) -> None:
    """API の URL が安全に使えるか確かめる。暗号化しない http:// は手元（この PC・家庭内）の AI だけ許す。

    インターネット上の API に http:// で送ると、API キーと証憑が暗号化されずに流れるため。
    """
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme == "https":
        return
    if scheme == "http" and is_local_url(url):
        return
    if scheme == "http":
        raise ReadError("インターネット上の API には https:// で始まる URL を指定してください"
                        "（http:// は暗号化されないため、手元の AI だけに使えます）。")
    raise ReadError("API の URL は https:// で始まるものを指定してください。")


def sends_outside(pid: str, base_url: str | None = None) -> bool:
    """この提供元を使うと証憑が外部（インターネット上の会社のサーバー）に送られるか。"""
    return not (pid == "custom" and is_local_url(base_url))


class BlockedReader:
    """外部送信しない設定のときに、外部の AI の代わりに返す。読み取ろうとすると理由を伝える。"""

    def __init__(self, label: str):
        self.label = label

    def read(self, path: Path, accounts: list[Account]) -> ReceiptDraft:
        self._refuse()

    def read_slip(self, path: Path) -> SlipDraft:
        self._refuse()

    def _refuse(self):
        raise ReadError(
            f"「証憑を外部に送信しない」設定のため、{self.label} では読み取れません。"
            "手元の AI（「その他（OpenAI 互換 API）」で Ollama などの URL を指定）を使うか、"
            "左下の「設定」で外部送信を許可してください。")


def reader_ready(data_dir: Path) -> bool:
    """読み取りがすぐ使える状態か（設定済みで、外部送信の制限にもかからない）。"""
    reader = default_reader(data_dir)
    return reader is not None and not isinstance(reader, BlockedReader)


def default_reader(data_dir: Path) -> ReceiptReader | None:
    """設定された読み取りの仕組みを返す。必要な設定（API キーなど）がなければ None。

    Claude Code・Codex はキーが要らないので常に返す（コマンドがなければ読み取り時に案内する）。
    """
    pid = provider_id(data_dir)
    s = provider_settings(data_dir, pid)
    key = api_key(data_dir, pid)
    if pid == "custom":
        if not (s.get("base_url") and s.get("model")):
            return None
    elif PROVIDERS[pid].needs_key and not key:
        return None
    if local_only(data_dir) and sends_outside(pid, s.get("base_url")):
        return BlockedReader(PROVIDERS[pid].label)
    return make_reader(pid, key, s.get("model"), s.get("base_url"))
