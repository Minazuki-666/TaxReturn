"""読み取り評価用のレシート画像（架空の店・金額）と正解データを作る。

    python tools/receipt_eval/make_samples.py tools/receipt_eval/samples

画像ごとに <名前>.png と正解 <名前>.json を書き出す。正解の accounts は
「科目コード → その科目の金額の合計」（正解が複数あるときはそのリスト）。
品目のまとめ方は問わず、科目ごとの金額で採点する。
alt は、どちらの科目でも正解とみなす組み合わせ（例：郵送料は通信費でも荷造運賃でもよい）。
一部の画像は、傾き・ぼけ・低画質（JPEG）を加えて読み取りにくくしている。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QTransform  # noqa: E402

W = 640
FONT = "Noto Sans CJK JP"


def yen(v: int) -> str:
    return f"¥{v:,}"


# (名前, 劣化, 行のリスト, 正解)
# 行: ("c", 文字) 中央 / ("l", 左, 右) 左右寄せ / ("b", 文字) 太字中央 / ("-",) 区切り / ("s", 文字) 小さい左寄せ
SAMPLES = [
    ("01_conbini", None, [
        ("b", "ファミリーストア 札幌北12条店"), ("c", "札幌市北区北12条西4丁目"), ("c", "TEL 011-000-0000"),
        ("-",), ("s", "2026年 4月 8日(水) 10:42  レジ02"), ("-",),
        ("l", "ゲルインクボールペン 黒", "¥165"), ("l", "コピー用紙 A4 500枚", "¥550"),
        ("l", "クリアファイル 10枚", "¥220"), ("-",),
        ("l", "小計", "¥935"), ("l", "(10%対象 ¥935  内消費税 ¥85)", ""), ("b", "合計  ¥935"),
        ("l", "お預り", "¥1,000"), ("l", "お釣り", "¥65"),
    ], {"kind": "expense", "date": "2026-04-08", "counterparty": "ファミリーストア", "total": 935,
        "accounts": {"supplies": 935}}),

    ("02_online_order", None, [
        ("b", "領収書"), ("c", "ネットモール株式会社"), ("-",),
        ("s", "注文番号 503-1234567-7654321"), ("s", "注文日 2026年10月13日"), ("-",),
        ("l", "USBメモリ 64GB  1点", "¥1,980"),
        ("l", "Pythonで学ぶベイズ統計（第2版） 1点", "¥3,520"),
        ("l", "配送料", "¥0"), ("-",),
        ("l", "商品の小計", "¥5,500"), ("l", "（うち消費税10%）", "¥500"), ("b", "ご請求額  ¥5,500"),
        ("s", "お支払い方法：クレジットカード"),
    ], {"kind": "expense", "date": "2026-10-13", "counterparty": "ネットモール", "total": 5500,
        "accounts": {"supplies": 1980, "books": 3520}}),

    ("03_bookstore_rotated", "rotate", [
        ("b", "北大通り書房"), ("c", "札幌市中央区大通西3丁目"), ("-",),
        ("s", "2026/06/10 18:05  #0412"), ("-",),
        ("l", "多変量解析入門", "¥4,180"), ("l", "生存時間解析ハンドブック", "¥3,960"), ("-",),
        ("l", "合計 2点", "¥8,140"), ("l", "(内消費税等 10%)", "¥740"), ("l", "クレジット", "¥8,140"),
    ], {"kind": "expense", "date": "2026-06-10", "counterparty": "北大通り書房", "total": 8140,
        "accounts": {"books": 8140}}),

    ("04_conference_fee", None, [
        ("b", "領　収　証"), ("-",), ("l", "北海　太郎　様", ""), ("-",),
        ("b", "金額  ¥8,000-"), ("c", "但し 2026年度 秋季大会 参加費として"),
        ("c", "上記正に領収いたしました"), ("-",), ("s", "2026年9月5日"),
        ("c", "一般社団法人 日本応用統計学会"), ("c", "東京都文京区本郷0-0-0"), ("s", "登録番号 T0000000000000"),
    ], {"kind": "expense", "date": "2026-09-05", "counterparty": "日本応用統計学会", "total": 8000,
        "accounts": {"conference": 8000}}),

    ("05_train_blur", "blur", [
        ("b", "領収書"), ("c", "北日本旅客鉄道株式会社"), ("-",),
        ("l", "乗車券・特急券", ""), ("l", "札幌 → 新函館北斗", ""), ("l", "おとな 1名", ""),
        ("-",), ("b", "¥8,910"), ("s", "上記金額を領収しました"), ("s", "2026年9月4日  札幌駅 みどりの窓口"),
    ], {"kind": "expense", "date": "2026-09-04", "counterparty": "北日本旅客鉄道", "total": 8910,
        "accounts": {"travel": 8910}}),

    ("06_stipend_notice", None, [
        ("b", "支払通知書"), ("-",), ("l", "北海 太郎 殿", ""),
        ("s", "下記のとおりお支払いします。"), ("-",),
        ("l", "支払日", "2026年4月24日"), ("l", "件名", "研究奨励費（生活費相当額）4月分"),
        ("l", "支払金額", "¥200,000"), ("l", "源泉徴収税額", "¥0"), ("l", "振込額", "¥200,000"),
        ("-",), ("c", "国立大学法人 北海道大学"), ("c", "財務部 経理課"),
    ], {"kind": "income", "date": "2026-04-24", "counterparty": "北海道大学", "total": 200000,
        "accounts": {"stipend": 200000}}),

    ("07_tuition", None, [
        ("b", "領 収 書"), ("-",), ("l", "学籍番号 0000000000", ""), ("l", "氏名 北海 太郎", ""), ("-",),
        ("l", "2026年度 前期分 授業料", "¥267,900"), ("-",), ("b", "合計  ¥267,900"),
        ("s", "納付日 2026年4月30日"), ("c", "国立大学法人 北海道大学"),
    ], {"kind": "expense", "date": "2026-04-30", "counterparty": "北海道大学", "total": 267900,
        "accounts": {"tuition": 267900}}),

    ("08_laptop", None, [
        ("b", "カメラのデンキヤ 札幌駅前店"), ("-",), ("s", "2026年05月02日 14:20"), ("-",),
        ("l", "ノートパソコン 14型 Core Ultra7", "¥168,000"), ("l", "ワイヤレスマウス", "¥2,980"),
        ("l", "ポイント値引", "-¥2,980"), ("-",),
        ("l", "合計", "¥168,000"), ("l", "(内消費税 10%)", "¥15,272"), ("s", "ご利用ポイント 2,980"),
    ], {"kind": "expense", "date": "2026-05-02", "counterparty": "カメラのデンキヤ", "total": 168000,
        # マウスをポイント値引きぶん0円とみるか、値引きをPCに寄せるか、どちらも正解とする
        "accounts": [{"fixed_asset": 168000}, {"fixed_asset": 165020, "supplies": 2980}]}),

    ("09_phone_bill_jpeg", "jpeg", [
        ("b", "ご利用料金のお知らせ（領収書）"), ("c", "ほっかいモバイル株式会社"), ("-",),
        ("l", "ご請求月", "2026年7月分"), ("l", "基本料金", "¥3,980"), ("l", "データ通信料", "¥2,200"),
        ("l", "ユニバーサルサービス料", "¥2"), ("l", "消費税等", "¥638"), ("-",),
        ("b", "ご請求金額 ¥6,820"), ("s", "お支払日 2026年7月27日（口座振替）"),
    ], {"kind": "expense", "date": "2026-07-27", "counterparty": "ほっかいモバイル", "total": 6820,
        "accounts": {"communication": 6820}}),

    ("10_coupon", None, [
        ("b", "文具のまるやま"), ("-",), ("s", "2026-03-18 11:02"), ("-",),
        ("l", "A4リングファイル", "¥1,200"), ("l", "付箋セット", "¥800"), ("l", "クーポン値引", "-¥200"), ("-",),
        ("b", "合計 ¥1,800"), ("s", "(10%対象 ¥1,800 内税 ¥163)"),
    ], {"kind": "expense", "date": "2026-03-18", "counterparty": "まるやま", "total": 1800,
        "accounts": {"supplies": 1800}}),

    ("11_wareki_post_rotated", "rotate_jpeg", [
        ("b", "領収証書"), ("c", "札幌北郵便局"), ("-",),
        ("l", "レターパックライト", "¥430"), ("l", "84円切手 ×2", "¥168"), ("-",),
        ("b", "合計 ¥598"), ("s", "令和8年5月20日"),
    ], {"kind": "expense", "date": "2026-05-20", "counterparty": "郵便局", "total": 598,
        "accounts": {"communication": 598}, "alt": {"communication": ["shipping"]}}),

    ("12_mixed_lowres", "lowres", [
        ("b", "ドラッグ＆ホーム 北24条店"), ("-",), ("s", "2026年8月1日 19:33"), ("-",),
        ("l", "USB-Cケーブル 1m", "¥1,078"), ("l", "単3電池 8本", "¥748"),
        ("l", "電子辞書用カバー", "¥1,650"), ("-",), ("l", "合計", "¥3,476"), ("l", "現金", "¥4,000"),
        ("l", "お釣り", "¥524"),
    ], {"kind": "expense", "date": "2026-08-01", "counterparty": "ドラッグ＆ホーム", "total": 3476,
        "accounts": {"supplies": 3476}}),
]


def render(lines) -> QImage:
    h = 90 + 34 * len(lines)
    img = QImage(W, h, QImage.Format_RGB32)
    img.fill(QColor("#fbfaf7"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setPen(QColor("#1d1d1d"))
    y = 40
    for ln in lines:
        kind = ln[0]
        f = QFont(FONT, 15)
        if kind == "b":
            f.setPointSize(19)
            f.setBold(True)
        if kind == "s":
            f.setPointSize(13)
        p.setFont(f)
        rect = QRectF(36, y, W - 72, 30)
        if kind in ("c", "b"):
            p.drawText(rect, Qt.AlignHCenter | Qt.AlignVCenter, ln[1])
        elif kind == "s":
            p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, ln[1])
        elif kind == "l":
            p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, ln[1])
            p.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, ln[2])
        elif kind == "-":
            p.drawText(rect, Qt.AlignHCenter | Qt.AlignVCenter, "-" * 46)
        y += 34
    p.end()
    return img


def degrade(img: QImage, how: str | None) -> tuple[QImage, str]:
    """読み取りにくくする。戻り値は（画像, 保存形式）。"""
    fmt = "png"
    if how and "rotate" in how:
        img = img.transformed(QTransform().rotate(4), Qt.SmoothTransformation)
        bg = QImage(img.size(), QImage.Format_RGB32)
        bg.fill(QColor("#d9d4c7"))
        p = QPainter(bg)
        p.drawImage(0, 0, img)
        p.end()
        img = bg
    if how == "blur":
        small = img.scaled(img.width() // 3, img.height() // 3, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        img = small.scaled(img.width(), img.height(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    if how == "lowres":
        img = img.scaled(int(img.width() * 0.45), int(img.height() * 0.45), Qt.KeepAspectRatio,
                         Qt.SmoothTransformation)
    if how and "jpeg" in how:
        fmt = "jpeg"
    return img, fmt


def main(out_dir: str) -> None:
    QGuiApplication.instance() or QGuiApplication([])
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, how, lines, truth in SAMPLES:
        img, fmt = degrade(render(lines), how)
        ext = "jpg" if fmt == "jpeg" else "png"
        img.save(str(out / f"{name}.{ext}"), fmt.upper(), 35 if fmt == "jpeg" else -1)
        (out / f"{name}.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(SAMPLES)} 件を {out} に書き出しました")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).with_name("samples")))
