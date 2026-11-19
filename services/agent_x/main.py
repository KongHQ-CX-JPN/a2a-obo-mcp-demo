"""Agent X の A2A サーバー (A2A v1.0 と v0.3 の JSON-RPC)。起動: uvicorn agent_x.main:app

ブラウザ (T0) → Kong /agent-x (T0 を検証し、OBO で T1 に交換) → ここ。
ここでは、自分宛の T0 (Authorization) を検証し、T1 (X-Exchanged-Token) で Kong の /agents/* を呼ぶ。
"""
import logging

from a2a.server.request_handlers import DefaultRequestHandler

from demo_common.a2a_server import create_app, make_card
from demo_common.auth import TokenValidator
from demo_common.taskstore import OwnerScopedTaskStore

from . import config
from .executor import AgentXExecutor

logging.basicConfig(level=logging.INFO)

S = config.load()
validator = TokenValidator(S.tenant_id, S.agent_x_client_id, S.required_scope)
card = make_card("Agent X", "質問を分解し、専門Agent (天気・IPO・決算) を Catalog から発見して A2A で呼び、回答を統合するオーケストレーター。",
                 config.SKILL, S.public_url)
handler = DefaultRequestHandler(agent_executor=AgentXExecutor(S), task_store=OwnerScopedTaskStore(), agent_card=card)
app = create_app(card, handler, validator, S.public_url, require_exchanged=True)
