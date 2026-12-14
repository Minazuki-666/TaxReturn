"""配布用アプリの入口（packaging/launcher.py）のテスト。"""

import importlib.util
from pathlib import Path

LAUNCHER = Path(__file__).resolve().parent.parent / "packaging" / "launcher.py"


def load_launcher():
    spec = importlib.util.spec_from_file_location("taxreturn_launcher", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_smoke_test_passes(qapp, tmp_path):
    launcher = load_launcher()
    out = tmp_path / "smoke.txt"
    assert launcher.run(["--smoke-test", str(out)]) == 0, out.read_text(encoding="utf-8")
    assert out.read_text(encoding="utf-8") == "OK\n"


def test_app_icon_files_exist_and_load(qapp):
    """ウィンドウ用 PNG・Windows 用 .ico・macOS 用 .icns がそろっている。"""
    from PySide6.QtGui import QIcon

    from taxreturn.resources import APP_ICON

    root = Path(__file__).resolve().parent.parent
    assert not QIcon(str(APP_ICON)).isNull()
    ico = root / "packaging" / "icons" / "app-icon.ico"
    icns = root / "packaging" / "icons" / "app-icon.icns"
    assert ico.read_bytes()[:4] == b"\x00\x00\x01\x00"  # ICO の先頭
    assert icns.read_bytes()[:4] == b"icns"
    spec = (root / "packaging" / "taxreturn.spec").read_text(encoding="utf-8")
    assert "app-icon.ico" in spec and "app-icon.icns" in spec and "app-icon.png" in spec
