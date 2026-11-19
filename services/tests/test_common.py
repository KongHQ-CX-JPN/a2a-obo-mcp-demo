"""共通部品のテスト: URL の検証、サービス token (Entra のクライアント資格情報)、デモ用 API。Entra には接続しない。"""
import asyncio
import importlib.util
import os

import pytest

from demo_common.service_token import ServiceTokenError, service_token_provider
from demo_common.urls import UrlNotAllowed, validate_kong_url


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for k in ("ALLOWED_KONG_HOSTS", "ALLOW_INSECURE_HTTP", "ENTRA_TENANT_ID", "ENTRA_AGENT_CLIENT_ID", "ENTRA_AGENT_CLIENT_SECRET", "ENTRA_LLM_API_CLIENT_ID"):
        monkeypatch.delenv(k, raising=False)


def test_url_strict_by_default(monkeypatch):
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong.example")
    assert validate_kong_url("https://kong.example/agents/weather/", "/agents/") == "https://kong.example/agents/weather"
    for bad in ["http://kong.example/agents/x", "https://evil.example/agents/x", "https://kong.example:8443/agents/x",
                "https://kong.example/other", "https://u:p@kong.example/agents/x"]:
        with pytest.raises(UrlNotAllowed):
            validate_kong_url(bad, "/agents/")


def test_url_with_insecure_flag_allows_internal_http_but_not_other_hosts(monkeypatch):
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong-dp,localhost")
    monkeypatch.setenv("ALLOW_INSECURE_HTTP", "true")
    assert validate_kong_url("http://kong-dp:8000/agents/weather", "/agents/") == "http://kong-dp:8000/agents/weather"
    assert validate_kong_url("http://localhost:8080/mcp/ipo", "/mcp/").endswith("/mcp/ipo")
    for bad in ["http://evil.example:8000/agents/x", "http://kong-dp:8000/other", "ftp://kong-dp/agents/x"]:
        with pytest.raises(UrlNotAllowed):
            validate_kong_url(bad, "/agents/")


def test_empty_allow_list_denies_everything(monkeypatch):
    monkeypatch.setenv("ALLOW_INSECURE_HTTP", "true")
    with pytest.raises(UrlNotAllowed):
        validate_kong_url("http://kong-dp:8000/agents/x", "/agents/")


def test_service_token_needs_all_settings():
    with pytest.raises(ServiceTokenError, match="ENTRA_LLM_API_CLIENT_ID"):
        asyncio.run(service_token_provider("ENTRA_LLM_API_CLIENT_ID")())


def test_service_token_uses_client_credentials_for_the_audience(monkeypatch):
    seen = {}

    class Cred:
        def __init__(self, tenant, cid, secret):
            seen.update(tenant=tenant, cid=cid, secret=secret)

        async def get_token(self, scope):
            seen["scope"] = scope
            return type("T", (), {"token": "tok"})()

    import demo_common.service_token as st
    monkeypatch.setattr(st, "ClientSecretCredential", Cred)
    for k, v in {"ENTRA_TENANT_ID": "t", "ENTRA_AGENT_CLIENT_ID": "agent", "ENTRA_AGENT_CLIENT_SECRET": "s", "ENTRA_LLM_API_CLIENT_ID": "llm"}.items():
        monkeypatch.setenv(k, v)
    assert asyncio.run(service_token_provider("ENTRA_LLM_API_CLIENT_ID")()) == "tok"
    assert seen == {"tenant": "t", "cid": "agent", "secret": "s", "scope": "api://llm/.default"}


def test_service_token_failure_does_not_leak_the_secret(monkeypatch):
    class Cred:
        def __init__(self, *a): pass
        async def get_token(self, scope):
            raise RuntimeError("AADSTS7000215: invalid client secret SUPER-SECRET")

    import demo_common.service_token as st
    monkeypatch.setattr(st, "ClientSecretCredential", Cred)
    for k, v in {"ENTRA_TENANT_ID": "t", "ENTRA_AGENT_CLIENT_ID": "agent", "ENTRA_AGENT_CLIENT_SECRET": "SUPER-SECRET", "ENTRA_LLM_API_CLIENT_ID": "llm"}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ServiceTokenError) as e:
        asyncio.run(service_token_provider("ENTRA_LLM_API_CLIENT_ID")())
    assert "SUPER-SECRET" not in str(e.value)


def test_demo_api_routes():
    spec = importlib.util.spec_from_file_location("demo_api_server", os.path.join(os.path.dirname(__file__), "..", "demo_api", "server.py"))
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    status, body = api.ROUTES["/weather/forecast"]({"location": ["東京"]})
    assert status == 200 and body["location"] == "東京"
    status, body = api.ROUTES["/ipo/upcoming"]({"limit": ["2"]})
    assert body["count"] == 2
    assert api.ROUTES["/healthz"]({}) == (200, {"status": "ok"})
    status, body = api.ROUTES["/earnings/estimates"]({"company": ["7203"]})
    assert body["count"] == 1
