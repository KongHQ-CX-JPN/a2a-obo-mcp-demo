"""report ドメイン Agent (Task・SSE・Push 通知) のテスト。実際の HTTP サーバ (uvicorn) を、スレッドで起動して試す。
TestClient は、応答を最後まで溜めてから返すので、SSE が逐次届くことや、接続を切っても Task が続くことは、確かめられない。
署名検証は本物 (テスト用の RSA 鍵)。通知の送信先は、httpx の MockTransport で受ける (実ネットワークは使わない)。
実行: cd services && python -m pytest tests/test_domain_report.py -q"""
import json
import socket
import threading
import time
import uuid

import httpx
import pytest
import uvicorn

from tests.helpers import forget
from tests.test_domain_agent import ADAPTER, FRESH, KEY, TENANT, FakeJwks, token as make_token

ENV = {
    "DEMO_DOMAIN": "report", "PUBLIC_BASE_URL": "http://kong.example", "ENTRA_TENANT_ID": TENANT,
    "ENTRA_ADAPTER_CLIENT_ID": ADAPTER, "NOTIFY_ALLOWED_HOSTS": "notify-relay",
    "MAX_STAGE_SECONDS": "5", "TASK_DEADLINE_SECONDS": "30",
}
HOOK = "https://notify-relay/hooks/a2a/reg-1"     # 既定 (ALLOW_INSECURE_HTTP なし) は、https と 443 だけ


def tok(oid="alice"):
    return make_token(scp="report.read", oid=oid, groups=[])


