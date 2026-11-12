"""帳簿データのバックアップ（ZIP）。

ZIP には帳簿データベースと証憑フォルダを入れる。API キーを含む config.json は入れない。
データベースは SQLite のバックアップ機能で写すので、アプリを開いたままでも壊れない。
戻すときは ZIP を空のフォルダに展開し、そのフォルダをデータの保存先にする。
"""

from __future__ import annotations

import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from taxreturn.core.ledger import Ledger


@dataclass(frozen=True)
class BackupResult:
    path: Path
    files: int  # 入れたファイルの数（データベースを含む）
    size: int  # ZIP の大きさ（バイト）


def default_name(today: date | None = None) -> str:
    return f"TaxReturn-backup-{(today or date.today()):%Y%m%d}.zip"


def create_backup(ledger: Ledger, dest: Path) -> BackupResult:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    data_dir = ledger.data_dir.resolve()
    if data_dir in dest.resolve().parents:
        raise ValueError("バックアップはデータフォルダの外に保存してください。")
    files = 0
    with tempfile.TemporaryDirectory() as tmp:
        db_copy = Path(tmp) / Ledger.DB_NAME
        target = sqlite3.connect(db_copy)
        try:
            ledger.conn.backup(target)
        finally:
            target.close()
        part = dest.with_name(dest.name + ".part")
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.write(db_copy, Ledger.DB_NAME)
            files += 1
            evidence = data_dir / Ledger.EVIDENCE_DIR
            if evidence.is_dir():
                for f in sorted(evidence.rglob("*")):
                    if f.is_file():
                        # 写真や PDF はもともと圧縮されているので、そのまま入れる
                        z.write(f, f.relative_to(data_dir).as_posix(), compress_type=zipfile.ZIP_STORED)
                        files += 1
            z.writestr("README.txt", (
                f"TaxReturn のバックアップ（{datetime.now():%Y-%m-%d %H:%M} 作成）\n"
                "戻すには、このファイルを空のフォルダに展開し、そのフォルダをデータの保存先にしてください。\n"
                "API キーなどの設定（config.json）は入っていません。\n"
                "このファイルは暗号化されていません。帳簿と証憑がすべて入っているので、"
                "暗号化した場所（BitLocker・FileVault など）に保管してください。\n"))
        part.replace(dest)
    return BackupResult(dest, files, dest.stat().st_size)
