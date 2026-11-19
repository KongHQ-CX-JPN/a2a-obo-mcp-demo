"""notify-relay: A2A の Push 通知 (Webhook) を受け、画面へ SSE で流す。起動: uvicorn notify_relay.main:app

ブラウザは Webhook を受けられないため、受信だけを担う小さなサービスとして置く。
公開 API (edge の /notify/ の下。画面が使う。Authorization: Bearer <利用者の token (Agent X 宛)>):
  POST /notify/registrations                     → {registrationId, hookUrl, expiresInSeconds}
  POST /notify/registrations/{id}/task           本文 {"taskId": "..."}。登録と Task を結び付ける (省略可。最初の通知でも結び付く)
  GET  /notify/registrations/{id}                状態の取得 (poll 用)
  GET  /notify/registrations/{id}/events         SSE。通知を、届いた順に流す。Task が終端状態になると終了する
内部 API (ドメイン Agent が呼ぶ。Authorization: Bearer <Agent のサービス token (通知専用 API 宛)>):
  POST /hooks/a2a/{id}                           A2A の Push 通知の受信
"""
import json
import logging
import uuid

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from demo_common.auth import AuthError, ServiceTokenValidator, TokenValidator

from . import config
from .store import HookReject, NotificationStore

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("notify-relay")

S = config.load()
user_validator = TokenValidator(S.tenant_id, S.user_audience, S.user_scope)
service_validator = ServiceTokenValidator(S.tenant_id, S.notify_audience, S.notify_role)
store = NotificationStore(ttl_seconds=S.registration_ttl)


def cid_of(request: Request) -> str:
    return request.headers.get("x-correlation-id") or str(uuid.uuid4())


def error(status: int, code: str, message: str, cid: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, "correlation_id": cid}, status_code=status, headers={"X-Correlation-ID": cid})


async def user_of(request: Request, cid: str):
    """利用者の token を検証する。成功は (claims, None)、失敗は (None, 応答)。"""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None, error(401, "unauthorized", "Bearer token がない", cid)
    try:
        return await user_validator.validate(auth[7:].strip()), None
    except AuthError as e:
        return None, error(e.status, e.code, e.message, cid)


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


async def create_registration(request: Request) -> JSONResponse:
    cid = cid_of(request)
    claims, resp = await user_of(request, cid)
    if resp:
        return resp
    try:
        rid = await store.register(claims["oid"])
    except HookReject as e:
        return error(e.status, e.code, e.message, cid)
    return JSONResponse({"registrationId": rid, "hookUrl": f"{S.internal_url}/hooks/a2a/{rid}", "expiresInSeconds": int(S.registration_ttl)},
                        status_code=201, headers={"X-Correlation-ID": cid})


async def bind_task(request: Request) -> JSONResponse:
    cid = cid_of(request)
    claims, resp = await user_of(request, cid)
    if resp:
        return resp
    try:
        body = await request.json()
        task_id = str(body.get("taskId", "")) if isinstance(body, dict) else ""
    except ValueError:
        task_id = ""
    if not task_id:
        return error(400, "bad_request", "taskId が必要", cid)
    try:
        await store.bind(request.path_params["rid"], claims["oid"], task_id)
    except HookReject as e:
        return error(e.status, e.code, e.message, cid)
    return JSONResponse({"ok": True}, headers={"X-Correlation-ID": cid})


async def get_registration(request: Request) -> JSONResponse:
    cid = cid_of(request)
    claims, resp = await user_of(request, cid)
    if resp:
        return resp
    v = await store.view(request.path_params["rid"], claims["oid"])
    if v is None:
        return error(404, "unknown_registration", "登録がない", cid)
    return JSONResponse(v, headers={"X-Correlation-ID": cid})


async def events(request: Request):
    cid = cid_of(request)
    claims, resp = await user_of(request, cid)
    if resp:
        return resp
    rid = request.path_params["rid"]
    if await store.view(rid, claims["oid"]) is None:
        return error(404, "unknown_registration", "登録がない", cid)

    async def gen():
        try:
            async for item in store.stream(rid, claims["oid"], keepalive=S.keepalive_seconds):
                if item is None:
                    yield ": keepalive\n\n"
                else:
                    yield f"event: notification\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            yield "event: end\ndata: {}\n\n"
        except HookReject:
            yield "event: end\ndata: {}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Correlation-ID": cid})


async def a2a_hook(request: Request) -> JSONResponse:
    """A2A の Push 通知の受信 (ドメイン Agent → ここ)。送信元はサービス token。利用者の token ではない。"""
    cid = cid_of(request)
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return error(401, "unauthorized", "Bearer token がない", cid)
    try:
        await service_validator.validate(auth[7:].strip())
    except AuthError as e:
        return error(e.status, e.code, e.message, cid)
    raw = await request.body()
    if len(raw) > S.max_body:
        return error(413, "payload_too_large", "通知が大きすぎる", cid)
    try:
        body = json.loads(raw)
        seq = int(request.headers.get("x-a2a-notification-seq", "0"))
    except ValueError:
        return error(400, "bad_notification", "本文または連番が不正", cid)
    try:   # 保存してから 2xx を返す
        result = await store.accept(request.path_params["rid"], request.headers.get("x-a2a-task-id", ""),
                                    request.headers.get("x-a2a-notification-id", ""), seq, body if isinstance(body, dict) else {})
    except HookReject as e:
        log.warning("hook rejected status=%d code=%s", e.status, e.code)
        return error(e.status, e.code, e.message, cid)
    return JSONResponse({"result": result}, headers={"X-Correlation-ID": cid})


app = Starlette(routes=[
    Route("/healthz", healthz),
    Route("/notify/registrations", create_registration, methods=["POST"]),
    Route("/notify/registrations/{rid}", get_registration, methods=["GET"]),
    Route("/notify/registrations/{rid}/task", bind_task, methods=["POST"]),
    Route("/notify/registrations/{rid}/events", events, methods=["GET"]),
    Route("/hooks/a2a/{rid}", a2a_hook, methods=["POST"]),
])
