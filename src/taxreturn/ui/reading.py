"""証憑・源泉徴収票の写真や PDF を AI で読み取る画面に共通する部品。

取引の入力（TransactionDialog）と源泉徴収票の入力（SalarySlipDialog）で使う。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QLabel

from taxreturn.core import receipt_reader
from taxreturn.core.evidence_files import EVIDENCE_SUFFIXES, is_evidence_suffix
from taxreturn.ui.widgets import repolish

ReaderFactory = Callable[[], "receipt_reader.ReceiptReader | None"]

EVIDENCE_FILTER = "証憑ファイル (" + " ".join(f"*{x}" for x in sorted(EVIDENCE_SUFFIXES)) + ")"
READ_LABEL = "✨ 読み取って入力"
READING_LABEL = "読み取り中…"


def unsupported_file_message(path: Path, verb: str) -> str | None:
    """写真・PDF 以外なら利用者向けの説明を返す（verb は「証憑にできません」など）。写真・PDF なら None。"""
    if is_evidence_suffix(path):
        return None
    return (f"この種類のファイル（{path.suffix or '拡張子なし'}）は{verb}。"
            "写真（JPEG・PNG・HEIC など）か PDF にしてください。")


def accepts_single_file(event: QDragEnterEvent) -> bool:
    """ドラッグされているのがローカルのファイル1つだけなら True。"""
    urls = event.mimeData().urls()
    return len(urls) == 1 and urls[0].isLocalFile()


def dropped_file(event: QDropEvent) -> Path:
    return Path(event.mimeData().urls()[0].toLocalFile())


def show_status(chip: QLabel, text: str, tone: str | None) -> None:
    """状態表示（statusChip）に文言と色（ok / warn / なし）を出す。空文字なら隠す。"""
    chip.setText(text)
    chip.setProperty("tone", tone or "")
    repolish(chip)
    chip.setVisible(bool(text))


def prepare_reader(factory: ReaderFactory, show: Callable[[str, str | None], None], *,
                   quiet_if_unset: bool, unset_message: str) -> receipt_reader.ReceiptReader | None:
    """読み取りの仕組みを用意する。用意できなければ理由を show で出して None を返す。

    quiet_if_unset: AI が未設定のとき何も言わずにやめる（自動読み取りのとき）。
    """
    try:
        reader = factory()
    except Exception as e:  # noqa: BLE001  設定の読み込み失敗なども画面に出す
        show(f"読み取りの準備に失敗しました：{e}", "warn")
        return None
    if reader is None and not quiet_if_unset:
        show(unset_message, "warn")
    return reader


class ReadJob(QObject):
    """読み取りを別スレッドで行い、結果を画面のスレッドに届ける。

    ダイアログの子にはしない：読み取り中にダイアログを閉じても、別スレッドからの通知先が消えないように。
    """

    done = Signal(object)
    failed = Signal(str)

    def start(self, task: Callable[[], object]) -> None:
        def work() -> None:
            try:
                self.done.emit(task())
            except receipt_reader.ReadError as e:
                self.failed.emit(str(e))
            except Exception as e:  # noqa: BLE001  想定外の失敗も画面に出して入力を続けられるようにする
                self.failed.emit(f"読み取りに失敗しました（{type(e).__name__}: {e}）")

        threading.Thread(target=work, daemon=True).start()
