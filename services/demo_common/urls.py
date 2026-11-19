"""Catalog や AgentCard が返した URL の検証。許可した Kong のホストと、決まったパスの接頭辞だけを許す。

- 既定は、https と 443 だけを許す。
- 環境変数 ALLOW_INSECURE_HTTP=true のときは、http と任意のポートも許す（compose 内の Kong に、http で届くローカル用）。
  ホストの許可リスト（ALLOWED_KONG_HOSTS）は、そのまま効く。
"""
import os
from urllib.parse import urlparse


class UrlNotAllowed(Exception):
    pass


def allowed_hosts() -> set[str]:
    return {h.strip().lower() for h in os.environ.get("ALLOWED_KONG_HOSTS", "").split(",") if h.strip()}


def insecure_http_allowed() -> bool:
    return os.environ.get("ALLOW_INSECURE_HTTP", "").strip().lower() in ("1", "true", "yes")


def validate_kong_url(url: str, path_prefix: str) -> str:
    p = urlparse(url)
    hosts = allowed_hosts()
    insecure = insecure_http_allowed()
    if p.scheme not in (("https", "http") if insecure else ("https",)):
        raise UrlNotAllowed(f"許可されていないスキーム: {p.scheme}")
    if p.username or p.password:
        raise UrlNotAllowed("userinfo を含む URL は許可しない")
    if not hosts or (p.hostname or "").lower() not in hosts:
        raise UrlNotAllowed(f"許可されていないホスト: {p.hostname}")
    if not insecure and p.port not in (None, 443):
        raise UrlNotAllowed(f"許可されていないポート: {p.port}")
    if not p.path.startswith(path_prefix):
        raise UrlNotAllowed(f"許可されていないパス: {p.path}")
    return url.rstrip("/")
