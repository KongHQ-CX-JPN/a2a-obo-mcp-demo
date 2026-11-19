"""A2A (SendMessage) → T1 検証済みの利用者で、ドメイン Agent の処理 (domain.py) を同一プロセスで実行 → A2A の Message。
OBO (T1 → T2) は Kong が行う。Agent は、Kong が交換した T2 (X-Exchanged-Token) を、検証せず、MCP の呼び出しに使う。"""
import logging
import time
import uuid

from a2a.helpers.proto_helpers import new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.types.a2a_pb2 import Role
from a2a.utils.errors import A2AError, InternalError, InvalidParamsError

from demo_common.trace import token_summary

from . import domain
from .config import Settings

log = logging.getLogger("domain-agent")
MAX_QUESTION_CHARS = 4000


class DomainExecutor(AgentExecutor):
    def __init__(self, s: Settings):
        self.s = s

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        state = context.call_context.state
        t1, t2, claims = state.get("bearer"), state.get("exchanged"), state.get("claims")
        headers = state.get("headers", {})
        if not t1 or not t2 or not claims:  # ミドルウェアで検証済みのはず。到達しない想定
            raise InvalidParamsError("認証済みの token がない")

        question = context.get_user_input().strip()
        if not question:
            raise InvalidParamsError("質問が空")
        if len(question) > MAX_QUESTION_CHARS:
            raise InvalidParamsError("質問が長すぎる")

        correlation_id = headers.get("x-correlation-id") or str(uuid.uuid4())
        message_id = context.message.message_id if context.message else ""
        log.info("SendMessage domain=%s correlation_id=%s a2a_message_id=%s", self.s.domain, correlation_id, message_id)

        t_run = time.monotonic()
        result = await domain.handle(question, t2, correlation_id)
        domain_ms = int((time.monotonic() - t_run) * 1000)
        if result.get("status") != "ok":
            kind = result.get("error_type", "agent_error")
            log.warning("Agent returned error: %s", kind)
            raise InternalError(result.get("message", "Agent がエラーを返した"), {"error_type": kind})

        msg = new_text_message(result.get("answer", ""), role=Role.ROLE_AGENT)
        # 可視化用: 検証した T1 と、Kong が OBO で交換した T2 の claim (token 本体は載せない)、処理の所要時間
        msg.metadata.update({"token_trace": {"t1_received": token_summary(t1), "t2": token_summary(t2)},
                             "timing": {"domain_ms": domain_ms}})
        await event_queue.enqueue_event(msg)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise A2AError("同期の Message のみを扱うため、cancel は対象外")
