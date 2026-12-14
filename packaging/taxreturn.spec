# PyInstaller の設定。Windows では TaxReturn.exe を含むフォルダ、macOS では TaxReturn.app を作る。
#
#   pip install . pyinstaller
#   pyinstaller packaging/taxreturn.spec --noconfirm
#
# 出来上がりは dist/TaxReturn/（Windows）または dist/TaxReturn.app（macOS）。
# 1ファイルの exe（onefile）にしないのは、起動のたびに一時フォルダへの展開で数秒待つことと、
# ウイルス対策ソフトに誤検知されやすいため。
# ruff: noqa
import sys
import tomllib
from pathlib import Path

ROOT = Path(SPECPATH).parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
APP_NAME = "TaxReturn"
ICONS = ROOT / "packaging" / "icons"  # tools/make_icons.py で SVG 原本から作る

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    # keyring は保存先（Windows 資格情報マネージャー・macOS キーチェーン）をパッケージ情報から探すため、
    # 部品とパッケージ情報の両方を同梱する
    hiddenimports=collect_submodules("keyring.backends"),
    datas=copy_metadata("keyring") + [
        # ウィンドウのアイコン（taxreturn.resources が実行時に読む）
        (str(ROOT / "src" / "taxreturn" / "resources" / "app-icon.png"), "taxreturn/resources"),
    ],
    excludes=[
        # 使わない大きなライブラリ（入っていても同梱しない）
        "tkinter", "pytest", "pytestqt", "numpy", "IPython",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)


def windows_version_info():
    """exe のプロパティ（詳細）に出る名前と版。"""
    from PyInstaller.utils.win32 import versioninfo as vi

    nums = tuple((list(map(int, VERSION.split(".")[:3])) + [0, 0, 0, 0])[:4])
    strings = [vi.StringStruct(k, v) for k, v in {
        "CompanyName": APP_NAME,
        "FileDescription": "TaxReturn 白色申告ソフト",
        "FileVersion": VERSION,
        "InternalName": APP_NAME,
        "OriginalFilename": f"{APP_NAME}.exe",
        "ProductName": APP_NAME,
        "ProductVersion": VERSION,
    }.items()]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[
            vi.StringFileInfo([vi.StringTable("041104B0", strings)]),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0411, 1200])]),
        ],
    )


exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    console=False,  # 黒い画面（コンソール）を出さない
    upx=False,
    argv_emulation=False,
    version=windows_version_info() if sys.platform == "win32" else None,
    icon=str(ICONS / "app-icon.ico"),  # exe とエクスプローラーでの見た目（macOS では使われない）
)
coll = COLLECT(exe, a.binaries, a.datas, name=APP_NAME, upx=False)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        icon=str(ICONS / "app-icon.icns"),
        bundle_identifier="io.github.minazuki-666.taxreturn",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
        },
    )
