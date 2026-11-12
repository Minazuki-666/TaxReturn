"""API キーの保存先（OS の資格情報ストア）。

Windows は資格情報マネージャー、macOS はキーチェーンに保存する（keyring パッケージ）。
データフォルダの config.json に平文で置くと、フォルダごとクラウドに同期・共有されたときにキーも広まるため。
使えない環境（Linux で Secret Service がないなど）では None / False を返し、呼び出し側が config.json に保存する。

キーは提供元（anthropic・openai など）ごとに 1 つで、データフォルダが変わっても同じものを使う。
"""

from __future__ import annotations

SERVICE = "TaxReturn"


def _keyring():
    """使える keyring を返す。使えなければ None。"""
    try:
        import keyring
        from keyring.backends import fail
    except ImportError:
        return None
    try:
        kr = keyring.get_keyring()
    except Exception:  # noqa: BLE001
        return None
    if isinstance(kr, fail.Keyring):
        return None
    try:  # 鍵の保存先が 1 つもない組み合わせ（chainer の中身が空）も使えない扱い
        from keyring.backends import chainer

        if isinstance(kr, chainer.ChainerBackend) and not kr.backends:
            return None
    except ImportError:
        pass
    return kr


def available() -> bool:
    return _keyring() is not None


def get_key(pid: str) -> str | None:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(SERVICE, pid) or None
    except Exception:  # noqa: BLE001  ロック中・拒否などは「ない」扱い
        return None


def set_key(pid: str, value: str | None) -> bool:
    """キーを保存する（None や空なら消す）。OS の資格情報ストアに保存できたら True。"""
    kr = _keyring()
    if kr is None:
        return False
    try:
        if value:
            kr.set_password(SERVICE, pid, value)
        else:
            try:
                kr.delete_password(SERVICE, pid)
            except Exception:  # noqa: BLE001  もともとない
                pass
        return True
    except Exception:  # noqa: BLE001
        return False
