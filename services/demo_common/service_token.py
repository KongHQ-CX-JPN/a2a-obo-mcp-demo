"""Entra のクライアント資格情報 (アプリの token)。Agent が Kong の API を呼ぶための、アプリの資格情報。

- `/llm` を呼ぶ token: audience は ENTRA_LLM_API_CLIENT_ID
- 通知 (Webhook) を送る token: audience は ENTRA_NOTIFY_API_CLIENT_ID
どちらも、呼び出し元のアプリは、ENTRA_AGENT_CLIENT_ID と ENTRA_AGENT_CLIENT_SECRET (環境変数。ファイルには書かない)。
token は azure-identity が、期限までキャッシュする。例外の本文には token が含まれ得るため、呼び出し側で、型名だけを記録する。
"""
import os
from collections.abc import Awaitable, Callable

from azure.identity.aio import ClientSecretCredential


class ServiceTokenError(Exception):
    pass


def service_token_provider(audience_env: str) -> Callable[[], Awaitable[str]]:
    """audience_env: audience (client ID) を持つ環境変数の名前。呼ぶたびに、有効な token (キャッシュ済み) を返す。"""
    holder: dict = {}

    async def provider() -> str:
        if "cred" not in holder:
            tenant, cid, secret = (os.environ.get(k, "") for k in ("ENTRA_TENANT_ID", "ENTRA_AGENT_CLIENT_ID", "ENTRA_AGENT_CLIENT_SECRET"))
            aud = os.environ.get(audience_env, "")
            if not (tenant and cid and secret and aud):
                raise ServiceTokenError(f"ENTRA_TENANT_ID / ENTRA_AGENT_CLIENT_ID / ENTRA_AGENT_CLIENT_SECRET / {audience_env} が設定されていない")
            holder["cred"], holder["scope"] = ClientSecretCredential(tenant, cid, secret), f"api://{aud}/.default"
        try:
            return (await holder["cred"].get_token(holder["scope"])).token
        except Exception as e:  # noqa: BLE001  token・secret を含み得る例外の本文は、返さない
            raise ServiceTokenError(f"token を取得できなかった: {type(e).__module__}.{type(e).__name__}") from None

    return provider
