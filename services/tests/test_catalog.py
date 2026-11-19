"""Catalog からの Agent の発見: 接続先は supported_interfaces から取り、取れないときだけ規約で組み立てる (Konnect には接続しない)。"""
import asyncio
import os
import sys

import pytest

from demo_common.catalog import Catalog, CatalogError
from demo_common.urls import UrlNotAllowed

@pytest.fixture(autouse=True)
def env(monkeypatch):   # 他のテストが環境変数を書き換えても、影響されないように、毎回固定する
    monkeypatch.setenv("KONG_INTERNAL_URL", "https://kong.example")
    monkeypatch.setenv("ALLOWED_KONG_HOSTS", "kong.example")


AGENTS = {"data": [
    {"id": "id-w", "slug": "agent-weather", "display_name": "Weather Agent", "overview": "天気", "labels": {"demo": "a2a-catalog", "protocol": "a2a"}},
    {"id": "id-i", "slug": "agent-ipo", "display_name": "IPO Agent", "overview": "IPO", "labels": {"demo": "a2a-catalog", "protocol": "a2a"}},
    {"id": "id-x", "slug": "agent-other", "display_name": "Other", "overview": "", "labels": {"demo": "other"}},   # 絞り込みで除外
]}


def catalog(latest):
    c = Catalog(spat="x")

    async def fake_get(path, params=None):
        if path == "/v1/agents":
            return AGENTS
        agent_id = path.split("/")[3]
        r = latest[agent_id]
        if isinstance(r, Exception):
            raise r
        return r
    c._get = fake_get
    return c


def run(c): return asyncio.run(c.list_agents())


def test_url_comes_from_catalog_supported_interfaces():
    out = run(catalog({
        "id-w": {"supported_interfaces": [{"url": "https://kong.example/agents/weather-v2", "transport": "JSONRPC"}]},
        "id-i": {"supported_interfaces": [{"url": "https://kong.example/agents/ipo", "transport": "JSONRPC"}]}}))
    assert [(a["domain"], a["url"], a["url_source"]) for a in out] == [
        ("weather", "https://kong.example/agents/weather-v2", "catalog"),   # 規約 (/agents/weather) ではなく、Catalog の値
        ("ipo", "https://kong.example/agents/ipo", "catalog")]


def test_falls_back_to_convention_when_latest_is_unavailable():
    out = run(catalog({"id-w": CatalogError("403"), "id-i": {"supported_interfaces": []}}))
    assert [(a["url"], a["url_source"]) for a in out] == [
        ("https://kong.example/agents/weather", "convention"), ("https://kong.example/agents/ipo", "convention")]


def test_url_from_catalog_is_still_validated():
    with pytest.raises(UrlNotAllowed):
        run(catalog({"id-w": {"supported_interfaces": [{"url": "https://evil.example/agents/weather", "transport": "JSONRPC"}]},
                     "id-i": {"supported_interfaces": []}}))
    with pytest.raises(UrlNotAllowed):
        run(catalog({"id-w": {"supported_interfaces": [{"url": "https://kong.example/other/path", "transport": "JSONRPC"}]},
                     "id-i": {"supported_interfaces": []}}))


def test_only_jsonrpc_interfaces_are_used():
    out = run(catalog({
        "id-w": {"supported_interfaces": [{"url": "https://kong.example/agents/grpc", "transport": "GRPC"},
                                           {"url": "https://kong.example/agents/weather", "transport": "JSONRPC"}]},
        "id-i": {"supported_interfaces": []}}))
    assert out[0]["url"] == "https://kong.example/agents/weather" and out[0]["url_source"] == "catalog"
