"""MCP クライアント (Streamable HTTP)。initialize → tools/list → tools/call を、SDK が管理する。

- 接続先は、呼び出し側が Catalog から取得して検証した URL を渡す。
- Authorization には、利用者の委任 token (T2) を付ける。リダイレクトには従わない (token を転送しない)。
- 例外は、認証/認可 (401/403) とそれ以外に区別して、呼び出し側が部分回答できるようにする。
"""
from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from .tls import verify_context


class McpAuthError(Exception):
    def __init__(self, status: int):
        super().__init__(f"MCP が認証・認可で拒否した: HTTP {status}")
        self.status = status


class McpError(Exception):
    pass


def describe(exc: BaseException) -> str:
    """例外の根本原因を、短く表す (原因の切り分け用。token は含まない)。"""
    inner = unwrap(exc)
    msg = str(inner).replace("\n", " ")[:200]
    return f"{type(inner).__name__}: {msg}" if msg else type(inner).__name__


def unwrap(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


@asynccontextmanager
async def mcp_session(url: str, bearer: str, extra_headers: dict[str, str] | None = None):
    def factory(headers=None, timeout=None, auth=None):
        h = dict(headers or {})
        h["Authorization"] = f"Bearer {bearer}"
        h.update(extra_headers or {})
        return httpx.AsyncClient(headers=h, timeout=timeout or httpx.Timeout(30, read=60), auth=auth,
                                 verify=verify_context(), follow_redirects=False)

    try:
        async with streamablehttp_client(url, httpx_client_factory=factory) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
    except BaseException as e:  # noqa: BLE001
        inner = unwrap(e)
        if isinstance(inner, httpx.HTTPStatusError) and inner.response.status_code in (401, 403):
            raise McpAuthError(inner.response.status_code) from None
        if isinstance(inner, (McpAuthError, McpError)):
            raise inner from None
        raise
