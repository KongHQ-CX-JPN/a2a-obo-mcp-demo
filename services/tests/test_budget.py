"""tool call と委譲の上限、実行前の検証 (LLM と MCP は、偽物)。実行: .venv/bin/python -m pytest tests -q"""
import asyncio
import importlib.util
import json
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def fresh(name, path):
    """テストごとに、モジュールの新しいコピーを読み込む (テストが差し替えるグローバルが、他のテストに残らないように)。"""
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_domain(monkeypatch, domain):
    monkeypatch.setenv("DEMO_DOMAIN", domain)     # CFG は、読み込み時の DEMO_DOMAIN で決まる
    return fresh("domain_agent.domain_fresh", "domain_agent/domain.py")


def load_agent_x(monkeypatch):
    for k, v in {"KONNECT_SPAT": "s", "KONG_INTERNAL_URL": "https://k"}.items():
        monkeypatch.setenv(k, v)
    return fresh("agent_x.orchestrator_fresh", "agent_x/orchestrator.py")


def call(i, name, args):
    return NS(id=f"c{i}", function=NS(name=name, arguments=args if isinstance(args, str) else json.dumps(args)))


class FakeLlm:
    def __init__(self, *msgs): self.msgs = list(msgs); self.n = 0
    async def chat(self, messages, tools=None, max_tokens=800):
        self.n += 1
        return self.msgs.pop(0) if self.msgs else NS(content="終わり", tool_calls=None)


@pytest.fixture()
def domain(monkeypatch):
    m = load_domain(monkeypatch, "ipo")
    executed = []
    schema = {"type": "object", "properties": {"query_limit": {"type": "integer"}}}

    class Session:
        async def list_tools(self):
            return NS(tools=[NS(name="get_upcoming_ipos", description="d", inputSchema=schema)])
        async def call_tool(self, name, args):
            executed.append((name, args))
            return NS(content=[NS(text="結果")], isError=False)

    @asynccontextmanager
    async def fake_session(url, bearer, extra=None):
        yield Session()

    async def mcp_remote(name): return {"url": "https://k/mcp/ipo"}
    m._catalog = NS(mcp_remote=mcp_remote)
    m.mcp_session = fake_session
    return m, executed


def test_total_tool_calls_are_capped_even_within_one_round(domain):
    m, executed = domain
    five = NS(content=None, tool_calls=[call(i, "get_upcoming_ipos", {"query_limit": 5}) for i in range(5)])
    m._llm = FakeLlm(five)
    r = asyncio.run(m.run("IPO は?", "t2", "cid"))
    assert len(executed) == m.MAX_TOOL_CALLS == 3          # 1 ラウンドに 5 件出されても、実行は 3 回まで
    assert r["status"] == "error" and r["error_type"] == "tool_loop_exceeded"


def test_invalid_arguments_are_not_executed_and_can_be_corrected(domain):
    m, executed = domain
    bad = NS(content=None, tool_calls=[call(0, "get_upcoming_ipos", {"query_limit": 999}), call(1, "get_upcoming_ipos", "{broken")])
    fixed = NS(content=None, tool_calls=[call(2, "get_upcoming_ipos", {"query_limit": 3})])
    m._llm = FakeLlm(bad, fixed)
    r = asyncio.run(m.run("IPO は?", "t2", "cid"))
    assert executed == [("get_upcoming_ipos", {"query_limit": 3})]   # 不正な 2 件は、MCP に送られない
    assert r["status"] == "ok" and [c["ok"] for c in r["tool_calls"]] == [False, False, True]


def test_unapproved_tool_is_not_executed(domain):
    m, executed = domain
    m._llm = FakeLlm(NS(content=None, tool_calls=[call(0, "drop_database", {})]))
    asyncio.run(m.run("IPO は?", "t2", "cid"))
    assert executed == []


def test_agent_x_delegations_are_capped_and_deduplicated(monkeypatch):
    m = load_agent_x(monkeypatch)
    agents = [{"slug": f"agent-{d}", "domain": d, "name": d.title(), "description": "", "url": f"https://k/agents/{d}"}
              for d in ("weather", "ipo", "earnings", "extra1", "extra2")]
    asked = []

    async def list_agents(): return agents
    async def call_agent(agent, q, t1, cid, version="1.0"):
        asked.append((agent["domain"], len(q)))
        return {"agent": agent["domain"], "name": agent["name"], "status": "ok", "text": "x", "reason": ""}

    m._catalog = NS(list_agents=list_agents)
    m.call_agent = call_agent
    plan = NS(content=None, tool_calls=[
        call(0, "ask_weather", {"question": "a"}), call(1, "ask_weather", {"question": "b"}),   # 同じ Agent への 2 回目
        call(2, "ask_ipo", {"question": "c" * 5000}),                                          # 長すぎる質問
        call(3, "ask_earnings", {"question": "d"}), call(4, "ask_extra1", {"question": "e"}), call(5, "ask_extra2", {"question": "f"}),
        call(6, "ask_unknown", {"question": "g"})])
    m._llm = FakeLlm(plan, NS(content="まとめ", tool_calls=None))
    out = asyncio.run(m.orchestrate("質問", "t1", "cid"))
    assert [d for d, _ in asked] == ["weather", "ipo", "earnings"]    # 重複と、上限 (3) を超える分は、実行しない
    assert max(n for _, n in asked) <= m.MAX_DELEGATE_QUESTION
    assert len(out["agents"]) == 3


def test_mcp_error_without_any_success_is_reported_as_failure(domain):
    m, executed = domain

    class Session:
        async def list_tools(self):
            return NS(tools=[NS(name="get_upcoming_ipos", description="d", inputSchema={"type": "object", "properties": {}})])
        async def call_tool(self, name, args):
            return NS(content=[NS(text="upstream error")], isError=True)

    @asynccontextmanager
    async def failing_session(url, bearer, extra=None):
        yield Session()

    m.mcp_session = failing_session
    m._llm = FakeLlm(NS(content=None, tool_calls=[call(0, "get_upcoming_ipos", {})]), NS(content="取得できませんでした", tool_calls=None))
    r = asyncio.run(m.run("IPO は?", "t2", "cid"))
    assert r["status"] == "error" and r["error_type"] == "tool_failed"   # LLM が文章を返しても、成功扱いにしない
    assert [c["ok"] for c in r["tool_calls"]] == [False]


def test_agent_x_tolerates_non_object_arguments(monkeypatch):
    m = load_agent_x(monkeypatch)
    asked = []

    async def list_agents():
        return [{"slug": "agent-weather", "domain": "weather", "name": "Weather", "description": "", "url": "https://k/agents/weather"}]
    async def call_agent(agent, q, t1, cid, version="1.0"):
        asked.append(q)
        return {"agent": agent["domain"], "name": agent["name"], "status": "ok", "text": "x", "reason": ""}

    m._catalog = NS(list_agents=list_agents)
    m.call_agent = call_agent
    m._llm = FakeLlm(NS(content=None, tool_calls=[call(0, "ask_weather", "[]")]), NS(content="まとめ", tool_calls=None))
    asyncio.run(m.orchestrate("元の質問", "t1", "cid"))
    assert asked == ["元の質問"]   # arguments が配列でも例外にせず、元の質問で委譲する
