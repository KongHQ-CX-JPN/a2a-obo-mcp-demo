"""Llm: Kong の /llm 経由の呼び出し。Kong と Entra には、接続しない (token の取得は、偽物に差し替える)。"""
import asyncio
import json
import os
import sys

import httpx
import pytest

from demo_common import llm as llm_mod

OK = {"id": "x", "object": "chat.completion", "created": 1, "model": "gpt-4.1-mini", "choices": [{
    "index": 0, "finish_reason": "tool_calls", "content_filter_results": {"hate": {"filtered": False}},
    "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "ask_weather", "arguments": "{\"question\":\"東京\"}"}}]}}]}


async def fake_token():
    return "tok-for-llm-api"


@pytest.fixture()
def llm(monkeypatch):
    monkeypatch.setenv("KONG_INTERNAL_URL", "https://kong.example")
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong.example")
    monkeypatch.setenv("LLM_ROUTE_MODEL", "demo-model")
    return llm_mod.Llm(token_provider=fake_token)


def patch_http(monkeypatch, status=200, body=OK):
    seen = {}
    def handler(request):
        seen.update(url=str(request.url), auth=request.headers.get("authorization"), body=json.loads(request.content))
        return httpx.Response(status, json=body)
    real = httpx.AsyncClient
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    return seen


def test_calls_kong_llm_with_client_credentials_token_for_llm_api(llm, monkeypatch):
    seen = patch_http(monkeypatch)
    msg = asyncio.run(llm.chat([{"role": "user", "content": "q"}], [{"type": "function", "function": {"name": "ask_weather"}}], 123))
    assert seen["url"] == "https://kong.example/llm/chat/completions"
    assert seen["auth"] == "Bearer tok-for-llm-api"       # LLM API 向けの token (宛先は LLM API)
    assert seen["body"]["model"] == "demo-model"
    assert seen["body"]["max_completion_tokens"] == 123 and seen["body"]["tools"]
    assert msg.tool_calls[0].function.name == "ask_weather" and msg.tool_calls[0].id == "c1"   # 呼び出し側が使う形で返る


@pytest.mark.parametrize("status", [401, 403, 500])
def test_errors_are_raised_without_token(llm, monkeypatch, status):
    patch_http(monkeypatch, status, {"message": "x"})
    with pytest.raises(llm_mod.LlmError) as e:
        asyncio.run(llm.chat([{"role": "user", "content": "q"}]))
    assert str(status) in str(e.value) and "tok-for" not in str(e.value)


def test_kong_url_must_be_allowed(monkeypatch):
    monkeypatch.setenv("KONG_INTERNAL_URL", "https://evil.example")
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong.example")
    monkeypatch.setenv("LLM_ROUTE_MODEL", "demo-model")
    from demo_common.urls import UrlNotAllowed
    with pytest.raises(UrlNotAllowed):
        llm_mod.Llm(token_provider=fake_token)


def test_http_to_internal_kong_needs_the_insecure_flag(monkeypatch):
    monkeypatch.setenv("KONG_INTERNAL_URL", "http://kong-dp:8000")
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong-dp")
    monkeypatch.setenv("LLM_ROUTE_MODEL", "demo-model")
    from demo_common.urls import UrlNotAllowed
    with pytest.raises(UrlNotAllowed):
        llm_mod.Llm(token_provider=fake_token)
    monkeypatch.setenv("ALLOW_INSECURE_HTTP", "true")
    assert llm_mod.Llm(token_provider=fake_token)._url == "http://kong-dp:8000/llm/chat/completions"


def test_token_failure_is_an_llm_error_without_secret(monkeypatch):
    from demo_common.service_token import ServiceTokenError
    monkeypatch.setenv("KONG_INTERNAL_URL", "https://kong.example")
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong.example")
    monkeypatch.setenv("LLM_ROUTE_MODEL", "demo-model")

    async def broken():
        raise ServiceTokenError("token を取得できなかった: x.Y")
    with pytest.raises(llm_mod.LlmError, match="token を取得できなかった"):
        asyncio.run(llm_mod.Llm(token_provider=broken).chat([{"role": "user", "content": "q"}]))


def test_guardrail_block_400_is_reported_with_reason(llm, monkeypatch):
    patch_http(monkeypatch, status=400, body={"message": "Blocked by Citadel Radar: Prompt Injection"})
    with pytest.raises(llm_mod.LlmBlocked, match="Prompt Injection"):
        asyncio.run(llm.chat([{"role": "user", "content": "q"}]))


def test_other_400_stays_a_plain_llm_error(llm, monkeypatch):
    patch_http(monkeypatch, status=400, body={"message": "bad request"})
    with pytest.raises(llm_mod.LlmError) as e:
        asyncio.run(llm.chat([{"role": "user", "content": "q"}]))
    assert not isinstance(e.value, llm_mod.LlmBlocked)


def test_empty_object_for_list_fields_is_repaired(llm, monkeypatch):
    # ai-sanitizer が出力を書き換えると、空の配列が {} になる (実機で、ValidationError: annotations になった)
    body = {"id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [{
        "index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": "PLACEHOLDER1 です", "annotations": {}, "tool_calls": {}}}]}
    patch_http(monkeypatch, body=body)
    msg = asyncio.run(llm.chat([{"role": "user", "content": "q"}]))
    assert msg.content == "PLACEHOLDER1 です"
