"""証憑ファイルの扱い：取り込める種類、ハッシュ、保存名。"""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# 証憑として取り込めるファイルの種類。実行ファイルなどを取り込むと「証憑を開く」で実行されてしまうため絞る
EVIDENCE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif",
                               ".tif", ".tiff", ".bmp", ".pdf"})


def is_evidence_suffix(path: Path | str) -> bool:
    return Path(path).suffix.lower() in EVIDENCE_SUFFIXES


_UNSAFE = re.compile(r'[\\/:*?"<>|\s]+')


def evidence_filename(tx_date: date, counterparty: str, total: int, accounts: list[tuple[str, int]],
                      suffix: str, number: int = 1) -> str:
    """証憑の保存名。日付・取引先・金額・科目がひと目でわかるようにする。

    例: 2026-10-13_Amazon_8427円_新聞図書費ほか.pdf
    accounts は (科目名, 金額) の一覧。金額がいちばん大きい科目を名前に入れ、ほかにもあれば「ほか」を付ける。
    同じ名前のファイルがあるときは number で _2, _3 … を付ける。
    電子取引のデータ保存で求められる「日付・金額・取引先で探せること」も満たす。
    """
    name = _UNSAFE.sub("", counterparty)[:30] or "取引先なし"
    names = list(dict.fromkeys(n for n, _ in sorted(accounts, key=lambda a: -a[1])))
    account = _UNSAFE.sub("", names[0])[:20] + ("ほか" if len(names) > 1 else "") if names else ""
    parts = [f"{tx_date:%Y-%m-%d}", name, f"{total}円"] + ([account] if account else [])
    tail = f"_{number}" if number > 1 else ""
    return "_".join(parts) + tail + suffix.lower()

