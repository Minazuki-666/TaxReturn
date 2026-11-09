import os

# 画面のない環境（CI など）でも Qt のテストを動かす
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
