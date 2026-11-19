"""テストの共通部品。"""
import sys


def forget(*modules: str) -> None:
    """モジュールを、読み込み前の状態に戻す。設定は読み込み時に決まるため、環境変数を変えて読み込み直すときに使う。
    sys.modules からの削除だけでは、親パッケージの属性に古いモジュールが残り、`from . import x` が、それを拾ってしまう。属性も消す。"""
    for name in modules:
        sys.modules.pop(name, None)
        parent, _, child = name.rpartition(".")
        pkg = sys.modules.get(parent)
        if pkg is not None and hasattr(pkg, child):
            delattr(pkg, child)
