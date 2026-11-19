"""notify-relay のテスト。Webhook の受信 (送信元の認証、想定した Task か、重複、順序の逆転、終端状態の保護) と、画面向けの登録・SSE・照会。"""
import asyncio
import json
import socket
import threading
import time

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from tests.helpers import forget

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TENANT, USER_AUD, NOTIFY_AUD = "t", "agent-x-aud", "notify-aud"


def status(task, state, ts="2026-10-28T00:00:00Z", text=None):
    st = {"state": f"TASK_STATE_{state}", "timestamp": ts}
    if text:
        st["message"] = {"parts": [{"text": text}]}
    return {"statusUpdate": {"taskId": task, "contextId": "c", "status": st}}


def run(coro):
    return asyncio.run(coro)


def fresh_store(**kw):
    from notify_relay.store import NotificationStore
    return NotificationStore(**kw)


async def setup(store=None):
    store = store or fresh_store()
    rid = await store.register("alice")
    return store, rid


# ---- 保存と判定 (store) ----

def test_accepts_binds_and_shows_only_to_owner():
    async def go():
        store, rid = await setup()
        assert await store.accept(rid, "T1", "n1", 1, status("T1", "WORKING")) == "stored"
        v = await store.view(rid, "alice")
        assert v["state"] == "working" and v["count"] == 1 and v["task_id"] == "T1"
        assert await store.view(rid, "bob") is None          # 登録を作った利用者だけ (他人の登録は、存在を区別しない)
        assert await store.view("no-such", "alice") is None
    run(go())


def test_unknown_or_expired_registration_rejected():
    from notify_relay.store import HookReject

    async def go():
        store, rid = await setup(fresh_store(ttl_seconds=0.05))
        with pytest.raises(HookReject) as e:
            await store.accept("no-such-registration", "T1", "n1", 1, status("T1", "WORKING"))
        assert e.value.status == 404
        await asyncio.sleep(0.1)
        with pytest.raises(HookReject) as e:
            await store.accept(rid, "T1", "n1", 1, status("T1", "WORKING"))
        assert e.value.status == 404
    run(go())


def test_notification_for_a_different_task_is_rejected():
    from notify_relay.store import HookReject

    async def go():
        store, rid = await setup()
        await store.bind(rid, "alice", "T1")
        with pytest.raises(HookReject) as e:
            await store.accept(rid, "T2", "n1", 1, status("T2", "COMPLETED"))
        assert e.value.status == 409
        with pytest.raises(HookReject) as e:     # ヘッダーと本文の Task ID の食い違い
            await store.accept(rid, "T9", "n2", 2, status("T1", "COMPLETED"))
        assert e.value.status == 400
        with pytest.raises(HookReject):          # 他人の登録に、Task を結び付けられない
            await store.bind(rid, "mallory", "T1")
    run(go())


def test_duplicate_is_stored_once_and_acknowledged():
    async def go():
        store, rid = await setup()
        assert await store.accept(rid, "T1", "n1", 1, status("T1", "WORKING")) == "stored"
        assert await store.accept(rid, "T1", "n1", 1, status("T1", "WORKING")) == "duplicate"      # 再送。2xx にして、送信側の再送を止める
        assert (await store.view(rid, "alice"))["count"] == 1
    run(go())


def test_out_of_order_and_terminal_never_roll_back():
    async def go():
        store, rid = await setup()
        await store.accept(rid, "T1", "n3", 3, status("T1", "COMPLETED"))        # 完了が、先に届く
        await store.accept(rid, "T1", "n2", 2, status("T1", "WORKING"))          # 古い通知が、後から届く
        await store.accept(rid, "T1", "n4", 4, status("T1", "WORKING"))          # 終端の後の通知
        v = await store.view(rid, "alice")
        assert v["state"] == "completed" and v["count"] == 3
        assert [i["late"] for i in v["items"]] == [True, False, False] and not v["items"][0]["state_applied"]
        await store.accept(rid, "T1", "n5", 5, status("T1", "CANCELED"))         # 終端状態を、別の終端状態で、上書きしない
        assert (await store.view(rid, "alice"))["state"] == "completed"
    run(go())


def test_malformed_and_limits():
    from notify_relay.store import HookReject

    async def go():
        store, rid = await setup()
        for body, nid, seq in [({}, "n", 1), (status("T1", "WORKING"), "", 1), (status("T1", "WORKING"), "n", 0)]:
            with pytest.raises(HookReject) as e:
                await store.accept(rid, "T1", nid, seq, body)
            assert e.value.status == 400
        small = fresh_store(max_registrations=1)
        await small.register("a")
        with pytest.raises(HookReject) as e:
            await small.register("b")
        assert e.value.status == 429
    run(go())