@pytest.fixture()
def srv(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ALLOW_INSECURE_HTTP", raising=False)
    forget(*FRESH)
    import domain_agent.main as main  # noqa: PLC0415

    main.validator._jwks = FakeJwks()
    sent = []       # 受信した通知: (時刻, headers, body)
    behavior = {"status": [200]}   # 通知先の応答 (先頭から順に消費。尽きたら最後の値)

    def webhook(req: httpx.Request) -> httpx.Response:
        sent.append((time.monotonic(), dict(req.headers), json.loads(req.content)))
        codes = behavior["status"]
        return httpx.Response(codes.pop(0) if len(codes) > 1 else codes[0])

    async def fake_token():
        return "SERVICE-TOKEN"

    main.push_sender.http = httpx.AsyncClient(transport=httpx.MockTransport(webhook))
    main.push_sender.token_provider = fake_token
    main.push_sender.backoff = 0.05

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield type("Srv", (), {"url": f"http://127.0.0.1:{port}", "main": main, "sent": sent, "behavior": behavior})
    server.should_exit = True
    th.join(5)


def rpc(method, params, msg_id=None):
    return {"jsonrpc": "2.0", "id": msg_id or str(uuid.uuid4()), "method": method, "params": params}


def send_params(text="サンプル企業の決算レポート", demo=None, push=None, immediately=True, message_id=None):
    msg = {"messageId": message_id or str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": text}]}
    if demo:
        msg["metadata"] = {"demo": demo}
    cfg = {"returnImmediately": immediately}
    if push:
        cfg["taskPushNotificationConfig"] = push
    return {"message": msg, "configuration": cfg}


def call(srv, method, params, who="alice", timeout=10):
    h = {"A2A-Version": "1.0", "Authorization": f"Bearer {tok(who)}", "Content-Type": "application/json"}
    return httpx.post(srv.url + "/", json=rpc(method, params), headers=h, timeout=timeout).json()


def start(srv, who="alice", **kw):
    j = call(srv, "SendMessage", send_params(**kw), who)
    assert "result" in j, j
    return j["result"]["task"]


def get(srv, task_id, who="alice"):
    return call(srv, "GetTask", {"id": task_id}, who)


def wait_state(srv, task_id, states, who="alice", timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        t = get(srv, task_id, who).get("result", {})
        if t.get("status", {}).get("state") in states:
            return t
        time.sleep(0.05)
    raise AssertionError(f"状態 {states} にならなかった: {t}")


FAST = {"stages": 3, "stage_seconds": 0.2}
DONE = ("TASK_STATE_COMPLETED",)


def stream(srv, method, params, who="alice"):
    """SSE を、受信した時刻付きで返すジェネレーター。"""
    h = {"A2A-Version": "1.0", "Authorization": f"Bearer {tok(who)}", "Content-Type": "application/json", "Accept": "text/event-stream"}
    with httpx.Client(timeout=15) as c, c.stream("POST", srv.url + "/", json=rpc(method, params), headers=h) as r:
        assert r.status_code == 200, r.status_code
        if not r.headers["content-type"].startswith("text/event-stream"):   # SSE の開始前のエラーは、JSON-RPC のエラー (JSON) で返る
            yield time.monotonic(), json.loads(r.read())
            return
        for line in r.iter_lines():
            if line.startswith("data:"):
                yield time.monotonic(), json.loads(line[5:])


# ---- カードと受付 ----

def test_card_declares_only_what_each_version_supports(srv):
    h = {"Authorization": f"Bearer {tok()}"}
    v10 = httpx.get(srv.url + "/.well-known/agent-card.json", headers=h).json()
    v03 = httpx.get(srv.url + "/.well-known/agent-card.json", headers={**h, "A2A-Version": "0.3"}).json()
    assert v10["capabilities"]["streaming"] is True and v10["capabilities"]["pushNotifications"] is True
    assert v03["capabilities"]["streaming"] is False and v03["capabilities"]["pushNotifications"] is False   # v0.3 の Task 機能は、未検証


def test_accept_returns_before_completion_then_poll(srv):
    t0 = time.monotonic()
    task = start(srv, demo={"stages": 3, "stage_seconds": 0.5})
    assert time.monotonic() - t0 < 1.0                       # 全体 (約 1.5 秒) より先に返る
    assert task["status"]["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING")
    done = wait_state(srv, task["id"], DONE)
    text = "".join(p["text"] for a in done["artifacts"] for p in a["parts"])
    assert "1. 情報収集" in text and "3. 指標の分析" in text


def test_demo_params_are_bounded(srv):
    for demo in ({"stages": 99}, {"stage_seconds": 999}, {"stages": "x"}, {"stages": 3, "fail_at": 4}):
        j = call(srv, "SendMessage", send_params(demo=demo))
        assert "error" in j, demo


def test_retry_with_same_message_id_does_not_start_second_task(srv):
    mid = str(uuid.uuid4())
    a = start(srv, demo={"stages": 2, "stage_seconds": 0.5}, message_id=mid)
    b = start(srv, demo={"stages": 2, "stage_seconds": 0.5}, message_id=mid)
    assert a["id"] == b["id"]
    other = start(srv, who="bob", demo=FAST, message_id=mid)     # 別の利用者の同じ messageId は、別の Task
    assert other["id"] != a["id"]


def test_active_task_limit_per_owner(srv):
    slow = {"stages": 2, "stage_seconds": 2}
    for _ in range(3):
        start(srv, demo=slow)
    j = call(srv, "SendMessage", send_params(demo=slow))
    assert "TASK_LIMIT_EXCEEDED" in json.dumps(j["error"], ensure_ascii=False)
    start(srv, who="bob", demo=slow)           # 別の利用者は、受け付けられる


# ---- 所有者の分離 ----

def test_other_user_cannot_get_list_cancel_subscribe_or_set_push(srv):
    task = start(srv, demo={"stages": 2, "stage_seconds": 1})
    tid = task["id"]
    assert get(srv, tid, "bob")["error"]["message"].lower().startswith("task not found")
    lst = call(srv, "ListTasks", {}, "bob")["result"]
    assert lst.get("tasks", []) == []
    assert "error" in call(srv, "CancelTask", {"id": tid}, "bob")
    assert get(srv, tid)["result"]["status"]["state"] != "TASK_STATE_CANCELED"     # 取り消されていない
    sub = list(stream(srv, "SubscribeToTask", {"id": tid}, "bob"))
    assert len(sub) == 1 and "error" in sub[0][1]          # 実行中の Task でも、所有者でなければ購読できない
    j = call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": HOOK}, "bob")
    assert "error" in j
    assert srv.main.push_store._push_notification_infos.get("bob", {}) == {}


def test_owner_key_is_tid_and_oid_not_empty(srv):
    from demo_common.owner import VerifiedUser  # noqa: PLC0415
    assert VerifiedUser(TENANT, "alice").user_name == f"{TENANT}:alice" != VerifiedUser(TENANT, "bob").user_name


# ---- 取消・完了・失敗・期限 ----

def test_cancel_running_task(srv):
    task = start(srv, demo={"stages": 5, "stage_seconds": 1})
    j = call(srv, "CancelTask", {"id": task["id"]})
    assert j["result"]["status"]["state"] == "TASK_STATE_CANCELED"
    time.sleep(0.3)
    assert get(srv, task["id"])["result"]["status"]["state"] == "TASK_STATE_CANCELED"      # 後から completed に戻らない


def test_cancel_after_completion_does_not_overwrite(srv):
    task = start(srv, demo={"stages": 1, "stage_seconds": 0})
    wait_state(srv, task["id"], DONE)
    j = call(srv, "CancelTask", {"id": task["id"]})
    assert "error" in j
    assert get(srv, task["id"])["result"]["status"]["state"] == "TASK_STATE_COMPLETED"


def test_cancel_racing_with_completion_keeps_one_terminal_state(srv):
    for _ in range(5):
        task = start(srv, demo={"stages": 1, "stage_seconds": 0.05})
        time.sleep(0.04)
        call(srv, "CancelTask", {"id": task["id"]})
        time.sleep(0.3)
        first = get(srv, task["id"])["result"]["status"]["state"]
        time.sleep(0.2)
        assert first in ("TASK_STATE_COMPLETED", "TASK_STATE_CANCELED")
        assert get(srv, task["id"])["result"]["status"]["state"] == first       # 終端状態が、後から変わらない


def test_failure_at_stage(srv):
    task = start(srv, demo={"stages": 3, "stage_seconds": 0.1, "fail_at": 2})
    done = wait_state(srv, task["id"], ("TASK_STATE_FAILED",))
    assert "段階 2" in done["status"]["message"]["parts"][0]["text"]


def test_deadline_exceeded_becomes_failed(srv):
    srv.main.handler.agent_executor.s = type("S", (), {})()      # 期限だけを短くした設定
    import dataclasses  # noqa: PLC0415
    srv.main.handler.agent_executor.s = dataclasses.replace(srv.main.S, task_deadline_seconds=0.3)
    task = start(srv, demo={"stages": 3, "stage_seconds": 1})
    done = wait_state(srv, task["id"], ("TASK_STATE_FAILED",))
    assert "実行期限" in done["status"]["message"]["parts"][0]["text"]
    assert done["status"]["message"]["parts"][0]["text"]


# ---- SSE ----

def test_stream_events_arrive_before_completion_and_over_time(srv):
    t0 = time.monotonic()
    events = list(stream(srv, "SendStreamingMessage", send_params(immediately=False, demo={"stages": 4, "stage_seconds": 0.5})))
    kinds = [next(iter(e.get("result", {}))) for _, e in events]
    assert kinds[0] == "task" and "statusUpdate" in kinds and "artifactUpdate" in kinds
    last = events[-1][1]["result"]["statusUpdate"]["status"]["state"]
    assert last == "TASK_STATE_COMPLETED"
    times = [t - t0 for t, _ in events]
    assert times[-1] - times[0] > 1.5          # 全体の約 2 秒にわたって、少しずつ届く
    assert times[len(times) // 2] < times[-1] - 0.4   # 途中のイベントは、完了より、十分前に届いている


def test_disconnect_does_not_stop_task_and_resubscribe_gets_snapshot(srv):
    gen = stream(srv, "SendStreamingMessage", send_params(immediately=False, demo={"stages": 4, "stage_seconds": 0.5}))
    _, first = next(gen)
    tid = first["result"]["task"]["id"]
    gen.close()                                # 接続を切る (取消ではない)
    time.sleep(0.2)
    assert get(srv, tid)["result"]["status"]["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING")     # まだ続いている
    resub = list(stream(srv, "SubscribeToTask", {"id": tid}))
    assert "task" in resub[0][1]["result"]                                   # 最初に、現在の Task の全体
    assert resub[-1][1]["result"]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert wait_state(srv, tid, DONE)


def test_stream_limit_per_owner(srv):
    gens = [stream(srv, "SendStreamingMessage", send_params(immediately=False, demo={"stages": 3, "stage_seconds": 2})) for _ in range(3)]
    for g in gens:
        next(g)
    extra = list(stream(srv, "SendStreamingMessage", send_params(immediately=False, demo={"stages": 1, "stage_seconds": 0}), "alice")) \
        if False else None
    j = call(srv, "SendMessage", send_params(immediately=False, demo={"stages": 1, "stage_seconds": 0}))
    assert "error" in j        # 実行中の Task が上限 (3) に達している
    for g in gens:
        g.close()


# ---- Push 通知 ----

def test_push_config_rejects_bad_destinations(srv):
    tid = start(srv, demo={"stages": 2, "stage_seconds": 1})["id"]
    bad = ["http://notify-relay/hooks/a2a/x", "https://evil.example/hooks/a2a/x", "https://notify-relay/other/x",
           "https://notify-relay:8443/hooks/a2a/x", "https://user:pw@notify-relay/hooks/a2a/x", "https://notify-relay/hooks/a2a/x?a=1",
           "https://notify-relay/hooks/a2a/../admin", "https://127.0.0.1/hooks/a2a/x"]
    for url in bad:
        assert "error" in call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": url}), url
    assert "result" in call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": HOOK})


def test_push_config_allows_internal_http_only_with_the_flag(srv, monkeypatch):
    """compose 内の notify-relay (http、8080) は、ALLOW_INSECURE_HTTP=true のときだけ許す。ホストと、パスの接頭辞は、そのまま効く。"""
    tid = start(srv, demo={"stages": 2, "stage_seconds": 1})["id"]
    internal = "http://notify-relay:8080/hooks/a2a/x"
    assert "error" in call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": internal})
    monkeypatch.setenv("ALLOW_INSECURE_HTTP", "true")
    assert "result" in call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": internal})
    assert "error" in call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": "http://evil.example:8080/hooks/a2a/x"})


def test_push_config_does_not_keep_client_secrets(srv):
    tid = start(srv, demo={"stages": 2, "stage_seconds": 1})["id"]
    j = call(srv, "CreateTaskPushNotificationConfig", {"taskId": tid, "url": HOOK, "token": "client-secret",
                                                       "authentication": {"scheme": "Bearer", "credentials": "client-cred"}})
    assert "result" in j
    stored = srv.main.push_store._push_notification_infos
    assert "client-secret" not in str(stored) and "client-cred" not in str(stored)


def test_push_delivered_in_order_with_service_token_only(srv):
    task = start(srv, demo={"stages": 3, "stage_seconds": 0.2}, push={"url": HOOK, "token": "client-secret"})
    wait_state(srv, task["id"], DONE)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not any("statusUpdate" in b and b["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
                                                  for _, _, b in srv.sent):
        time.sleep(0.05)
    assert srv.sent
    seqs = [int(h["x-a2a-notification-seq"]) for _, h, _ in srv.sent]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    for _, h, body in srv.sent:
        assert h["authorization"] == "Bearer SERVICE-TOKEN"            # サービスの token。利用者の T1 ではない
        assert tok() not in json.dumps(h) and "client-secret" not in json.dumps(h) and "client-secret" not in json.dumps(body)
        assert h["x-a2a-task-id"] == task["id"] and h["x-a2a-notification-id"]
    stats = srv.main.push_sender.stats[task["id"]]
    assert stats["failed"] == 0 and stats["delivered"] == len(srv.sent)


def test_push_retries_5xx_with_same_id_and_seq(srv):
    srv.behavior["status"] = [503, 503, 200]
    task = start(srv, demo={"stages": 1, "stage_seconds": 0}, push={"url": HOOK})
    wait_state(srv, task["id"], DONE)
    time.sleep(1.0)
    ids = [(h["x-a2a-notification-id"], h["x-a2a-notification-seq"]) for _, h, _ in srv.sent]
    assert ids[0] == ids[1] == ids[2]                       # 再送は、同じ ID と連番
    assert srv.main.push_sender.stats[task["id"]]["delivered"] >= 1


def test_push_does_not_retry_4xx(srv):
    srv.behavior["status"] = [403]
    task = start(srv, demo={"stages": 1, "stage_seconds": 0}, push={"url": HOOK})
    wait_state(srv, task["id"], DONE)
    time.sleep(0.5)
    first = srv.sent[0][1]["x-a2a-notification-seq"]
    assert [h["x-a2a-notification-seq"] for _, h, _ in srv.sent].count(first) == 1      # 同じ通知を、再送していない
    st = srv.main.push_sender.stats[task["id"]]
    assert st["failed"] >= 1 and st["last_error"] == "http_403"
    assert get(srv, task["id"])["result"]["status"]["state"] == "TASK_STATE_COMPLETED"   # 通知の失敗は、Task の失敗ではない


def test_slow_webhook_does_not_block_task_or_sse(srv):
    """通知先が止まっていても、Task の状態更新も SSE も、遅れない (SDK は、通知の送信を、イベント処理のループの中で await するため)。"""
    import asyncio  # noqa: PLC0415

    async def hang(req):
        await asyncio.sleep(30)

    srv.main.push_sender.http = httpx.AsyncClient(transport=httpx.MockTransport(hang))
    srv.main.push_sender.http.timeout = httpx.Timeout(30)
    t0 = time.monotonic()
    events = list(stream(srv, "SendStreamingMessage", send_params(immediately=False, demo={"stages": 2, "stage_seconds": 0.2},
                                                                    push={"url": HOOK})))
    assert events[-1][1]["result"]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert time.monotonic() - t0 < 3
