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
