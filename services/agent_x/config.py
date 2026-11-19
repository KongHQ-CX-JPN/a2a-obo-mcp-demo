"""Agent X の設定。検証するのは、自分宛の T0 (Authorization。ブラウザの委任 token)。
Kong が OBO で交換した T1 (X-Exchanged-Token) は、検証せず、Kong の /agents/* を呼ぶときに Bearer として渡すだけ。
Agent X が持つ資格情報は、Kong の /llm を呼ぶためのもの (Entra のクライアント資格情報。demo_common/service_token.py)。"""
import os
from dataclasses import dataclass

from demo_common.a2a_server import EXCHANGED_HEADER, public_base_url

SKILL = {"id": "orchestrate-agents", "name": "専門Agentへの振り分けと回答の統合", "tags": ["orchestrator"],
         "description": "質問に必要な専門Agent (天気・IPO・決算) を、Catalog から発見して A2A で並列に呼び、結果を1つの回答にまとめる。",
         "examples": ["明日の東京の天気と、直近のIPO予定を教えて"]}


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    agent_x_client_id: str        # T0 の audience (Agent X の API)
    public_url: str               # AgentCard に載せる URL (Host がないときの fallback)
    required_scope: str = "agent-x.invoke"
    exchanged_header: str = EXCHANGED_HEADER   # Kong が OBO で交換した T1 を入れるヘッダー (Kong の upstream_access_token_header)


def load() -> Settings:
    return Settings(
        tenant_id=os.environ["ENTRA_TENANT_ID"],
        agent_x_client_id=os.environ["ENTRA_AGENT_X_CLIENT_ID"],
        public_url=f"{public_base_url()}/agent-x",
        required_scope=os.environ.get("AGENT_X_REQUIRED_SCOPE", "agent-x.invoke"),
    )
