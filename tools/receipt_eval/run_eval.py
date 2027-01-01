"""証憑の読み取り精度をモデルごとに比べる（Claude API を実際に呼ぶ。利用料がかかる）。

    export ANTHROPIC_API_KEY=sk-ant-...
    python tools/receipt_eval/run_eval.py                      # 3モデル × 同梱サンプル × 1回
    python tools/receipt_eval/run_eval.py --repeat 3 --models claude-sonnet-5-6 claude-haiku-5-5
    python tools/receipt_eval/run_eval.py --samples ~/receipts  # 自分のレシート（画像＋正解 JSON）
    python tools/receipt_eval/run_eval.py --models claude-sonnet-5-6 openai:gpt-6.1-terra gemini:gemini-flash-latest

他社のモデルは「提供元:モデル」と書く（openai / gemini。キーは OPENAI_API_KEY / GEMINI_API_KEY）。
OpenAI 互換の任意の API は custom:モデル と --base-url で指定する（キーは CUSTOM_API_KEY、なくてもよい）。

サンプルは画像（.png/.jpg/.webp/.pdf）と、同じ名前の正解 .json の組。正解の形式は make_samples.py を参照。
結果は results/<日時>/ に、1件ずつの記録（results.jsonl）と、モデルごとの集計（summary.md）を書く。

採点（1件ごと）
  kind 取引分類 / date 取引日 / counterparty 取引先（正解の語を含むか）/ total 合計額
  accounts 科目ごとの金額がすべて一致（品目のまとめ方は問わない）
  all 上の5項目がすべて正しい
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from taxreturn.core import receipt_reader as rr  # noqa: E402
from taxreturn.core.ledger import Ledger  # noqa: E402

MODELS = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"]
# 1M トークンあたりの料金（米ドル、入力 / 出力）。2027-01 時点の公表値（https://platform.claude.com/docs/en/about-claude/pricing ）。
# ここにないモデルは費用を 0 として表示する
PRICES = {"claude-opus-5-6": (4.00, 20.00), "claude-sonnet-5-6": (2.00, 10.00),
          "claude-opus-5-5": (4.00, 20.00), "claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50)}
FIELDS = ["kind", "date", "counterparty", "total", "accounts", "all"]
EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    for w in ("株式会社", "(株)", "一般社団法人", "国立大学法人", " ", "　"):
        s = s.replace(w, "")
    return s.lower()


def score(draft: rr.ReceiptDraft, truth: dict, code_of: dict[int, str]) -> dict:
    got: Counter = Counter()
    for it in draft.items:
        got[code_of[it.account_id]] += it.amount
    options = truth["accounts"] if isinstance(truth["accounts"], list) else [truth["accounts"]]
    alt = truth.get("alt", {})

    def same(expected: dict) -> bool:
        merged = Counter(got)
        for code, others in alt.items():  # 別科目でも正解とする組み合わせは寄せて比べる
            for o in others:
                merged[code] += merged.pop(o, 0)
        return {k: v for k, v in merged.items() if v} == expected

    s = {
        "kind": draft.kind.value == truth["kind"],
        "date": draft.tx_date is not None and draft.tx_date.isoformat() == truth["date"],
        "counterparty": norm(truth["counterparty"]) in norm(draft.counterparty)
        or (norm(draft.counterparty) != "" and norm(draft.counterparty) in norm(truth["counterparty"])),
        "total": draft.total == truth["total"],
        "accounts": any(same(o) for o in options),
    }
    s["all"] = all(s.values())
    return s


def load_samples(folder: Path) -> list[tuple[Path, dict]]:
    out = []
    for img in sorted(folder.iterdir()):
        if img.suffix.lower() in EXTS and img.with_suffix(".json").exists():
            out.append((img, json.loads(img.with_suffix(".json").read_text(encoding="utf-8"))))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=MODELS)
    ap.add_argument("--samples", type=Path, default=Path(__file__).with_name("samples"))
    ap.add_argument("--repeat", type=int, default=1, help="同じサンプルを読む回数（ばらつきを見る）")
    ap.add_argument("--out", type=Path, default=Path(__file__).with_name("results"))
    ap.add_argument("--base-url", help="custom:モデル を使うときの OpenAI 互換 API の URL")
    ap.add_argument("--yes", action="store_true", help="費用の確認を省く")
    args = ap.parse_args()

    def split(spec: str) -> tuple[str, str]:
        pid, _, model = spec.rpartition(":")
        return (pid or "anthropic"), model

    keys = {}
    for spec in args.models:
        pid, _ = split(spec)
        if pid not in rr.PROVIDERS:
            print(f"提供元「{pid}」は使えません（{', '.join(rr.PROVIDERS)}）。", file=sys.stderr)
            return 2
        keys[pid] = os.environ.get("CUSTOM_API_KEY") if pid == "custom" else rr.env_key(pid)
        if pid != "custom" and not keys[pid]:
            print(f"環境変数 {rr.PROVIDERS[pid].env} を設定してください。", file=sys.stderr)
            return 2
    samples = load_samples(args.samples)
    if not samples:
        print(f"{args.samples} に画像と正解 JSON の組がありません。", file=sys.stderr)
        return 2
    n_calls = len(samples) * len(args.models) * args.repeat
    print(f"{len(samples)} 件 × {len(args.models)} モデル × {args.repeat} 回 = {n_calls} 回 API を呼びます。")
    if not args.yes and input("続けますか？ [y/N] ").strip().lower() != "y":
        return 1

    ledger = Ledger(Path(tempfile.mkdtemp()))
    accounts = ledger.accounts()
    code_of = {a.id: a.code for a in accounts}
    run_dir = args.out / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    records = []
    with open(run_dir / "results.jsonl", "w", encoding="utf-8") as log:
        for model in args.models:
            pid, model_id = split(model)
            reader = rr.make_reader(pid, keys[pid], model_id, args.base_url)
            for rep in range(args.repeat):
                for path, truth in samples:
                    t0 = time.perf_counter()
                    rec = {"model": model, "sample": path.stem, "repeat": rep}
                    try:
                        draft = reader.read(path, accounts)
                        rec["scores"] = score(draft, truth, code_of)
                        rec["draft"] = {"kind": draft.kind.value,
                                        "date": draft.tx_date.isoformat() if draft.tx_date else None,
                                        "counterparty": draft.counterparty, "total": draft.total,
                                        "items": [[code_of[i.account_id], i.description, i.amount]
                                                  for i in draft.items], "notes": draft.notes}
                    except rr.ReadError as e:
                        rec["error"] = str(e)
                        rec["scores"] = {f: False for f in FIELDS}
                    rec["seconds"] = round(time.perf_counter() - t0, 2)
                    u = reader.last_usage
                    rec["input_tokens"] = getattr(u, "input_tokens", 0) or 0
                    rec["output_tokens"] = getattr(u, "output_tokens", 0) or 0
                    pin, pout = PRICES.get(model, (0, 0))
                    rec["usd"] = (rec["input_tokens"] * pin + rec["output_tokens"] * pout) / 1e6
                    reader.last_usage = None
                    records.append(rec)
                    log.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    mark = "✓" if rec["scores"]["all"] else "✗"
                    print(f"{mark} {model:20s} {path.stem:28s} {rec['seconds']:6.1f}s  {rec.get('error', '')}")
    ledger.close()

    lines = ["| モデル | 完全一致 | 区分 | 日付 | 取引先 | 合計 | 科目別金額 | エラー | 平均時間(秒) | 中央値(秒) | 1件あたり(USD) |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for model in args.models:
        rs = [r for r in records if r["model"] == model]
        n = len(rs)

        def pct(field: str, rs=rs, n=n) -> str:
            k = sum(r["scores"][field] for r in rs)
            return f"{k}/{n} ({k / n:.0%})"

        secs = [r["seconds"] for r in rs]
        lines.append(
            f"| {model} | {pct('all')} | {pct('kind')} | {pct('date')} | {pct('counterparty')} | {pct('total')} "
            f"| {pct('accounts')} | {sum('error' in r for r in rs)} | {statistics.mean(secs):.1f} "
            f"| {statistics.median(secs):.1f} | {statistics.mean(r['usd'] for r in rs):.4f} |")
    misses = [f"- {r['model']} / {r['sample']}: " + ", ".join(f for f in FIELDS[:-1] if not r["scores"][f])
              + (f"（{r['error']}）" if "error" in r else "") for r in records if not r["scores"]["all"]]
    summary = "\n".join(lines + ["", "### 間違えた項目", *(misses or ["- なし"])]) + "\n"
    (run_dir / "summary.md").write_text(summary, encoding="utf-8")
    print("\n" + summary + f"\n結果: {run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
