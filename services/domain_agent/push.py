"""Push 通知 (A2A の Webhook 通知)。SDK の既定の送信処理 (BasePushNotificationSender) と違う点:

- 通知先の URL を、登録時と送信時の両方で検証する。許可したホスト (notify-relay)、https、決まったパスの接頭辞だけ。リダイレクトは追わない
  (ALLOW_INSECURE_HTTP=true のときは、http と任意のポートも許す。compose 内の notify-relay に、http で届くローカル用)
- 認証は、Agent 自身 (サービス) の token (Entra のクライアント資格情報)。利用者の T1 / T2 は、送らない。クライアントが指定した authentication と token の値は、使わない・転送しない
  (JSON-RPC の本文は、Kong が記録し得るため、通知先の設定に、秘密を載せない設計にする)
- 送信は、Task のイベント処理から切り離す。SDK は、send_notification を、イベントを処理するループの中で await する。
  通知先が遅い・落ちていると、その間、SSE 配信も Task の状態更新も止まるので、キューに積んで返し、別の処理で送る
- 順序と重複: Task ごと・通知先ごとのキューで、順番に送る。各通知に、ID (X-A2A-Notification-Id) と連番 (X-A2A-Notification-Seq) を付ける。
  再送でも、同じ ID と連番。受信側は、これで重複・順序の逆転を判定する
- 再送: 5xx・通信エラー・408・429 は、指数バックオフで、最大 max_attempts 回、deadline 秒まで。それ以外の 4xx (認証・認可・不正な通知先など) は、再送しない
- 通知の失敗は、Task の状態に影響させない。件数 (stats) とログ (URL のパス、HTTP ステータスのみ) に残す
"""
import asyncio
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

import httpx
from a2a.server.context import ServerCallContext
from a2a.server.tasks.inmemory_push_notification_config_store import InMemoryPushNotificationConfigStore
from a2a.server.tasks.push_notification_sender import PushNotificationEvent, PushNotificationSender
from a2a.types.a2a_pb2 import TaskPushNotificationConfig
from a2a.utils.errors import InvalidParamsError
from a2a.utils.proto_utils import to_stream_response
from google.protobuf.json_format import MessageToDict

from demo_common.owner import resolve_owner
from demo_common.tls import verify_context
from demo_common.urls import insecure_http_allowed

log = logging.getLogger("adapter.push")

TERMINAL_FIELDS = ("completed", "failed", "canceled", "rejected")


class NotifyUrlPolicy:
    """通知先として許す URL。管理下の notify-relay のホストと、専用のパスの接頭辞だけ。"""

    def __init__(self, hosts: set[str], path_prefix: str):
        self.hosts, self.path_prefix = {h.lower() for h in hosts}, path_prefix

    def validate(self, url: str) -> str:
        p = urlparse(url)
        insecure = insecure_http_allowed()
        if p.scheme not in (("https", "http") if insecure else ("https",)):
            raise InvalidParamsError("通知先は https のみ" if not insecure else "通知先は http か https のみ")
        if p.username or p.password or p.query or p.fragment:
            raise InvalidParamsError("通知先に、userinfo・クエリ・フラグメントは使えない")
        if not self.hosts or (p.hostname or "").lower() not in self.hosts:
            raise InvalidParamsError("通知先のホストが許可されていない")
        if not insecure and p.port not in (None, 443):
            raise InvalidParamsError("通知先のポートが許可されていない")
        if not p.path.startswith(self.path_prefix) or ".." in p.path:
            raise InvalidParamsError("通知先のパスが許可されていない")
        return url


class ValidatingPushConfigStore(InMemoryPushNotificationConfigStore):
    """登録時に、通知先を検証する。1 つの Task に登録できる通知先の数も制限する。"""

    def __init__(self, policy: NotifyUrlPolicy, max_per_task: int = 2):
        super().__init__(owner_resolver=resolve_owner)
        self.policy, self.max_per_task = policy, max_per_task

    async def set_info(self, task_id: str, notification_config: TaskPushNotificationConfig, context: ServerCallContext) -> None:
        if not notification_config.url:
            # SDK は、通知先を指定しない SendMessage でも、空の設定で set_info を呼ぶ (message 型は、未指定でも真と判定されるため)。何も登録しない。
            # 明示的な登録 (CreateTaskPushNotificationConfig) の空 URL は、ハンドラーで拒否する
            return
        self.policy.validate(notification_config.url)
        cfg = TaskPushNotificationConfig()
        cfg.CopyFrom(notification_config)
        cfg.ClearField("token")            # クライアントが指定した token と authentication は、保存しない (使わない)
        cfg.ClearField("authentication")
        existing = await self.get_info(task_id, context)
        if len(existing) >= self.max_per_task and not any(c.id == (cfg.id or task_id) for c in existing):
            raise InvalidParamsError("1 つの Task に登録できる通知先の数の上限を超えた")
        await super().set_info(task_id, cfg, context)
        log.info("push config set task=%s path=%s", task_id, urlparse(cfg.url).path)


