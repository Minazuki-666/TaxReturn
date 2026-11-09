import os

# 画面のない環境（CI など）でも Qt のテストを動かす
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(autouse=True)
def no_os_keyring(monkeypatch):
    """テストでは OS の資格情報ストアを使わない（使えない環境と同じく config.json に保存する）。"""
    from taxreturn.core import keystore

    monkeypatch.setattr(keystore, "_keyring", lambda: None)


class MemoryKeyring:
    """OS の資格情報ストアの代わり。"""

    def __init__(self):
        self.data = {}

    def get_password(self, service, user):
        return self.data.get((service, user))

    def set_password(self, service, user, value):
        self.data[(service, user)] = value

    def delete_password(self, service, user):
        del self.data[(service, user)]


@pytest.fixture
def os_keyring(monkeypatch):
    from taxreturn.core import keystore

    kr = MemoryKeyring()
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    return kr
