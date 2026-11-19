"""LLM の呼び出し。Kong の /llm (AI Gateway のモデル) 経由だけ。直接 LLM を呼ぶ経路は持たない。

Agent は、Entra のクライアント資格情報 (アプリの token) で、Kong を呼ぶ:
  Authorization: Bearer <api://ENTRA_LLM_API_CLIENT_ID/.default の token>
Kong は、token を検証し (認証ストラテジー openid-connect)、モデルを、Kong が持つ API キーで呼ぶ。
Agent は、LLM の API キーを持たない。

環境変数: KONG_INTERNAL_URL (Kong の URL)、LLM_ROUTE_MODEL (リクエストの model に載せる、Kong のモデル定義の名前。既定 llm)、
ENTRA_TENANT_ID / ENTRA_AGENT_CLIENT_ID / ENTRA_AGENT_CLIENT_SECRET / ENTRA_LLM_API_CLIENT_ID (token の取得。service_token.py)。
"""
import os
import time
from collections.abc import Awaitable, Callable

import httpx
from openai.types.chat import ChatCompletion

from .service_token import ServiceTokenError, service_token_provider
from .tls import verify_context
from .urls import validate_kong_url


class LlmError(Exception):
    """Kong の /llm が、エラーを返した (メッセージに token は含まれない)。"""


class LlmBlocked(LlmError):
    """Kong のガードレール (Citadel Radar) や PII Sanitizer が、入出力を遮断した (HTTP 400、本文に理由)。"""


def _kong_message(r: httpx.Response) -> str:
    """Kong のエラー本文から、理由の文を取り出す ({"error":{"message":..}}、{"error":".."}、{"message":..}、それ以外は本文)。長さは 200 字まで。"""
    try:
        body = r.json()
    except ValueError:
        return r.text[:200]
    err = body.get("error") if isinstance(body, dict) else None
    msg = (err.get("message") if isinstance(err, dict) else err) or (body.get("message") if isinstance(body, dict) else None) or r.text
    return str(msg)[:200]


def _fix_empty_lists(body: dict) -> dict:
    """Kong の ai-sanitizer が、出力を書き換えると (マスクしたとき)、本文を再エンコードして、空の配列 [] が空のオブジェクト {} になる。
    ChatCompletion の検証が失敗するので、配列のはずの項目 (annotations、tool_calls) の {} を [] に戻す。"""
    for choice in body.get("choices") or []:
        msg = choice.get("message") if isinstance(choice, dict) else None
        for key in ("annotations", "tool_calls"):
            if isinstance(msg, dict) and msg.get(key) == {}:
                msg[key] = []
    return body


class Llm:
    def __init__(self, token_provider: Callable[[], Awaitable[str]] | None = None):
        kong = os.environ.get("KONG_INTERNAL_URL", "").rstrip("/")
        # Kong の AI Gateway は、リクエストの model に、モデル定義の名前（kongctl/models.yaml の name。既定 llm）を要求する。
        # 上流の LLM のモデル名（.env の LLM_MODEL）ではない
        self.model = os.environ.get("LLM_ROUTE_MODEL", "llm")
        if not kong:
            raise LlmError("KONG_INTERNAL_URL が設定されていない")
        self._url = validate_kong_url(f"{kong}/llm/chat/completions", "/llm/")
        self._token = token_provider or service_token_provider("ENTRA_LLM_API_CLIENT_ID")

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 800):
        kwargs = {"model": self.model, "messages": messages, "max_completion_tokens": max_tokens}
        if tools:
            kwargs["tools"] = tools
        try:
            token = await self._token()   # azure-identity が、期限まで、キャッシュする
        except ServiceTokenError as e:
            raise LlmError(f"LLM API 向けの token (Agent の資格情報) を取得できなかった: {e}") from None
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), verify=verify_context(), follow_redirects=False) as c:
                r = await c.post(self._url, json=kwargs, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            raise LlmError(f"Kong の /llm への通信に失敗した: {type(e).__name__} ({int((time.monotonic() - started) * 1000)}ms)") from None
        if r.status_code in (401, 403):
            raise LlmError(f"Kong の /llm が、呼び出しを拒否した: HTTP {r.status_code}")
        if r.status_code == 400:
            msg = _kong_message(r)
            if "Blocked" in msg:
                raise LlmBlocked(msg)
            raise LlmError(f"Kong の /llm が、エラーを返した: HTTP 400 ({msg})")
        if r.status_code != 200:
            raise LlmError(f"Kong の /llm が、エラーを返した: HTTP {r.status_code}")
        return ChatCompletion.model_validate(_fix_empty_lists(r.json())).choices[0].message
