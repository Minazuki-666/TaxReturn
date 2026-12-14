"""アプリの起動。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def default_data_dir() -> Path:
    from PySide6.QtCore import QStandardPaths

    base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    return Path(base)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="taxreturn", description="白色申告ソフト")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=os.environ.get("TAXRETURN_DATA_DIR"),
        help="帳簿データの保存先（既定: 設定画面で選んだフォルダ、なければ OS の標準のアプリデータフォルダ）",
    )
    args = parser.parse_args(argv)

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from taxreturn.core.ledger import Ledger, LedgerError
    from taxreturn.resources import APP_ICON
    from taxreturn.core.receipt_reader import load_config, migrate_keys
    from taxreturn.ui import app_settings, theme
    from taxreturn.ui.main_window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("TaxReturn")
    app.setOrganizationName("TaxReturn")
    app.setWindowIcon(QIcon(str(APP_ICON)))  # ウィンドウ・タスクバー・ダイアログのアイコン
    theme.apply(app)

    data_dir = args.data_dir or app_settings.saved_data_dir() or default_data_dir()
    try:
        ledger = Ledger(data_dir)
    except LedgerError as e:
        QMessageBox.critical(None, "起動できません", str(e))
        return 1
    theme.apply(app, theme.dark_for(load_config(ledger.data_dir).get("theme"), app))
    try:
        migrate_keys(ledger.data_dir)  # config.json に残る API キーを OS の資格情報ストアへ移す
    except OSError:
        pass
    try:
        ledger.rename_all_evidence()  # 古い形式の証憑の名前を、日付_取引先_金額_科目 の形に直す
    except (OSError, LedgerError):
        pass  # 名前を直せなくても帳簿は使える

    window = MainWindow(ledger)
    window.show()
    QTimer.singleShot(0, window.show_first_run)  # 画面が出てから初回の案内を開く
    try:
        return app.exec()
    finally:
        # QApplication より先に画面を破棄しておく（終了時のクラッシュ防止）
        window.deleteLater()
        del window
        ledger.close()


if __name__ == "__main__":
    raise SystemExit(main())
