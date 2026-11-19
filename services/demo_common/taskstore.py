"""Task の保存。所有者ごとに分け、保存期間と件数を制限する (メモリのみ。複数レプリカ・再起動の復旧は対象外)。

- 所有者は resolve_owner (tid:oid)。別の所有者の Task は get / list / delete のどれでも見えない
- 終端状態 (completed / failed / canceled / rejected) の Task は、retention 秒を過ぎたら捨てる
- 所有者ごと、全体の保存件数に上限を設ける (超えたら、古い終端状態の Task から捨てる)
- 保存・取得は、コピーで渡す (呼び出し側の変更が、保存済みの Task に及ばない)
"""
import asyncio
import time

from a2a.server.context import ServerCallContext
from a2a.server.tasks.task_store import TaskStore
from a2a.types.a2a_pb2 import ListTasksRequest, ListTasksResponse, Task, TaskState

from .owner import resolve_owner

TERMINAL = {TaskState.TASK_STATE_COMPLETED, TaskState.TASK_STATE_FAILED, TaskState.TASK_STATE_CANCELED, TaskState.TASK_STATE_REJECTED}


def is_terminal(task: Task) -> bool:
    return task.status.state in TERMINAL


class OwnerScopedTaskStore(TaskStore):
    def __init__(self, retention_seconds: float = 3600, max_per_owner: int = 50, max_total: int = 500, clock=time.monotonic):
        self.retention, self.max_per_owner, self.max_total, self._clock = retention_seconds, max_per_owner, max_total, clock
        self._tasks: dict[str, dict[str, tuple[Task, float]]] = {}   # owner -> task_id -> (task, 最終更新)
        self._lock = asyncio.Lock()

    def _purge(self) -> None:
        now = self._clock()
        for owner, tasks in list(self._tasks.items()):
            for tid, (t, ts) in list(tasks.items()):
                if is_terminal(t) and now - ts > self.retention:
                    del tasks[tid]
            if not tasks:
                del self._tasks[owner]

    def _evict(self, owner: str) -> None:
        """上限を超えたら、終端状態の Task を、古い順に捨てる。実行中の Task は捨てない。"""
        def drop(tasks: dict, limit: int):
            while len(tasks) > limit:
                done = sorted(((ts, tid) for tid, (t, ts) in tasks.items() if is_terminal(t)))
                if not done:
                    return
                del tasks[done[0][1]]
        drop(self._tasks.get(owner, {}), self.max_per_owner)
        while sum(len(v) for v in self._tasks.values()) > self.max_total:
            flat = sorted((ts, o, tid) for o, v in self._tasks.items() for tid, (t, ts) in v.items() if is_terminal(t))
            if not flat:
                return
            _, o, tid = flat[0]
            del self._tasks[o][tid]
            if not self._tasks[o]:
                del self._tasks[o]

    async def save(self, task: Task, context: ServerCallContext) -> None:
        owner = resolve_owner(context)
        copy = Task()
        copy.CopyFrom(task)
        async with self._lock:
            self._purge()
            self._tasks.setdefault(owner, {})[task.id] = (copy, self._clock())
            self._evict(owner)

    async def get(self, task_id: str, context: ServerCallContext) -> Task | None:
        owner = resolve_owner(context)
        async with self._lock:
            self._purge()
            hit = self._tasks.get(owner, {}).get(task_id)
        if not hit:
            return None
        copy = Task()
        copy.CopyFrom(hit[0])
        return copy

    async def list(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        owner = resolve_owner(context)
        async with self._lock:
            self._purge()
            tasks = [t for t, _ in self._tasks.get(owner, {}).values()]
        if params.context_id:
            tasks = [t for t in tasks if t.context_id == params.context_id]
        if params.status:
            tasks = [t for t in tasks if t.status.state == params.status]
        tasks.sort(key=lambda t: (t.status.timestamp.ToJsonString() if t.status.HasField("timestamp") else "", t.id), reverse=True)
        page = min(params.page_size or 50, 100)   # ページ送りは対象外 (上限件数が小さいため、最大 100 件を 1 ページで返す)
        out = []
        for t in tasks[:page]:
            c = Task()
            c.CopyFrom(t)
            out.append(c)
        return ListTasksResponse(tasks=out, total_size=len(tasks), page_size=page)

    async def delete(self, task_id: str, context: ServerCallContext) -> None:
        owner = resolve_owner(context)
        async with self._lock:
            tasks = self._tasks.get(owner, {})
            tasks.pop(task_id, None)
            if not tasks:
                self._tasks.pop(owner, None)

    # --- 上限の判定用 (A2A のメソッドではない) ---
    def active_count(self, owner: str | None = None) -> int:
        """実行中 (非終端) の Task 数。owner を指定すると、その所有者だけ。"""
        owners = [owner] if owner else list(self._tasks)
        return sum(1 for o in owners for t, _ in self._tasks.get(o, {}).values() if not is_terminal(t))
