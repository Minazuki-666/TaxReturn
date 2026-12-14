"""アプリアイコンを SVG 原本から書き出す。

原本: src/taxreturn/resources/app-icon.svg
出力:
- src/taxreturn/resources/app-icon.png  … ウィンドウ・タスクバー用（アプリ実行中に Qt が読む）
- packaging/icons/app-icon.ico          … Windows の exe 用（16〜256px を1ファイルに格納）
- packaging/icons/app-icon.icns         … macOS の .app 用（16〜1024px）

アイコンの絵を変えたら、原本の SVG を直してから次を実行し、出来たファイルもコミットする。

    pip install cairosvg pillow
    python tools/make_icons.py
"""
from io import BytesIO
from pathlib import Path

import cairosvg
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "src" / "taxreturn" / "resources" / "app-icon.svg"


def render(size: int) -> Image.Image:
    png = cairosvg.svg2png(url=str(SVG), output_width=size, output_height=size)
    return Image.open(BytesIO(png)).convert("RGBA")


def main() -> None:
    big = render(1024)
    render(512).save(ROOT / "src" / "taxreturn" / "resources" / "app-icon.png", optimize=True)

    out = ROOT / "packaging" / "icons"
    out.mkdir(parents=True, exist_ok=True)
    # 小さいサイズは縮小ではなく SVG から直接描くと線がつぶれにくい
    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [render(s) for s in ico_sizes]
    frames[-1].save(out / "app-icon.ico", format="ICO", sizes=[(s, s) for s in ico_sizes],
                    append_images=frames[:-1])
    big.save(out / "app-icon.icns", format="ICNS")
    print("書き出しました:", out)


if __name__ == "__main__":
    main()
