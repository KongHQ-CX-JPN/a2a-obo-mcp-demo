"""Konnect Catalog からの Agent / MCP の発見 (読み取り専用の SPAT を使う)。

- Agent: GET /v1/agents（labels で、デモ用の Agent だけに絞る）。接続先は、各 Agent の GET /v1/agents/{id}/versions/latest が返す
  supported_interfaces[].url (JSONRPC) を使う。GET /v1/agents と GET /v1/agents/{id} は、AgentCard の内容 (接続先 URL、skills) を返さない。
  versions/latest を取れないとき (権限、未登録など) だけ、labels の kong_path、なければ「Kong の URL (KONG_INTERNAL_URL) + /agents/<名前>」の規約で組み立てる
  (url_source = "convention"。警告を出す)。どちらの URL も、許可したホストとパスの接頭辞で検証する。
- MCP:   GET /v1/mcp-servers と、そのバージョン一覧の remotes
  (/v1/agents は、公開されている Konnect AI Catalog の API 仕様 (ai-builder/v1) に載っていない。/v1/mcp-servers は載っている)
- 結果は TTL 付きでキャッシュし、Catalog が落ちたときは、有効期限内の最後の正常値を使う。
  キャッシュが無いときは、推測した URL へ接続せず、エラーにする。
"""
import asyncio
import logging
import os
import time

import httpx

from .urls import validate_kong_url


log = logging.getLogger("catalog")


class CatalogError(Exception):
    pass


class Catalog:
    def __init__(self, spat: str | None = None, base_url: str | None = None, ttl: float = 300, max_stale: float = 3600):
        self.spat = spat or os.environ.get("KONNECT_SPAT", "")
        self.base_url = (base_url or os.environ.get("KONNECT_API_URL", "https://us.api.konghq.com")).rstrip("/")
        self.kong_url = os.environ.get("KONG_INTERNAL_URL", "").rstrip("/")   # コンテナーから届く Kong の URL
        # Catalog は、Org 内で他のデモと共有されることがある。ラベルと名前の接頭辞を変えて、登録を分ける（既定は `a2a-catalog`、`agent-`）
        self.demo_label = os.environ.get("CATALOG_DEMO_LABEL", "a2a-catalog")
        self.slug_prefix = os.environ.get("CATALOG_AGENT_SLUG_PREFIX", "agent-")
        self.ttl, self.max_stale = ttl, max_stale
        self._cache: dict[str, tuple[float, object]] = {}
        if not self.spat:
            raise CatalogError("KONNECT_SPAT が設定されていない")

    async def _get(self, path: str, params: dict | None = None):
        key = path + repr(sorted((params or {}).items()))
        now = time.monotonic()
        hit = self._cache.get(key)
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False) as c:
                r = await c.get(f"{self.base_url}{path}", params=params,
                                headers={"Authorization": f"Bearer {self.spat}", "Accept": "application/json"})
            if r.status_code in (401, 403):
                raise CatalogError(f"Catalog の認証・権限エラー: HTTP {r.status_code}")
            r.raise_for_status()
            data = r.json()
        except CatalogError:
            raise
        except Exception as e:  # noqa: BLE001
            if hit and now - hit[0] < self.max_stale:
                return hit[1]  # 有効期限内の、最後の正常値
            raise CatalogError(f"Catalog に接続できず、キャッシュもない: {type(e).__name__}") from e
        self._cache[key] = (now, data)
        return data

    async def _interface_url(self, agent_id: str) -> str | None:
        """Agent の最新バージョン (AgentCard) の supported_interfaces から、JSON-RPC の接続先を読む。無ければ None。"""
        data = await self._get(f"/v1/agents/{agent_id}/versions/latest")
        for i in data.get("supported_interfaces") or []:
            if i.get("url") and i.get("transport", "JSONRPC") == "JSONRPC":
                return i["url"]
        return None

    async def list_agents(self) -> list[dict]:
        """デモ用 (labels.demo == a2a-catalog、labels.protocol == a2a) の Agent の一覧。接続先は、Catalog の supported_interfaces から取る。"""
        data = await self._get("/v1/agents", {"page[size]": 100})
        picked = []
        for a in data.get("data", []):
            labels = a.get("labels") or {}
            if labels.get("demo") != self.demo_label or labels.get("protocol") != "a2a":
                continue
            picked.append((a, labels))
        found = await asyncio.gather(*(self._interface_url(a["id"]) for a, _ in picked), return_exceptions=True)
        out = []
        for (a, labels), url in zip(picked, found):
            slug = a["slug"]
            source = "catalog"
            if isinstance(url, BaseException) or not url:
                # versions/latest を取れない、または supported_interfaces が無い: 規約で組み立てる (警告を出す)
                if not self.kong_url:
                    raise CatalogError("KONG_INTERNAL_URL が設定されていない")
                reason = type(url).__name__ if isinstance(url, BaseException) else "supported_interfaces がない"
                path = labels.get("kong_path") or f"/agents/{labels.get('domain') or slug.removeprefix(self.slug_prefix)}"
                url, source = f"{self.kong_url}{path}", "convention"
                log.warning("agent=%s: Catalog から接続先を取れないため、規約で組み立てた (%s)", slug, reason)
            out.append({
                "slug": slug,
                "domain": labels.get("domain") or slug.removeprefix(self.slug_prefix),
                "name": a.get("display_name") or a.get("name"),
                "description": a.get("overview") or a.get("description") or "",
                "url": validate_kong_url(url, "/agents/"),
                "url_source": source,
            })
        return out

    async def mcp_remote(self, name: str) -> dict:
        """MCP サーバ (Catalog の MCP Server オブジェクト) の remote。最新バージョンの最初の remote。"""
        servers = await self._get("/v1/mcp-servers", {"page[size]": 100})
        server = next((s for s in servers.get("data", []) if s.get("name") == name), None)
        if not server:
            raise CatalogError(f"Catalog に MCP サーバがない: {name}")
        versions = await self._get(f"/v1/mcp-servers/{server['id']}/versions")
        vs = sorted(versions.get("data", []), key=lambda v: v.get("created_at", ""), reverse=True)
        if not vs or not vs[0].get("remotes"):
            raise CatalogError(f"MCP サーバに remote がない: {name}")
        remote = vs[0]["remotes"][0]
        if remote.get("type") != "streamable-http":
            raise CatalogError(f"対応していない transport: {remote.get('type')}")
        return {"url": validate_kong_url(remote["url"], "/mcp/"), "tools": vs[0].get("tools", []),
                "version": vs[0].get("version")}
