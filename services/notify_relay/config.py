"""notify-relay の設定。Webhook の受信と、画面への SSE 配信だけを担う。"""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    user_audience: str         # 画面の利用者の token (T0) の audience。登録・購読・照会で検証する (Agent X の API と同じ)
    user_scope: str            # 利用者の token に必要な scope
    notify_audience: str       # 通知専用 API (Entra) の client ID。Webhook の送信元 (ドメイン Agent) の token の audience
    notify_role: str = "notify.send"
    internal_url: str = "http://notify-relay:8080"   # 送信元 (ドメイン Agent) から届く、このサービスの URL。通知先 (hookUrl) の元になる
    registration_ttl: float = 3600
    max_body: int = 64 * 1024
    keepalive_seconds: float = 15


def load() -> Settings:
    return Settings(
        tenant_id=os.environ["ENTRA_TENANT_ID"],
        user_audience=os.environ["ENTRA_AGENT_X_CLIENT_ID"],
        user_scope=os.environ.get("AGENT_X_REQUIRED_SCOPE", "agent-x.invoke"),
        notify_audience=os.environ.get("ENTRA_NOTIFY_API_CLIENT_ID", ""),
        internal_url=os.environ.get("NOTIFY_INTERNAL_URL", "http://notify-relay:8080").rstrip("/"),
    )
