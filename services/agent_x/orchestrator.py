"""Agent X のオーケストレーション。質問を分解し、Catalog から Agent を発見して A2A で呼び、回答を統合する。

処理:
  1. 利用者の委任 token (T1。Kong が T0 を OBO で交換したもの、X-Exchanged-Token) を受け取る (リクエスト単位。保存・ログ出力しない)
  2. Catalog (SPAT) から、デモ用の Agent を発見する。接続先 (Kong の URL) は、許可したホストとパスで検証する
  3. LLM が、質問に必要な Agent だけを選ぶ (各 Agent を function として提示)
  4. 選んだ Agent を、並列に呼ぶ (Authorization: Bearer T1)。まず Kong 経由で AgentCard を取り、カードの接続先 (検証する) へ送る
     A2A のバージョンは、呼び出し元の指定 (0.3 / 1.0、既定 1.0)。1.0 は SendMessage、0.3 は message/send
  5. 1つの Agent が失敗 (403 の権限不足、タイムアウトなど) しても、成功した結果で部分回答する。失敗の理由は区別して返す
  6. LLM が、結果と、取得できなかった理由を、1つの回答にまとめる

応答は、JSON の文字列: {"answer": "...", "agents": [{"agent", "status", "text", "reason"}]}
  status: ok / denied (業務権限なし) / unauthorized (token 不正) / timeout / error
"""
import asyncio
import time
import json
import logging
import os
import re
import uuid

import httpx
from demo_common.catalog import Catalog, CatalogError
from demo_common.llm import Llm, LlmBlocked, LlmError
from demo_common.tls import verify_context
from demo_common.urls import UrlNotAllowed, validate_kong_url

log = logging.getLogger("agent-x")
logging.basicConfig(level=logging.INFO)

A2A_TIMEOUT = float(os.environ.get("A2A_TIMEOUT_SECONDS", "60"))
MAX_AGENT_TEXT = 4000
MAX_DELEGATIONS = 3      # 1要求で、Agent へ委譲できる総数 (各 Agent へは、1要求で1回まで)
MAX_DELEGATE_QUESTION = 2000   # 各 Agent へ渡す質問の最大文字数

PLAN_SYSTEM = (
    "あなたは、複数の専門Agentに質問を振り分けて回答を統合するオーケストレーターです。"
    "利用者の質問に必要な専門Agentだけを、関数として呼び出してください。"
    "各関数には、その Agent が回答すべき内容を、具体的な質問文として渡してください。"
    "どの専門Agentも必要ない場合は、関数を呼ばずに、そのまま回答してください。"
)
FINAL_SYSTEM = (
    "あなたは、複数の専門Agentの結果を、利用者向けの1つの回答にまとめます。日本語で簡潔に書いてください。"
    "取得できた情報だけを根拠にし、推測で補わないでください。"
    "取得できなかった項目がある場合は、その理由 (権限不足、時間切れなど) を、回答の最後に区別して明記してください。"
)

_catalog: Catalog | None = None
_llm: Llm | None = None


def a2a_text(result: dict) -> str:
    # v1.0: result = {"message": {...}} / {"task": {...}}。v0.3: result が Message / Task そのもの (kind で区別)
    msg = result.get("message") or (result if result.get("kind") == "message" else {})
    parts = msg.get("parts") or []
    task = result.get("task") or (result if result.get("kind") == "task" else {})
    if not parts:
        for art in task.get("artifacts", []):
            parts += art.get("parts", [])
    return "\n".join(p.get("text", "") for p in parts if "text" in p)[:MAX_AGENT_TEXT]


TERMINAL_STATES = {"completed", "failed", "canceled", "rejected"}


def task_of(result: dict) -> dict:
    return result.get("task") or (result if result.get("kind") == "task" else {})


def task_state(task: dict) -> str:
    """v1.0 は TASK_STATE_WORKING、v0.3 は working。小文字の短い名前にそろえる。"""
    return str((task.get("status") or {}).get("state", "")).replace("TASK_STATE_", "").replace("-", "_").lower()


def card_endpoint(card: dict, version: str) -> str:
    """AgentCard から、JSON-RPC の接続先を読む。v0.3 は url、v1.0 は supportedInterfaces (JSONRPC)。"""
    if version == "0.3":
        return card.get("url", "")
    for i in card.get("supportedInterfaces", []):
        if i.get("protocolBinding") == "JSONRPC":
            return i.get("url", "")
    return ""


