"""Agent X: Agent の応答が 200 以外のとき、HTTP ステータスと応答本文 (500 字まで) を、画面向けに残す。LLM に渡す reason には入れない。"""
import os
import sys

import httpx

from agent_x.orchestrator import BODY_EXCERPT_MAX, http_failure


def test_503_keeps_status_and_body_but_not_in_reason():
    out = {"status": "error", "reason": ""}
    r = httpx.Response(503, text='{"message":"This agent is stopped by the administrator."}')
    assert http_failure(r, out) is True
    assert out["http_status"] == 503 and "stopped by the administrator" in out["response_body"]
    assert out["reason"] == "HTTP 503"   # LLM に渡す文には、本文を入れない


def test_403_and_long_body_are_kept_and_truncated():
    out = {"status": "error", "reason": ""}
    http_failure(httpx.Response(403, json={"error": "IPO_ACCESS_DENIED", "pad": "x" * 2000}), out)
    assert out["status"] == "denied" and out["http_status"] == 403 and len(out["response_body"]) == BODY_EXCERPT_MAX


def test_200_leaves_out_untouched():
    out = {"status": "error", "reason": ""}
    assert http_failure(httpx.Response(200, json={}), out) is False
    assert "response_body" not in out


# ---- 未完了の Task (長時間タスク) ----
import asyncio
import json

import agent_x.orchestrator as ax


def _call(monkeypatch, task_state):
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong.example")
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET":
            return httpx.Response(200, json={"supportedInterfaces": [
                {"url": "https://kong.example/agents/report", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]})
        seen["body"] = json.loads(req.content)
        task = {"id": "task-1", "contextId": "c", "status": {"state": task_state}}
        if task_state == "TASK_STATE_FAILED":
            task["status"]["message"] = {"parts": [{"text": "段階 2 で失敗した"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {"task": task}})

    real = httpx.AsyncClient
    monkeypatch.setattr(ax.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(ax, "verify_context", lambda: True)
    agent = {"domain": "report", "name": "Report Agent", "url": "https://kong.example/agents/report", "description": ""}
    out = asyncio.run(ax.call_agent(agent, "決算レポートを作って", "T1", "cid", "1.0"))
    return out, seen


def test_working_task_is_accepted_not_an_empty_response_failure(monkeypatch):
    out, seen = _call(monkeypatch, "TASK_STATE_WORKING")
    assert out["status"] == "working" and out["task"] == {"id": "task-1", "state": "working", "domain": "report"}
    assert seen["body"]["params"]["configuration"] == {"returnImmediately": True}     # 完了を待たない


def test_failed_task_is_an_error_with_reason(monkeypatch):
    out, _ = _call(monkeypatch, "TASK_STATE_FAILED")
    assert out["status"] == "error" and "段階 2 で失敗した" in out["reason"] and out["task"]["state"] == "failed"
