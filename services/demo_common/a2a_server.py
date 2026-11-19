"""A2A サーバーの共通部分 (Agent X と、ドメイン Agent が使う)。A2A v1.0 と v0.3 の JSON-RPC を、同じ endpoint で受ける。

- AgentCard は、各サービスの定義が正本。/.well-known/agent-card.json。リクエストの A2A-Version ヘッダーで形式を切り替える
  - 1.0 (既定): supportedInterfaces の url は、このサービス自身の URL (受けた Host)
  - 0.3: url と additionalInterfaces の url も、このサービス自身の URL (受けた Host)
  Kong は、AgentCard の url を、Kong の URL へ書き換えることがある。Host がないときだけ、fallback の URL (PUBLIC_BASE_URL + パス) を載せる
- すべての要求で、Authorization の Bearer (このサービス宛の token) を検証する。Kong でも検証するが、多層防御として、ここでも検証する
  (Kong を通ったことの証明にはならない)
- Kong が OBO で交換した token (次のサービス宛) は、X-Exchanged-Token で届く。このサービス宛ではないので、検証せず、次へ渡す
- Task の所有者は、検証済みの tid:oid (owner.py)
"""
import os

from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes import DefaultServerCallContextBuilder, create_jsonrpc_routes
from a2a.types.a2a_pb2 import AgentCard
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from google.protobuf.json_format import ParseDict
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .auth import AuthError
from .owner import VerifiedUser

EXCHANGED_HEADER = "x-exchanged-token"   # Kong が OBO で交換した token を入れるヘッダー (Kong の upstream_access_token_header)


def make_card(name: str, description: str, skill: dict, public_url: str, long_running: bool = False) -> AgentCard:
    return ParseDict({
        "name": name,
        "description": description,
        "version": "1.0.0",
        "supportedInterfaces": [{"url": public_url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
        # 実装・検証済みの機能だけを宣言する。v1.0 のカード。v0.3 のカードは build_card_v03 で、別に決める
        "capabilities": {"streaming": long_running, "pushNotifications": long_running},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [skill],
    }, AgentCard())


def own_url(request: Request, fallback: str) -> str:
    """このサービス自身の URL (受けた Host)。Host がないときだけ、fallback を使う。"""
    host = request.headers.get("host", "")
    if not host:
        return fallback
    scheme = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() or (fallback.split("://")[0] if "://" in fallback else "http")
    return f"{scheme}://{host}"


def build_card_v10(card: AgentCard, url: str) -> dict:
    """A2A v1.0 形式の AgentCard。supportedInterfaces の url を、url に差し替える。"""
    d = agent_card_to_dict(card)
    d["supportedInterfaces"] = [{**i, "url": url} for i in d.get("supportedInterfaces", [])]
    return d


def build_card_v03(card: AgentCard, url: str) -> dict:
    """A2A v0.3 形式の AgentCard (url / additionalInterfaces)。"""
    d = agent_card_to_dict(card)
    d["capabilities"] = {**d.get("capabilities", {}), "streaming": False, "pushNotifications": False}   # v0.3 の Task 機能は、未検証のため宣言しない
    d.pop("supportedInterfaces", None)
    d.update({"protocolVersion": "0.3.0", "preferredTransport": "JSONRPC", "url": url,
              "additionalInterfaces": [{"url": url, "transport": "JSONRPC"}]})
    return d


class AuthMiddleware:
    """Bearer の token を検証し、X-Exchanged-Token を取り出す。失敗は HTTP の 401 / 403 で返す (JSON-RPC の本文には入れない)。
    SSE のため、BaseHTTPMiddleware ではなく、素の ASGI ミドルウェアにする (応答の本文を、中継の過程で溜め込まない)。
    AgentCard の取得 (/.well-known/...) も、認証を要求する (Kong 経由の発見でも、token を付けて呼ぶ)。"""

    def __init__(self, app, validator, require_exchanged: bool = True):
        self.app, self.validator, self.require_exchanged = app, validator, require_exchanged

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/healthz":
            return await self.app(scope, receive, send)
        request = Request(scope)
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return await JSONResponse({"error": "unauthorized", "message": "Bearer token がない"}, status_code=401)(scope, receive, send)
        token = auth[7:].strip()
        try:
            request.state.claims = await self.validator.validate(token)
        except AuthError as e:
            return await JSONResponse({"error": e.code, "message": e.message}, status_code=e.status)(scope, receive, send)
        exchanged = request.headers.get(EXCHANGED_HEADER, "").strip()
        if not exchanged and self.require_exchanged:
            return await JSONResponse({"error": "no_exchanged_token", "message": "Kong が OBO で交換した token (X-Exchanged-Token) がない"},
                                      status_code=401)(scope, receive, send)
        request.state.bearer = token
        request.state.exchanged = exchanged
        return await self.app(scope, receive, send)


class ContextBuilder(DefaultServerCallContextBuilder):
    def build(self, request: Request):
        ctx = super().build(request)
        ctx.state["bearer"] = getattr(request.state, "bearer", None)
        ctx.state["exchanged"] = getattr(request.state, "exchanged", None)
        claims = getattr(request.state, "claims", None)
        ctx.state["claims"] = claims
        if claims:   # Task の所有者。検証済みの tid + oid (SDK の既定は、user なし = 空文字の所有者になり、全利用者が同じ所有者になる)
            ctx.user = VerifiedUser(claims["tid"], claims["oid"])
        return ctx


async def healthz(_: Request):
    return JSONResponse({"ok": True})


def create_app(card: AgentCard, handler, validator, fallback_url: str, require_exchanged: bool = True) -> Starlette:
    async def agent_card_endpoint(request: Request):
        """A2A-Version が 0.3 のときだけ v0.3 形式。それ以外は v1.0 形式。"""
        url = own_url(request, fallback_url)
        if request.headers.get("a2a-version", "").strip().startswith("0.3"):
            return JSONResponse(build_card_v03(card, url))
        return JSONResponse(build_card_v10(card, url))

    routes = [Route("/healthz", healthz), Route(AGENT_CARD_WELL_KNOWN_PATH, agent_card_endpoint, methods=["GET"])]
    routes += create_jsonrpc_routes(handler, rpc_url="/", context_builder=ContextBuilder(), enable_v0_3_compat=True)
    app = Starlette(routes=routes)
    app.add_middleware(AuthMiddleware, validator=validator, require_exchanged=require_exchanged)
    return app


def public_base_url() -> str:
    return os.environ.get("PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/")