def rpc_body(question: str, version: str) -> dict:
    if version == "0.3":
        return {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send", "params": {
            "message": {"kind": "message", "messageId": str(uuid.uuid4()), "role": "user",
                        "parts": [{"kind": "text", "text": question}]}}}
    return {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "SendMessage", "params": {
        "message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": question}]},
        # returnImmediately: Task を返す Agent (長時間タスク) は、完了を待たず、Task を受け付けた時点で返す。Message だけを返す Agent には影響しない
        "configuration": {"returnImmediately": True}}}


BODY_EXCERPT_MAX = 500


def http_failure(r: httpx.Response, out: dict) -> bool:
    """401 / 403 / その他の非 200 を、out へ書く。失敗なら True。
    非 200 のときは、HTTP ステータスと応答本文 (500 字まで) を、画面に出すため out に残す (http_status、response_body)。
    本文は、LLM に渡す reason には入れない。"""
    if r.status_code != 200:
        out["http_status"] = r.status_code
        out["response_body"] = r.text[:BODY_EXCERPT_MAX]
    if r.status_code == 403:
        code = ""
        try:
            code = r.json().get("error", "")
        except ValueError:
            pass
        out.update(status="denied", reason="この利用者には、この情報を取得する権限がない" + (f" ({code})" if code else ""))
    elif r.status_code == 401:
        out.update(status="unauthorized", reason="認証 (token) が受け付けられなかった。再認証が必要")
    elif r.status_code != 200:
        out["reason"] = f"HTTP {r.status_code}"
    else:
        return False
    return True


async def call_agent(agent: dict, question: str, t1: str, correlation_id: str, version: str = "1.0") -> dict:
    t_start = time.monotonic()
    out = await _call_agent(agent, question, t1, correlation_id, version)
    out["elapsed_ms"] = int((time.monotonic() - t_start) * 1000)
    return out


async def _call_agent(agent: dict, question: str, t1: str, correlation_id: str, version: str) -> dict:
    out = {"agent": agent["domain"], "name": agent["name"], "status": "error", "text": "", "reason": "", "a2a_version": version,
           "url_source": agent.get("url_source")}  # 接続先の出どころ: catalog (supported_interfaces) か convention (規約で組み立て)
    try:
        base = validate_kong_url(agent["url"], "/agents/")
    except UrlNotAllowed as e:
        out["reason"] = f"接続先が許可されていない: {e}"
        return out
    headers = {"Authorization": f"Bearer {t1}", "A2A-Version": version, "Content-Type": "application/json",
               "X-Correlation-ID": correlation_id}
    try:
        async with httpx.AsyncClient(timeout=A2A_TIMEOUT, verify=verify_context(), follow_redirects=False) as c:
            # 1. Kong 経由で AgentCard を取り、接続先を読む (Kong の ai-a2a-proxy が url を Kong の URL へ書き換える)
            rc = await c.get(base + "/.well-known/agent-card.json", headers=headers)
            if http_failure(rc, out):
                out["reason"] = "AgentCard の取得に失敗: " + out["reason"]
                return out
            try:
                endpoint = card_endpoint(rc.json(), version)
            except ValueError:
                out["reason"] = "AgentCard が JSON ではない"
                return out
            try:  # カードの値も、許可した Kong のホストとパスだけを許す (任意の URL へ token を送らない)
                url = validate_kong_url(endpoint, "/agents/")
            except UrlNotAllowed as e:
                out["reason"] = f"AgentCard の接続先が許可されていない ({endpoint[:80]}): {e}"
                out["card_url"] = endpoint[:200]
                return out
            out["card_url"] = url
            # 2. その接続先へ、メッセージを送る
            r = await c.post(url + "/", json=rpc_body(question, version), headers=headers)
    except httpx.TimeoutException:
        out.update(status="timeout", reason="応答が時間内に返らなかった")
        return out
    except httpx.HTTPError as e:
        out["reason"] = f"通信エラー: {type(e).__name__}"
        return out
    if http_failure(r, out):
        return out
    try:
        j = r.json()
    except ValueError:
        out["reason"] = "応答が JSON ではない"
        return out
    if "error" in j:  # HTTP 200 でも、JSON-RPC のエラーは失敗として扱う
        e = j["error"]
        out["reason"] = f"A2A エラー: {e.get('message', '')[:200]}"
        return out
    result = j.get("result", {})
    task = task_of(result)
    state = task_state(task) if task else ""
    if task and state not in TERMINAL_STATES:
        # 未完了の Task (長時間タスク)。失敗ではない。Task の ID と状態を返し、利用者は、画面から Kong の /agents/<ドメイン> で、進捗の照会・購読・取消をする
        out.update(status="working", text=f"Task を受け付けた (状態: {state or 'unknown'})。完了までに時間がかかる。",
                   task={"id": task.get("id", ""), "state": state, "domain": agent["domain"]})
        return out
    if task and state in ("failed", "rejected", "canceled"):
        msg = " ".join(p.get("text", "") for p in ((task.get("status") or {}).get("message") or {}).get("parts", []) if "text" in p)
        out["reason"] = f"Task が {state}: {msg}"[:300]
        out["task"] = {"id": task.get("id", ""), "state": state, "domain": agent["domain"]}
        return out
    text = a2a_text(result)
    if not text:
        out["reason"] = "空の応答"
        return out
    out.update(status="ok", text=text)
    meta = (result.get("message") or result).get("metadata") or {}
    if meta.get("token_trace"):
        out["token_trace"] = meta["token_trace"]  # 画面での可視化用 (claim のみ。token 本体は含まれない)
    if meta.get("timing"):
        out["adapter_timing"] = meta["timing"]
    return out


