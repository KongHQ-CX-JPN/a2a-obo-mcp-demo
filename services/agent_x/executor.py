"""A2A (SendMessage) → Agent X のオーケストレーション → A2A の Message。

応答の Message は、text part に JSON の文字列を入れる (形は services/API.md)。
 {"answer", "agents": [...], "correlation_id", "a2a_version", "user", "token_trace": {"t0", "t1"}, "timings": {...}}
委譲先の Agent の A2A バージョンは、リクエストの message.metadata.a2a_version、なければ A2A-Version ヘッダー (0.3 / 1.0、既定 1.0)。
"""
import json
import logging
import time
import uuid

from a2a.helpers.proto_helpers import new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.types.a2a_pb2 import Role
from a2a.utils.errors import A2AError, InternalError, InvalidParamsError

from demo_common.catalog import CatalogError
from demo_common.llm import LlmBlocked, LlmError
from demo_common.trace import token_summary
from demo_common.urls import UrlNotAllowed

from . import orchestrator
from .config import Settings
from .shape import map_agent, plain

log = logging.getLogger("agent-x")
MAX_QUESTION = 2000


def requested_version(context: RequestContext, headers: dict) -> str:
    v = ""
    if context.message is not None and context.message.HasField("metadata"):
        v = str(dict(context.message.metadata).get("a2a_version", "") or "")
    v = (v or headers.get("a2a-version", "") or "1.0").strip()
    return "0.3" if v.startswith("0.3") else "1.0"


class AgentXExecutor(AgentExecutor):
    def __init__(self, s: Settings):
        self.s = s

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        state = context.call_context.state
        t0, t1, claims = state.get("bearer"), state.get("exchanged"), state.get("claims")
        headers = state.get("headers", {})
        if not t0 or not t1 or not claims:  # ミドルウェアで検証済みのはず。到達しない想定
            raise InvalidParamsError("認証済みの token がない")
        question = context.get_user_input().strip()
        if not question or len(question) > MAX_QUESTION:
            raise InvalidParamsError(f"質問は 1〜{MAX_QUESTION} 文字")
        version = requested_version(context, headers)
        cid = headers.get("x-correlation-id") or str(uuid.uuid4())
        log.info("SendMessage correlation_id=%s a2a_version=%s", cid, version)

        t_start = time.monotonic()
        try:
            result = await orchestrator.orchestrate(question, t1, cid, version)
        except (CatalogError, UrlNotAllowed) as e:
            result = {"answer": "", "agents": [], "error": f"Agent を発見できなかった: {e}"}
        except LlmBlocked as e:
            result = {"answer": "", "agents": [], "error": f"Kong のガードレールが、LLM への入出力を遮断した: {e}"}
        except Exception as e:  # noqa: BLE001  token 値を含み得る例外の本文は返さない
            log.exception("agent x failed")
            result = {"answer": "", "agents": [], "error": f"内部エラー: {type(e).__name__}" + (f" ({e})" if isinstance(e, LlmError) else "")}
        if result.get("error"):
            raise InternalError(str(result["error"])[:300], {"error_type": "agent_x_error", "correlation_id": cid})

        out = {"answer": result.get("answer", ""), "agents": [map_agent(a) for a in result.get("agents", [])],
               "correlation_id": cid, "a2a_version": version, "user": claims.get("preferred_username") or claims.get("name"),
               # トークン交換の可視化: 検証した T0 と、Kong が OBO で交換した T1 の claim (token 本体は含まない)
               "token_trace": {"t0": token_summary(t0), "t1": token_summary(t1)},
               # 遅延の可視化: 段階ごとの所要時間 (ミリ秒)。agent_x は、オーケストレーションの内訳
               "timings": {"agent_x": plain(result.get("timings")), "request": {"total_ms": int((time.monotonic() - t_start) * 1000)}}}
        log.info("ok cid=%s agents=%s", cid, [(a["id"], a["status"]) for a in out["agents"]])
        msg = new_text_message(json.dumps(out, ensure_ascii=False), role=Role.ROLE_AGENT)
        await event_queue.enqueue_event(msg)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise A2AError("同期の Message のみを扱うため、cancel は対象外")
