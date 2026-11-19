"""A2A のリクエストハンドラ。SDK の DefaultRequestHandler (V2) に、次の 4 つを足す。

1. 所有者の確認: SDK は、実行中の Task を、Task ID だけで引く (ActiveTaskRegistry)。このため、所有者の紐付け (owner.py) だけでは、
   別の利用者が Task ID を知っていると、実行中の Task を購読 (SubscribeToTask) と取消 (CancelTask) できる。
   取消と購読では、先に task_store.get (所有者で絞る) で確認する。見つからないときは、存在しない場合と区別せず TaskNotFound にする
2. 同時実行の上限: 所有者ごとと全体の、実行中 Task 数。購読 (SSE) の接続数も、所有者ごとと全体で制限する
3. 受付の重複排除: 同じ利用者が、同じ messageId で、新しい Task を再度受け付けさせても、2 つめを起動せず、最初の Task を返す
   (クライアントのタイムアウトによる再試行)。保存は task_store と同じ期間
4. 購読・通知先の設定も、所有者が合わない Task には効かない (SDK は、通知先の設定のとき task_store.get で確認する。ここでは、念のため保証を確認するテストを置く)
"""
import time
from collections.abc import AsyncGenerator

from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.types.a2a_pb2 import TaskPushNotificationConfig, Message, SendMessageRequest, SubscribeToTaskRequest, CancelTaskRequest, Task
from a2a.utils.errors import InvalidParamsError, TaskNotFoundError

from demo_common.owner import resolve_owner
from demo_common.taskstore import OwnerScopedTaskStore, is_terminal


class GuardedHandler(DefaultRequestHandler):
    def __init__(self, *a, task_store: OwnerScopedTaskStore, max_active_per_owner: int = 3, max_active_total: int = 20,
                 max_streams_per_owner: int = 3, max_streams_total: int = 30, dedupe_seconds: float = 3600, **kw):
        super().__init__(*a, task_store=task_store, **kw)
        self._store = task_store
        self._max_active_owner, self._max_active_total = max_active_per_owner, max_active_total
        self._max_streams_owner, self._max_streams_total = max_streams_per_owner, max_streams_total
        self._dedupe_seconds = dedupe_seconds
        self._streams: dict[str, int] = {}
        self._seen: dict[tuple[str, str], tuple[str, float]] = {}   # (owner, messageId) -> (task_id, 時刻)

    # --- 所有者の確認 ---
    async def _require_owned(self, task_id: str, context: ServerCallContext) -> None:
        if not await self.task_store.get(task_id, context):
            raise TaskNotFoundError

    async def on_cancel_task(self, params: CancelTaskRequest, context: ServerCallContext) -> Task | None:
        await self._require_owned(params.id, context)
        return await super().on_cancel_task(params, context)

    async def on_subscribe_to_task(self, params: SubscribeToTaskRequest, context: ServerCallContext) -> AsyncGenerator:
        await self._require_owned(params.id, context)
        async for e in self._limited_stream(context, super().on_subscribe_to_task(params, context)):
            yield e

    async def on_create_task_push_notification_config(self, params: TaskPushNotificationConfig, context: ServerCallContext):
        await self._require_owned(params.task_id, context)
        if not params.url:
            raise InvalidParamsError("通知先の URL がない")
        return await super().on_create_task_push_notification_config(params, context)

    # --- 購読 (SSE) の接続数の上限 ---
    async def _limited_stream(self, context: ServerCallContext, stream: AsyncGenerator) -> AsyncGenerator:
        owner = resolve_owner(context)
        if self._streams.get(owner, 0) >= self._max_streams_owner or sum(self._streams.values()) >= self._max_streams_total:
            await stream.aclose()
            raise InvalidParamsError("STREAM_LIMIT_EXCEEDED: 購読の同時接続数の上限を超えた")
        self._streams[owner] = self._streams.get(owner, 0) + 1
        try:
            async for e in stream:
                yield e
        finally:
            self._streams[owner] -= 1
            if not self._streams[owner]:
                del self._streams[owner]
            await stream.aclose()

    # --- 新しい Task の受付: 上限と重複排除 ---
    def _admit(self, params: SendMessageRequest, context: ServerCallContext) -> tuple[str, str | None]:
        """新しい Task のときだけ、上限を確認する。同じ messageId の再送なら、最初の task_id を返す。"""
        owner = resolve_owner(context)
        if params.message.task_id:   # 既存の Task への追加の入力。新しい Task ではない
            return owner, None
        self._forget_old()
        seen = self._seen.get((owner, params.message.message_id)) if params.message.message_id else None
        if seen:
            return owner, seen[0]
        if self._store.active_count(owner) >= self._max_active_owner:
            raise InvalidParamsError(f"TASK_LIMIT_EXCEEDED: 実行中の Task が、利用者ごとの上限 ({self._max_active_owner}) に達している")
        if self._store.active_count() >= self._max_active_total:
            raise InvalidParamsError(f"TASK_LIMIT_EXCEEDED: 実行中の Task が、全体の上限 ({self._max_active_total}) に達している")
        return owner, None

    def _forget_old(self) -> None:
        now = time.monotonic()
        for k, (_, ts) in list(self._seen.items()):
            if now - ts > self._dedupe_seconds:
                del self._seen[k]

    def _remember(self, owner: str, message_id: str, task_id: str) -> None:
        if message_id:
            self._seen.setdefault((owner, message_id), (task_id, time.monotonic()))

    async def on_message_send(self, params: SendMessageRequest, context: ServerCallContext) -> Message | Task:
        owner, dup = self._admit(params, context)
        if dup:
            existing = await self.task_store.get(dup, context)
            if existing:
                return existing
        new_message_id = "" if params.message.task_id else params.message.message_id   # 受付の後は、SDK が task_id を埋めるので、先に控える
        result = await super().on_message_send(params, context)
        if isinstance(result, Task):
            self._remember(owner, new_message_id, result.id)
        return result

    async def on_message_send_stream(self, params: SendMessageRequest, context: ServerCallContext) -> AsyncGenerator:
        owner, dup = self._admit(params, context)
        existing = await self.task_store.get(dup, context) if dup else None
        if existing:   # 2 つめは起動しない。最初の Task が終わっていれば、その Task を返し、実行中なら、購読させる
            if is_terminal(existing):
                yield existing
            else:
                async for e in self.on_subscribe_to_task(SubscribeToTaskRequest(id=dup), context):
                    yield e
            return
        new_message_id = "" if params.message.task_id else params.message.message_id
        async for e in self._limited_stream(context, super().on_message_send_stream(params, context)):
            tid = getattr(e, "id", "") or getattr(e, "task_id", "")
            if tid:
                self._remember(owner, new_message_id, tid)
            yield e