def _terminal(body: dict) -> bool:
    su = body.get("statusUpdate") or (body.get("task") or {})
    state = (su.get("status") or {}).get("state", "")
    return state.replace("TASK_STATE_", "").lower() in TERMINAL_FIELDS


class QueuedPushSender(PushNotificationSender):
    def __init__(self, config_store: ValidatingPushConfigStore, policy: NotifyUrlPolicy,
                 token_provider: Callable[[], Awaitable[str]], http: httpx.AsyncClient | None = None,
                 max_attempts: int = 5, backoff: float = 1.0, deadline_seconds: float = 120, per_attempt_timeout: float = 10,
                 idle_seconds: float = 600):
        self.store, self.policy, self.token_provider = config_store, policy, token_provider
        self.http = http or httpx.AsyncClient(timeout=per_attempt_timeout, follow_redirects=False, verify=verify_context())
        self.max_attempts, self.backoff, self.deadline, self.idle_seconds = max_attempts, backoff, deadline_seconds, idle_seconds
        self._seq: dict[str, int] = {}
        self._queues: dict[tuple[str, str], asyncio.Queue] = {}
        self._workers: dict[tuple[str, str], asyncio.Task] = {}
        # 通知の結果。Task の状態とは別 (通知の失敗は、Task の失敗ではない)
        self.stats: dict[str, dict] = {}

    async def send_notification(self, task_id: str, event: PushNotificationEvent) -> None:
        configs = await self.store.get_info_for_dispatch(task_id)
        if not configs:
            return
        self._seq[task_id] = seq = self._seq.get(task_id, 0) + 1
        body = MessageToDict(to_stream_response(event))
        st = self.stats.setdefault(task_id, {"queued": 0, "delivered": 0, "failed": 0, "attempts": 0, "last_error": ""})
        for cfg in configs:
            key = (task_id, cfg.id)
            q = self._queues.setdefault(key, asyncio.Queue())
            st["queued"] += 1
            q.put_nowait((cfg.url, body, seq, str(uuid.uuid4())))
            if key not in self._workers or self._workers[key].done():
                self._workers[key] = asyncio.create_task(self._run(key, q))

    async def _run(self, key: tuple[str, str], q: asyncio.Queue) -> None:
        task_id = key[0]
        while True:
            try:
                url, body, seq, nid = await asyncio.wait_for(q.get(), timeout=self.idle_seconds)
            except asyncio.TimeoutError:
                if q.empty():
                    break
                continue
            ok = await self._deliver(task_id, url, body, seq, nid)
            st = self.stats[task_id]
            st["delivered" if ok else "failed"] += 1
            if _terminal(body):    # 終端状態の通知を送ったら (または諦めたら)、この Task の通知は終わり
                break
        self._queues.pop(key, None)
        self._workers.pop(key, None)

    async def _deliver(self, task_id: str, url: str, body: dict, seq: int, nid: str) -> bool:
        st = self.stats[task_id]
        started = time.monotonic()
        try:
            self.policy.validate(url)   # 送信時にも検証する (設定の保存後に、方針が変わった場合に備える)
        except InvalidParamsError as e:
            st["last_error"] = f"invalid_url: {e.message}"
            log.warning("push dropped task=%s reason=invalid_url", task_id)
            return False
        for attempt in range(1, self.max_attempts + 1):
            st["attempts"] += 1
            retry = True
            try:
                token = await self.token_provider()
                r = await self.http.post(url, json=body, headers={
                    "Authorization": f"Bearer {token}", "X-A2A-Task-Id": task_id,
                    "X-A2A-Notification-Id": nid, "X-A2A-Notification-Seq": str(seq)})
                if r.is_success:
                    log.info("push delivered task=%s seq=%d attempt=%d", task_id, seq, attempt)
                    return True
                retry = r.status_code in (408, 429) or r.status_code >= 500
                st["last_error"] = f"http_{r.status_code}"
            except Exception as e:  # noqa: BLE001  token を含み得る例外の本文は、記録しない
                st["last_error"] = f"error_{type(e).__name__}"
            log.warning("push failed task=%s seq=%d attempt=%d error=%s", task_id, seq, attempt, st["last_error"])
            wait = self.backoff * 2 ** (attempt - 1)
            if not retry or attempt == self.max_attempts or time.monotonic() - started + wait > self.deadline:
                return False
            await asyncio.sleep(wait)
        return False

    async def aclose(self) -> None:
        for w in self._workers.values():
            w.cancel()
        await self.http.aclose()
