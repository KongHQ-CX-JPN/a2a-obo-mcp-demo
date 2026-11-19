"""ドメイン Agent の A2A サーバー (A2A v1.0 と v0.3 の JSON-RPC)。起動: uvicorn domain_agent.main:app

- weather / ipo / earnings は、同期の Message のみ (text、非 streaming)。Task 機能は宣言しない。report だけ、Task・SSE・Push 通知 (v1.0 のみ) を宣言する
- Task の所有者は、検証済みの tid:oid (demo_common/owner.py)。取消・購読・照会・通知先の設定は、所有者だけ (handler.py)
- すべての要求で T1 (Authorization の Bearer。このドメイン Agent の API 向け) を検証する。IPO は、グループ (ENTRA_IPO_GROUP_ID) も確認する
"""
import logging

from a2a.server.request_handlers import DefaultRequestHandler

from demo_common.a2a_server import create_app, make_card
from demo_common.auth import TokenValidator
from demo_common.service_token import service_token_provider
from demo_common.taskstore import OwnerScopedTaskStore

from . import config
from .executor import DomainExecutor
from .handler import GuardedHandler
from .push import NotifyUrlPolicy, QueuedPushSender, ValidatingPushConfigStore
from .report import ReportExecutor

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("domain-agent")

S = config.load()
validator = TokenValidator(S.tenant_id, S.adapter_client_id, S.required_scope,
                           group_required=(S.domain == "ipo"), group_id=S.ipo_group_id)
card = make_card(S.card_name, S.card_description, S.skill, S.public_url, S.long_running)

if S.long_running:
    # Task・SSE・Push 通知。メモリのみ (1 レプリカ・1 プロセスに固定すること。再起動で Task と実行中の処理は失われる)
    task_store = OwnerScopedTaskStore(retention_seconds=S.task_retention_seconds)
    policy = NotifyUrlPolicy(set(S.notify_allowed_hosts), S.notify_path_prefix)
    push_store = ValidatingPushConfigStore(policy)
    # Agent 自身 (Entra のクライアント資格情報) の token。通知専用 API (Entra) 宛。利用者の T1 / T2 ではない
    push_sender = QueuedPushSender(push_store, policy, service_token_provider("ENTRA_NOTIFY_API_CLIENT_ID"))
    handler = GuardedHandler(
        agent_executor=ReportExecutor(S), task_store=task_store, agent_card=card, push_config_store=push_store, push_sender=push_sender,
        max_active_per_owner=S.max_active_per_owner, max_active_total=S.max_active_total,
        max_streams_per_owner=S.max_streams_per_owner, max_streams_total=S.max_streams_total, dedupe_seconds=S.task_retention_seconds)
else:
    handler = DefaultRequestHandler(agent_executor=DomainExecutor(S), task_store=OwnerScopedTaskStore(), agent_card=card)

# report は、MCP を呼ばないので、OBO で交換した T2 は要らない
app = create_app(card, handler, validator, S.public_url, require_exchanged=not S.long_running)
