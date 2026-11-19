"""Webhook 受信 (A2A の Push 通知) の保存と、画面への配信。ドメイン Agent → notify-relay /hooks/a2a/{登録ID} → (SSE / 照会) → 画面。

受信側の責務 (A2A の通知のセキュリティ):
- 送信元の認証: Agent のサービス token (demo_common/auth.py の ServiceTokenValidator)。利用者の token ではない
- 想定した Task か: 画面が、Task を開始する前に、登録 (registration) を作る。通知先の URL の末尾が、その登録 ID (推測できない値)。
  登録を持たない ID、期限切れの登録、登録に結び付いた Task と違う Task の通知は、拒否する。
  (登録 ID は URL に含まれるが、秘密ではない: 認証は、サービス token が行う。通知先の設定に、秘密を載せない設計)
- 重複: 通知 ID (X-A2A-Notification-Id) が同じなら、保存せず、2xx を返す (再送は、同じ ID)
- 順序の逆転: 連番 (X-A2A-Notification-Seq) で判定する。古い連番の通知は、記録するが、状態は更新しない。終端状態は、後から上書きしない
- 保存してから 2xx を返す。登録ごとの件数、登録の期限に上限を設ける
- 画面向けの取得 (照会・SSE) は、登録を作った利用者 (oid) だけ
"""
import asyncio
import secrets
import time

TERMINAL = {"completed", "failed", "canceled", "rejected"}
MAX_PER_REGISTRATION = 200
MAX_TEXT = 200


class HookReject(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def short_state(state: str) -> str:
    return (state or "").replace("TASK_STATE_", "").lower()


def _text(status: dict) -> str:
    parts = ((status or {}).get("message") or {}).get("parts") or []
    return " ".join(p.get("text", "") for p in parts if isinstance(p, dict) and "text" in p)[:MAX_TEXT]


def event_of(body: dict) -> tuple[str, str, str, str]:
    """通知の本文 (A2A v1.0 の StreamResponse) から、(Task ID、種別、状態、状態のメッセージ) を読む。"""
    if "statusUpdate" in body:
        e = body["statusUpdate"]
        st = e.get("status") or {}
        return e.get("taskId", ""), "status", short_state(st.get("state", "")), _text(st)
    if "artifactUpdate" in body:
        return body["artifactUpdate"].get("taskId", ""), "artifact", "", ""
    if "task" in body:
        t = body["task"]
        st = t.get("status") or {}
        return t.get("id", ""), "task", short_state(st.get("state", "")), _text(st)
    return "", "", "", ""


class NotificationStore:
    def __init__(self, ttl_seconds: float = 3600, max_registrations: int = 500, clock=time.monotonic):
        self.ttl, self.max_registrations, self._clock = ttl_seconds, max_registrations, clock
        self._regs: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._changed = asyncio.Condition()   # 通知が増えたことを、SSE の購読者に知らせる

    def _purge(self) -> None:
        now = self._clock()
        for k in [k for k, r in self._regs.items() if now > r["expires"]]:
            del self._regs[k]

    async def register(self, oid: str) -> str:
        """Task を開始する前に呼ぶ。通知先の URL に使う登録 ID (推測できない値) を返す。"""
        async with self._lock:
            self._purge()
            if len(self._regs) >= self.max_registrations:
                raise HookReject(429, "too_many_registrations", "登録数の上限を超えた")
            rid = secrets.token_urlsafe(16)
            self._regs[rid] = {"oid": oid, "task_id": None, "expires": self._clock() + self.ttl, "seen": set(), "items": [],
                               "state": "", "state_seq": 0, "last_seq": 0}
            return rid

    async def bind(self, rid: str, oid: str, task_id: str) -> None:
        async with self._lock:
            r = self._regs.get(rid)
            if not r or r["oid"] != oid:
                raise HookReject(404, "unknown_registration", "登録がない")
            if r["task_id"] not in (None, task_id):
                raise HookReject(409, "task_mismatch", "登録に結び付いた Task と違う")
            r["task_id"] = task_id

    async def accept(self, rid: str, header_task_id: str, nid: str, seq: int, body: dict) -> str:
        """通知を保存する。戻り値: stored / duplicate。拒否は HookReject。"""
        task_id, kind, state, text = event_of(body)
        if not task_id or not kind:
            raise HookReject(400, "bad_notification", "通知の本文が、A2A の StreamResponse ではない")
        if header_task_id and header_task_id != task_id:
            raise HookReject(400, "task_mismatch", "ヘッダーと本文の Task ID が違う")
        if not nid or seq < 1:
            raise HookReject(400, "bad_notification", "通知 ID と連番が必要")
        async with self._lock:
            self._purge()
            r = self._regs.get(rid)
            if not r:
                raise HookReject(404, "unknown_registration", "想定していない通知先 (登録がない、または期限切れ)")
            if r["task_id"] is None:
                r["task_id"] = task_id            # 最初の通知で結び付ける (画面の bind が、通知より遅れた場合)
            elif r["task_id"] != task_id:
                raise HookReject(409, "task_mismatch", "登録に結び付いた Task と違う Task の通知")
            if nid in r["seen"]:
                return "duplicate"
            if len(r["items"]) >= MAX_PER_REGISTRATION:
                raise HookReject(429, "too_many_notifications", "この登録の通知数の上限を超えた")
            r["seen"].add(nid)
            late = seq < r["last_seq"]
            r["last_seq"] = max(r["last_seq"], seq)
            applied = False
            if state and not late and r["state"] not in TERMINAL and seq > r["state_seq"]:
                r["state"], r["state_seq"], applied = state, seq, True   # 終端状態は、後から上書きしない。古い連番は、状態を更新しない
            r["items"].append({"seq": seq, "id": nid, "kind": kind, "state": state, "text": text, "task_id": task_id, "late": late,
                               "state_applied": applied, "received_at": time.time()})
        async with self._changed:
            self._changed.notify_all()
        return "stored"

    async def view(self, rid: str, oid: str) -> dict | None:
        """登録を作った利用者だけが、見られる。なければ None (他人の登録も None。存在を区別しない)。"""
        async with self._lock:
            self._purge()
            r = self._regs.get(rid)
            if not r or r["oid"] != oid:
                return None
            return {"task_id": r["task_id"], "state": r["state"], "count": len(r["items"]),
                    "items": sorted(r["items"], key=lambda i: i["seq"])}

    async def stream(self, rid: str, oid: str, keepalive: float = 15, max_seconds: float | None = None):
        """通知を、届いた順に流す (SSE 用の非同期ジェネレーター)。item (dict) を yield し、保存済みの通知は先に流す。
        Task が終端状態になったら、流し終えて終了する。keepalive 秒、新しい通知がなければ None を yield する (接続を保つ合図)。
        登録がない・所有者が違うときは、最初に HookReject (404) を投げる。"""
        deadline = None if max_seconds is None else self._clock() + max_seconds
        sent = 0
        first = True
        while True:
            async with self._lock:
                self._purge()
                r = self._regs.get(rid)
                if not r or r["oid"] != oid:
                    if first:
                        raise HookReject(404, "unknown_registration", "登録がない")
                    return   # 期限切れ
                items = r["items"][sent:]
                terminal = r["state"] in TERMINAL
            first = False
            for it in items:
                sent += 1
                yield it
            if terminal and not items:
                return
            if terminal:
                continue   # 残りを流し切ってから終了する
            if deadline is not None and self._clock() >= deadline:
                return
            try:
                async with self._changed:
                    await asyncio.wait_for(self._changed.wait(), timeout=keepalive)
            except asyncio.TimeoutError:
                yield None
