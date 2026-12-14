"""配布用アプリ（Windows の exe・macOS の .app）の入口。

PyInstaller でまとめたアプリは、コンソールのない画面アプリとして起動する。
起動に失敗してもエラーが見えないため、エラー内容をログに書き、ダイアログで知らせる。

``--smoke-test 結果ファイル`` を付けると、画面は出さずに同梱物（Qt のプラグイン・
PDF 読み込み・AI の SDK・証明書・アイコン）がそろっているかを確かめて終了する（CI 用）。
"""

from __future__ import annotations

import os
import sys
import tempfile
import traceback
from pathlib import Path


def _log_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Logs"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "TaxReturn"


def _report_crash(text: str) -> None:
    """起動時のエラーをログに残し、できればダイアログで知らせる。"""
    log = None
    try:
        d = _log_dir()
        d.mkdir(parents=True, exist_ok=True)
        log = d / "crash.log"
        log.write_text(text, encoding="utf-8")
    except OSError:
        pass
    message = "TaxReturn を起動できませんでした。\n\n" + text[-1500:]
    if log is not None:
        message += f"\n\n詳細: {log}"
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        _app = QApplication.instance() or QApplication(sys.argv[:1])
        QMessageBox.critical(None, "TaxReturn", message)
        return
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "TaxReturn", 0x10)
        except Exception:
            pass


# ------------------------------------------------------------------ スモークテスト
def smoke_test() -> list[str]:
    """同梱漏れがないかを確かめる。問題の一覧を返す（空なら合格）。"""
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    problems: list[str] = []

    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMarginsF
    from PySide6.QtGui import QImage, QImageReader, QPageLayout, QPageSize, QPdfWriter, QPainter
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])

    # 証憑の画像形式（Qt の imageformats プラグイン）
    formats = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
    for fmt in ("jpeg", "png", "webp", "svg"):  # svg は画面の ▼・✓ の印
        if fmt not in formats:
            problems.append(f"画像形式 {fmt} を読めません（Qt のプラグイン不足）")
    # アプリのアイコン（同梱漏れだとウィンドウが既定のアイコンになる）
    from taxreturn.resources import APP_ICON

    if QImage(str(APP_ICON)).isNull():
        problems.append(f"アプリのアイコンを読めません: {APP_ICON}")

    image = QImage(64, 64, QImage.Format_RGB32)
    image.fill(0xFFFFFF)
    buf = QByteArray()
    io = QBuffer(buf)
    io.open(QIODevice.WriteOnly)
    if not image.save(io, "JPEG"):
        problems.append("JPEG に書き出せません")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # PDF の書き出し（収支内訳書）と読み込み（OpenAI 互換 API 向けの画像化）
        pdf = tmp_path / "smoke.pdf"
        writer = QPdfWriter(str(pdf))
        writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Portrait, QMarginsF()))
        painter = QPainter(writer)
        painter.drawText(100, 100, "収支内訳書")
        painter.end()
        try:
            from taxreturn.core.receipt_reader import _pdf_page_images

            if not _pdf_page_images(pdf):
                problems.append("PDF を画像にできません")
        except Exception as e:  # noqa: BLE001
            problems.append(f"PDF を読めません: {e!r}")

        # 帳簿・画面の組み立て
        try:
            from taxreturn.core.ledger import Ledger
            from taxreturn.ui import theme
            from taxreturn.ui.main_window import MainWindow

            theme.apply(app)
            ledger = Ledger(tmp_path / "data")
            window = MainWindow(ledger)
            window.show()
            app.processEvents()
            window.close()
            window.deleteLater()
            app.processEvents()
            ledger.close()
        except Exception:  # noqa: BLE001
            problems.append("画面を組み立てられません:\n" + traceback.format_exc())

    # API キーの保存先（Windows の資格情報マネージャー・macOS のキーチェーン）。読み書きはしない
    if sys.platform in ("win32", "darwin"):
        try:
            from taxreturn.core import keystore

            if not keystore.available():
                import keyring

                problems.append(f"OS の資格情報ストアを使えません: {keyring.get_keyring()!r}")
        except Exception as e:  # noqa: BLE001
            problems.append(f"keyring を使えません: {e!r}")

    # 証憑の読み取りに使う SDK と、HTTPS の証明書（OS の証明書ストアを truststore で使う）
    try:
        import anthropic

        anthropic.Anthropic(api_key="smoke-test")
    except Exception as e:  # noqa: BLE001
        problems.append(f"Anthropic SDK を使えません: {e!r}")
    try:
        from taxreturn.core.receipt_reader import _ssl_context

        import truststore

        if not isinstance(_ssl_context(), truststore.SSLContext):
            problems.append("OS の証明書ストアを使えません")
    except Exception as e:  # noqa: BLE001
        problems.append(f"HTTPS の準備ができません: {e!r}")

    return problems


def _run_smoke_test(out: Path) -> int:
    try:
        problems = smoke_test()
    except Exception:  # noqa: BLE001
        problems = [traceback.format_exc()]
    out.write_text("OK\n" if not problems else "\n".join(problems) + "\n", encoding="utf-8")
    return 0 if not problems else 1


def run(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "--smoke-test":
        return _run_smoke_test(Path(argv[1]))
    # 画面アプリでは標準出力がないため、argparse の表示などで落ちないようにする
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        from taxreturn.app import main

        return main(argv)
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        _report_crash(traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
