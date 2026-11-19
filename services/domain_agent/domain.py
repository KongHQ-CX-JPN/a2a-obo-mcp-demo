"""ドメイン Agent (天気 / IPO / 決算) の処理。同一プロセスで呼ばれる (A2A の executor が呼ぶ)。

環境変数 DEMO_DOMAIN (weather | ipo | earnings) で、担当を切り替える。同じコードを3つの Agent として動かす。

処理:
  1. Kong が OBO で交換した委任 token (T2、X-Exchanged-Token) を受け取る (リクエスト単位。保存・ログ出力しない)
  2. Catalog から MCP サーバの接続先 (Kong の URL) を発見し、許可した URL か検証する
  3. MCP: initialize → tools/list → (承認済みの tool か照合) → tools/call
  4. LLM で、質問から tool の引数を決め、結果から回答を作る。実行前に、引数を、コードで検証する (schema・日付範囲・件数など)。
     tool call の総数は、ラウンド数ではなく、MAX_TOOL_CALLS で制限する (1ラウンドに複数の tool call があっても、総数を超えない)

結果は、常に dict (ok か error)。executor が、A2A の応答 / エラーへ変換する。
"""
import logging
import os
import time

from demo_common.catalog import Catalog, CatalogError
from demo_common.llm import Llm
from demo_common.mcp_client import McpAuthError, describe, mcp_session
from demo_common.tool_validation import InvalidToolInput, validate_tool_args
from demo_common.urls import UrlNotAllowed

from .config import DOMAINS

log = logging.getLogger("domain-agent")

DOMAIN = os.environ.get("DEMO_DOMAIN", "")
CFG = DOMAINS.get(DOMAIN)
MAX_ROUNDS = 3        # LLM の推論の回数
MAX_TOOL_CALLS = 3    # tool call の総数 (検証で却下した提案も数える。入力の訂正は、この中で行う)
MAX_TOOL_CHARS = 6000

_catalog: Catalog | None = None
_llm: Llm | None = None


def err(kind: str, message: str) -> dict:
    return {"status": "error", "error_type": kind, "message": message}


def to_openai_tool(t) -> dict:
    return {"type": "function", "function": {"name": t.name, "description": t.description or "",
                                             "parameters": t.inputSchema or {"type": "object", "properties": {}}}}


async def run(question: str, t2: str, correlation_id: str) -> dict:
    global _catalog, _llm
    _catalog = _catalog or Catalog()
    _llm = _llm or Llm()
    remote = await _catalog.mcp_remote(CFG["mcp"].replace("a2a-demo-", os.environ.get("CATALOG_MCP_NAME_PREFIX", "a2a-demo-"), 1))
    extra = {"X-Correlation-ID": correlation_id} if correlation_id else {}
    calls: list[dict] = []
    async with mcp_session(remote["url"], t2, extra) as session:
        tools = (await session.list_tools()).tools
        names = {t.name for t in tools}
        if not names or not names <= CFG["tools"]:
            return err("config_mismatch", f"MCP の tool が、承認済みの定義と一致しない: {sorted(names)}")
        messages = [{"role": "system", "content": CFG["system"]}, {"role": "user", "content": question}]
        oa_tools = [to_openai_tool(t) for t in tools]
        schemas = {t.name: t.inputSchema for t in tools}
        proposed, exceeded = 0, False
        for _ in range(MAX_ROUNDS):
            msg = await _llm.chat(messages, oa_tools)
            if not msg.tool_calls:
                # tool を呼んだのに 1 つも成功していないなら、LLM が文章を返しても、データは取れていない。失敗として上流に返す
                if calls and not any(c["ok"] for c in calls):
                    return {**err("tool_failed", "MCP の tool が 1 つも成功しなかった"), "answer": msg.content or "", "tool_calls": calls}
                return {"status": "ok", "answer": msg.content or "", "tool_calls": calls}
            messages.append({"role": "assistant", "content": msg.content, "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in msg.tool_calls]})
            for c in msg.tool_calls:
                started = time.monotonic()
                proposed += 1
                if proposed > MAX_TOOL_CALLS:
                    exceeded = True
                    text, ok = "tool の呼び出しの上限に達したため、実行しなかった", False
                elif c.function.name not in CFG["tools"]:
                    text, ok = f"未承認の tool: {c.function.name}", False
                else:
                    try:
                        args = validate_tool_args(c.function.name, c.function.arguments, schemas.get(c.function.name))
                        res = await session.call_tool(c.function.name, args)
                        text = "\n".join(p.text for p in res.content if getattr(p, "text", None))[:MAX_TOOL_CHARS]
                        ok = not res.isError
                    except InvalidToolInput as e:  # 実行せず、理由を LLM に返す (予算の範囲で、訂正できる)
                        text, ok = f"入力が不正なため、実行しなかった: {e}", False
                    except McpAuthError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        text, ok = f"tool 実行エラー: {type(e).__name__}", False
                calls.append({"tool": c.function.name, "ok": ok, "ms": int((time.monotonic() - started) * 1000)})
                messages.append({"role": "tool", "tool_call_id": c.id, "content": text})
            if exceeded:
                break
    return err("tool_loop_exceeded", "tool の呼び出しが規定の回数を超えた")


async def handle(question: str, t2: str, correlation_id: str) -> dict:
    """質問を処理して、ok か error の dict を返す (例外は、error に変換する。token 値を含み得る例外の本文は返さない)。"""
    if CFG is None or "mcp" not in CFG:
        return err("config", f"DEMO_DOMAIN が不正: {DOMAIN!r}")
    if not t2:
        return err("missing_credential", "委任 token (X-Exchanged-Token) がない。MCP を呼ばない")
    if not question:
        return err("bad_request", "質問が空")
    try:
        return await run(question, t2, correlation_id)
    except McpAuthError as e:
        return err("mcp_forbidden" if e.status == 403 else "mcp_unauthorized", str(e))
    except (CatalogError, UrlNotAllowed) as e:
        return err("discovery_failed", str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("domain agent failed")
        return err("internal", f"内部エラー: {describe(e)}")
