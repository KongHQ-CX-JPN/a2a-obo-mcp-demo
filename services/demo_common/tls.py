"""Kong への TLS 接続の検証設定。

検証は無効にしない。Kong の証明書が、公開 CA ではない CA で署名されている場合は、
その CA の証明書 (PEM) を、環境変数 KONG_CA_BUNDLE (ファイルのパス) で指定する。
"""
import os
import ssl


def verify_context() -> ssl.SSLContext:
    ca = os.environ.get("KONG_CA_BUNDLE", "")
    if ca and os.path.exists(ca):
        return ssl.create_default_context(cafile=ca)
    return ssl.create_default_context()