def test_status_message_text_is_kept_for_the_popup():
    async def go():
        store, rid = await setup()
        await store.accept(rid, "T1", "n1", 1, status("T1", "COMPLETED", text="レポートを作成した"))
        assert (await store.view(rid, "alice"))["items"][0]["text"] == "レポートを作成した"
    run(go())


def test_stream_replays_saved_then_follows_new_and_ends_at_terminal():
    async def go():
        store, rid = await setup()
        await store.accept(rid, "T1", "n1", 1, status("T1", "WORKING"))
        got = []

        async def reader():
            async for it in store.stream(rid, "alice", keepalive=0.05):
                if it is not None:
                    got.append(it["seq"])

        t = asyncio.create_task(reader())
        await asyncio.sleep(0.15)
        assert got == [1]                                         # 保存済みの通知を、先に流す
        await store.accept(rid, "T1", "n2", 2, status("T1", "WORKING"))
        await store.accept(rid, "T1", "n3", 3, status("T1", "COMPLETED"))
        await asyncio.wait_for(t, 2)                              # 終端状態になると、流し終えて終了する
        assert got == [1, 2, 3]
    run(go())


def test_stream_is_owner_only():
    from notify_relay.store import HookReject

    async def go():
        store, rid = await setup()
        with pytest.raises(HookReject) as e:
            async for _ in store.stream(rid, "bob"):
                pass
        assert e.value.status == 404
    run(go())


# ---- HTTP (認証、登録、SSE) ----

