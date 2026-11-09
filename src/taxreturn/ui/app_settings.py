"""データフォルダの外に置く設定（データの保存先そのもの）。OS の標準の場所に QSettings で保存する。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings


def _qsettings() -> QSettings:
    return QSettings("TaxReturn", "TaxReturn")


def saved_data_dir() -> Path | None:
    value = _qsettings().value("data_dir")
    return Path(value) if value else None


def set_saved_data_dir(path: Path | None) -> None:
    s = _qsettings()
    if path is None:
        s.remove("data_dir")
    else:
        s.setValue("data_dir", str(path))
    s.sync()
