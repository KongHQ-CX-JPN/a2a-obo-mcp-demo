"""長時間タスクのデモ処理 (report ドメイン)。段階的にレポートを作成する、時間と進捗を制御できる模擬処理 (LLM も MCP も呼ばない)。

SDK の Task の流れ: 最初に Task (submitted) を積む → working → 段階ごとに、状態の更新と、成果物 (artifact) の追記 → completed。
- 受付 (SendMessage の returnImmediately、または SendStreamingMessage) は、最初の Task を積んだ時点で返る。処理は、受付の接続から独立して続く
- 取消: SDK が、実行中の処理を止めてから、cancel() を呼ぶ。ここで、canceled を積む。完了と競合したら、終端状態を後から上書きしない
- 期限: Task 全体の実行期限 (task_deadline_seconds) を超えたら、failed (metadata.reason: deadline_exceeded)
- デモの制御: メッセージの metadata.demo で、{stages, stage_seconds, fail_at} を指定できる。サーバ側の上限 (max_stages、max_stage_seconds) までに制限する
  fail_at は、その段階で失敗させる (失敗の表示を確かめるため)
"""
import asyncio
import logging

from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.server.tasks.task_updater import TaskUpdater
from a2a.types.a2a_pb2 import TaskState
from a2a.utils.errors import InvalidParamsError

from .config import Settings

log = logging.getLogger("adapter.report")
MAX_TOPIC_CHARS = 500

STAGES = [
    ("情報収集", "対象企業の公開情報と、直近の開示資料を集めた。"),
    ("決算データの取得", "直近 4 四半期の売上高・営業利益・EPS を取得した (デモ用の模擬データ)。"),
    ("指標の分析", "前年同期比と、セグメント別の寄与を整理した。"),
    ("リスクの整理", "為替・原材料・規制の観点で、主なリスクを整理した。"),
    ("要約の作成", "経営陣のコメントと、市場の見方を、3 点に要約した。"),
    ("レポートの整形", "見出し・表・注記を整え、提出用の体裁にした。"),
    ("最終確認", "数値と出典を、再度突き合わせた。"),
    ("配信準備", "配信先ごとの要約版を用意した。"),
    ("品質チェック", "表記ゆれと単位を確認した。"),
    ("承認フラグの確認", "社内承認のフラグを確認した (デモでは自動で通過)。"),
]


def demo_params(context: RequestContext, s: Settings) -> tuple[int, float, int | None]:
    """metadata.demo を読み、サーバ側の上限に収める。不正な値は InvalidParams (Task は作らない)。"""
    meta: dict = {}
    if context.message is not None and context.message.HasField("metadata"):
        raw = dict(context.message.metadata).get("demo")
        meta = dict(raw) if raw is not None and hasattr(raw, "items") else {}
    try:
        stages = int(meta.get("stages", 6))
        seconds = float(meta.get("stage_seconds", 5))
        fail_at = int(meta["fail_at"]) if meta.get("fail_at") is not None else None
    except (TypeError, ValueError):
        raise InvalidParamsError("demo の指定が不正") from None
    if not 1 <= stages <= s.max_stages or not 0 <= seconds <= s.max_stage_seconds:
        raise InvalidParamsError(f"demo の指定が範囲外 (stages は 1〜{s.max_stages}、stage_seconds は 0〜{s.max_stage_seconds})")
    if fail_at is not None and not 1 <= fail_at <= stages:
        raise InvalidParamsError("fail_at は、1 から stages の間")
    return stages, seconds, fail_at


class ReportExecutor(AgentExecutor):
    def __init__(self, s: Settings):
        self.s = s
        self._done: set[str] = set()   # 終端状態を積んだ Task。取消が、完了を上書きしないために覚える

    def _finish(self, task_id: str) -> None:
        if len(self._done) > 1000:
            self._done.clear()
        self._done.add(task_id)

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if not context.call_context.state.get("claims"):   # ミドルウェアで検証済みのはず。到達しない想定
            raise InvalidParamsError("認証済みの token がない")
        topic = context.get_user_input().strip()
        if not topic:
            raise InvalidParamsError("テーマが空")
        if len(topic) > MAX_TOPIC_CHARS:
            raise InvalidParamsError("テーマが長すぎる")
        stages, seconds, fail_at = demo_params(context, self.s)

        task_id, context_id = context.task_id, context.context_id
        await event_queue.enqueue_event(new_task_from_user_message(context.message))   # 受付 (submitted)。受付の応答は、ここで返る
        up = TaskUpdater(event_queue, task_id, context_id)
        log.info("task accepted task=%s stages=%d stage_seconds=%s", task_id, stages, seconds)
        try:
            async with asyncio.timeout(self.s.task_deadline_seconds):
                await up.start_work(up.new_agent_message([new_text_part("作業を開始した")]))
                await up.add_artifact([new_text_part(f"# {topic}\n\n")], artifact_id="report", name="レポート", append=False, last_chunk=False)
                for i in range(1, stages + 1):
                    name, body = STAGES[(i - 1) % len(STAGES)]
                    await up.update_status(TaskState.TASK_STATE_WORKING, up.new_agent_message([new_text_part(f"段階 {i}/{stages}: {name}")]),
                                           metadata={"progress": {"stage": i, "stages": stages, "name": name}})
                    await asyncio.sleep(seconds)
                    if fail_at == i:
                        self._finish(task_id)
                        await up.failed(up.new_agent_message([new_text_part(f"段階 {i} ({name}) で失敗した (デモの指定)")]))
                        return
                    await up.add_artifact([new_text_part(f"## {i}. {name}\n{body}\n\n")], artifact_id="report", append=True, last_chunk=(i == stages))
                self._finish(task_id)
                await up.complete(up.new_agent_message([new_text_part("レポートを作成した")]))
        except TimeoutError:
            self._finish(task_id)
            await up.update_status(TaskState.TASK_STATE_FAILED,
                                   up.new_agent_message([new_text_part(f"実行期限 ({int(self.s.task_deadline_seconds)} 秒) を超えた")]),
                                   metadata={"reason": "deadline_exceeded"})

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        task_id = context.task_id
        if task_id in self._done:   # 完了・失敗と競合したときは、終端状態を後から上書きしない
            return
        self._finish(task_id)
        up = TaskUpdater(event_queue, task_id, context.context_id)
        await up.cancel(up.new_agent_message([new_text_part("取消の要求を受け付けた")]))