def token(**over):
    now = int(time.time())
    c = {"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "tid": TENANT, "iat": now, "exp": now + 600}
    c.update(over)
    return jwt.encode({k: v for k, v in c.items() if v is not None}, KEY, algorithm="RS256")


def user_token(oid="alice", **over):
    return token(**{"aud": USER_AUD, "oid": oid, "scp": "agent-x.invoke", **over})


def svc_token(**over):
    return token(**{"aud": NOTIFY_AUD, "roles": ["notify.send"], **over})


class FakeJwks:
    def get_signing_key_from_jwt(self, _):
        class K:
            key = KEY.public_key()
        return K()


@pytest.fixture()
def main(monkeypatch):
    monkeypatch.setenv("ENTRA_TENANT_ID", TENANT)
    monkeypatch.setenv("ENTRA_AGENT_X_CLIENT_ID", USER_AUD)
    monkeypatch.setenv("ENTRA_NOTIFY_API_CLIENT_ID", NOTIFY_AUD)
    monkeypatch.setenv("NOTIFY_INTERNAL_URL", "http://notify-relay:8080")
    forget("notify_relay.main", "notify_relay.config", "notify_relay.store")
    import notify_relay.main as m
    m.user_validator._jwks = FakeJwks()
    m.service_validator._jwks = FakeJwks()
    return m


@pytest.fixture()
def client(main):
    return TestClient(main.app)


def hook(client, rid, tok, task="T1", nid="n1", seq=1, body=None):
    h = {"X-A2A-Task-Id": task, "X-A2A-Notification-Id": nid, "X-A2A-Notification-Seq": str(seq)}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return client.post(f"/hooks/a2a/{rid}", json=body or status(task, "WORKING"), headers=h)


def register(client, who="alice"):
    r = client.post("/notify/registrations", headers={"Authorization": f"Bearer {user_token(who)}"})
    assert r.status_code == 201, r.text
    return r.json()


def test_registration_returns_internal_hook_url_and_needs_a_user_token(client):
    assert client.post("/notify/registrations").status_code == 401
    assert client.post("/notify/registrations", headers={"Authorization": f"Bearer {token(aud='other', oid='a', scp='agent-x.invoke')}"}).status_code == 401
    assert client.post("/notify/registrations", headers={"Authorization": f"Bearer {user_token(scp='other.read')}"}).status_code == 403
    reg = register(client)
    assert reg["hookUrl"] == f"http://notify-relay:8080/hooks/a2a/{reg['registrationId']}"      # ドメイン Agent が呼ぶ内部の URL


def test_hook_requires_service_token_with_role(client):
    rid = register(client)["registrationId"]
    assert hook(client, rid, None).status_code == 401
    assert hook(client, rid, "garbage").status_code == 401
    assert hook(client, rid, svc_token(aud="other")).status_code == 401
    assert hook(client, rid, svc_token(roles=[])).status_code == 403
    assert hook(client, rid, svc_token(roles=None)).status_code == 403
    assert hook(client, rid, svc_token(scp="agent-x.invoke")).status_code == 403   # 利用者の委任 token は不可
    assert hook(client, rid, svc_token(tid="x")).status_code == 401
    assert hook(client, rid, user_token()).status_code in (401, 403)               # 利用者の token では送れない
    auth = {"Authorization": f"Bearer {user_token()}"}
    assert client.get(f"/notify/registrations/{rid}", headers=auth).json()["count"] == 0     # どれも保存されていない
    r = hook(client, rid, svc_token())
    assert r.status_code == 200 and r.json()["result"] == "stored"
    assert hook(client, rid, svc_token()).json()["result"] == "duplicate"


def test_hook_rejects_unexpected_registration_and_oversized(client):
    assert hook(client, "no-such", svc_token()).status_code == 404
    rid = register(client)["registrationId"]
    r = client.post(f"/hooks/a2a/{rid}", content=b"x" * (70 * 1024), headers={"Authorization": f"Bearer {svc_token()}"})
    assert r.status_code == 413
    assert client.post(f"/hooks/a2a/{rid}", content=b"{not json", headers={"Authorization": f"Bearer {svc_token()}"}).status_code == 400


def test_get_and_events_are_owner_only(client):
    rid = register(client, "alice")["registrationId"]
    hook(client, rid, svc_token(), nid="n1", seq=1)
    hook(client, rid, svc_token(), nid="n2", seq=2, body=status("T1", "COMPLETED", text="完了"))
    a, b = {"Authorization": f"Bearer {user_token('alice')}"}, {"Authorization": f"Bearer {user_token('bob')}"}
    assert client.get(f"/notify/registrations/{rid}", headers=a).json()["state"] == "completed"
    assert client.get(f"/notify/registrations/{rid}", headers=b).status_code == 404
    assert client.get(f"/notify/registrations/{rid}/events", headers=b).status_code == 404
    assert client.get(f"/notify/registrations/{rid}/events").status_code == 401
    r = client.get(f"/notify/registrations/{rid}/events", headers=a)          # 終端状態なので、流し終えて終了する
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ") and line != "data: {}"]
    assert [e["seq"] for e in events] == [1, 2] and events[-1]["state"] == "completed" and events[-1]["text"] == "完了"
    assert r.text.rstrip().endswith("event: end\ndata: {}")


def test_bind_task_is_owner_only(client):
    rid = register(client, "alice")["registrationId"]
    bind = lambda who, body: client.post(f"/notify/registrations/{rid}/task", json=body, headers={"Authorization": f"Bearer {user_token(who)}"})
    assert bind("bob", {"taskId": "T1"}).status_code == 404
    assert bind("alice", {}).status_code == 400
    assert bind("alice", {"taskId": "T1"}).status_code == 200
    assert hook(client, rid, svc_token(), task="T2", body=status("T2", "WORKING")).status_code == 409


def test_events_arrive_live_over_real_http(main):
    """実際の HTTP サーバで、通知が届いた時点で、SSE に流れる (TestClient は、応答を溜めてから返すので、ここで確かめる)。"""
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
    base = f"http://127.0.0.1:{port}"
    try:
        rid = httpx.post(base + "/notify/registrations", headers={"Authorization": f"Bearer {user_token()}"}).json()["registrationId"]
        arrivals = []

        def reader():
            with httpx.stream("GET", f"{base}/notify/registrations/{rid}/events", headers={"Authorization": f"Bearer {user_token()}"}, timeout=10) as r:
                for line in r.iter_lines():
                    if line.startswith("data: ") and line != "data: {}":
                        arrivals.append((time.monotonic(), json.loads(line[6:])["state"]))

        t = threading.Thread(target=reader)
        t.start()
        time.sleep(0.3)
        sent = []
        for i, st in enumerate(["WORKING", "WORKING", "COMPLETED"], start=1):
            time.sleep(0.3)
            sent.append(time.monotonic())
            h = {"Authorization": f"Bearer {svc_token()}", "X-A2A-Task-Id": "T1", "X-A2A-Notification-Id": f"n{i}", "X-A2A-Notification-Seq": str(i)}
            assert httpx.post(f"{base}/hooks/a2a/{rid}", json=status("T1", st), headers=h).status_code == 200
        t.join(10)
        assert [s for _, s in arrivals] == ["working", "working", "completed"]
        assert all(a - s < 0.5 for (a, _), s in zip(arrivals, sent))          # 通知は、届いてすぐ流れる (溜め込まない)
    finally:
        server.should_exit = True
        th.join(5)