def fn_name(domain: str) -> str:
    return "ask_" + re.sub(r"[^a-zA-Z0-9_]", "_", domain)


async def orchestrate(question: str, t1: str, correlation_id: str, version: str = "1.0") -> dict:
    global _catalog, _llm
    _catalog = _catalog or Catalog()
    _llm = _llm or Llm()
    t_all = time.monotonic()
    ms = lambda t: int((time.monotonic() - t) * 1000)
    timings = {}
    t = time.monotonic()
    agents = await _catalog.list_agents()
    timings["discover_ms"] = ms(t)
    if not agents:
        return {"answer": "", "agents": [], "error": "Catalog に、利用できる Agent が登録されていない"}
    by_fn = {fn_name(a["domain"]): a for a in agents}
    tools = [{"type": "function", "function": {
        "name": fn_name(a["domain"]),
        "description": f"{a['name']}: {a['description']}",
        "parameters": {"type": "object", "properties": {"question": {"type": "string", "description": "この Agent への質問"}},
                       "required": ["question"]}}} for a in agents]
    messages = [{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": question}]
    t = time.monotonic()
    plan = await _llm.chat(messages, tools)
    timings["plan_ms"] = ms(t)
    if not plan.tool_calls:
        return {"answer": plan.content or "", "agents": [], "timings": {**timings, "total_ms": ms(t_all)}}

    jobs, order, delegated = [], [], set()
    for c in plan.tool_calls:
        agent = by_fn.get(c.function.name)
        if not agent or agent["domain"] in delegated or len(order) >= MAX_DELEGATIONS:
            continue  # 候補にない Agent、同じ Agent への2回目以降、総数の上限を超える委譲は、実行しない
        delegated.add(agent["domain"])
        try:
            args = json.loads(c.function.arguments or "{}")
        except ValueError:
            args = {}
        q = (args.get("question") if isinstance(args, dict) else None) or question  # LLM が object 以外を返しても落とさない
        q = str(q)[:MAX_DELEGATE_QUESTION]
        order.append(c)
        jobs.append(call_agent(agent, q, t1, correlation_id, version))
    t = time.monotonic()
    results = await asyncio.gather(*jobs)
    timings["agents_ms"] = ms(t)  # 並列に呼ぶので、最も遅い Agent の時間 (壁時計)

    messages.append({"role": "assistant", "content": plan.content, "tool_calls": [
        {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
        for c in order]})
    for c, res in zip(order, results):
        content = res["text"] if res["status"] in ("ok", "working") else f"[取得できなかった: {res['status']}] {res['reason']}"
        messages.append({"role": "tool", "tool_call_id": c.id, "content": content})
    messages[0] = {"role": "system", "content": FINAL_SYSTEM}
    t = time.monotonic()
    final = await _llm.chat(messages)
    timings["final_ms"] = ms(t)
    answer = (final.content or "").rstrip()
    # 取得できなかった項目と、その理由 (権限不足、時間切れなど) は、LLM に任せず、コードで確実に追記する
    missing = [r for r in results if r["status"] not in ("ok", "working")]
    if missing:
        label = {"denied": "権限なし", "unauthorized": "認証エラー (再認証が必要)", "timeout": "時間切れ", "error": "取得エラー"}
        lines = [f"- {r['name']}: {label.get(r['status'], r['status'])}（{r['reason']}）" for r in missing]
        answer += "\n\n【取得できなかった情報】\n" + "\n".join(lines)
    return {"answer": answer, "agents": list(results), "timings": {**timings, "total_ms": ms(t_all)}}
