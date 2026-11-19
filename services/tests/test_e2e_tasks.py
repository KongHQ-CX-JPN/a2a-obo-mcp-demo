"""長時間タスクの通し (ローカル)。画面の代わりの httpx → [Kong の代わりに URL を書き換える transport] → ドメイン Agent (report。uvicorn)。
Push は、Agent → notify-relay の /hooks/a2a (uvicorn) → 画面へ SSE。すべて、実際の HTTP (ループバック) で、SSE の到着時刻も測れる。
Kong は、ここに含まれない (Kong のバッファリング・タイムアウト・プラグインの効果は、実環境の検証が必要)。
画面 (SPA) は、Kong の /agents/report へ A2A を直接送り、通知は notify-relay の SSE で受ける。"""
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
from tests.test_notify_relay import NOTIFY_AUD, USER_AUD, FakeJwks as RelayJwks, svc_token, user_token   # relay の token は、relay のテストの鍵で署名する

ENV = {
    "DEMO_DOMAIN": "report", "PUBLIC_BASE_URL": "http://kong.example", "ENTRA_TENANT_ID": TENANT, "ENTRA_ADAPTER_CLIENT_ID": ADAPTER,
    "NOTIFY_ALLOWED_HOSTS": "notify-relay", "ALLOW_INSECURE_HTTP": "true",
    "ENTRA_AGENT_X_CLIENT_ID": USER_AUD, "ENTRA_NOTIFY_API_CLIENT_ID": NOTIFY_AUD, "NOTIFY_INTERNAL_URL": "http://notify-relay:8080",
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return server, th


class StripPrefix:
    """Kong の strip_path を模す (/agents/report を取り除く)。"""
    def __init__(self, app, prefix):
        self.app, self.prefix = app, prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(self.prefix):
            scope = {**scope, "path": scope["path"][len(self.prefix):] or "/"}
        await self.app(scope, receive, send)


class FakeNet(httpx.AsyncHTTPTransport):
    """http://notify-relay:8080/... を、ローカルの notify-relay に向ける (Agent の Push 通知。実際のソケットで通信する)。"""
    def __init__(self, relay_port):
        super().__init__()
        self.relay_port = relay_port

    async def handle_async_request(self, request):
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=self.relay_port)
        return await super().handle_async_request(request)


@pytest.fixture()
def chain(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    forget(*FRESH, "notify_relay.main", "notify_relay.config", "notify_relay.store")
    import domain_agent.main as agent
    import notify_relay.main as relay
    agent.validator._jwks = FakeJwks()
    relay.user_validator._jwks = RelayJwks()
    relay.service_validator._jwks = RelayJwks()
    a_port, r_port = free_port(), free_port()

    async def service_token():
        return svc_token(**TENANT_CLAIMS)        # Agent が、通知専用 API 宛に取る token の代わり

    agent.push_sender.http = httpx.AsyncClient(transport=FakeNet(r_port), follow_redirects=False, timeout=10)
    agent.push_sender.token_provider = service_token
    servers = [serve(StripPrefix(agent.app, "/agents/report"), a_port), serve(relay.app, r_port)]
    yield type("Chain", (), {"agent_url": f"http://127.0.0.1:{a_port}", "relay": f"http://127.0.0.1:{r_port}", "agent": agent})
    for server, th in servers:
        server.should_exit = True
        th.join(5)


TENANT_CLAIMS = {"tid": TENANT, "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0"}   # relay のテストの既定とは、テナントが違う


def a2a_headers(who="alice"):
    return {"A2A-Version": "1.0", "Authorization": f"Bearer {make_token(scp='report.read', oid=who, groups=[])}", "Content-Type": "application/json"}


def relay_headers(who="alice"):
    return {"Authorization": f"Bearer {user_token(who, **TENANT_CLAIMS)}", "Accept": "text/event-stream"}


def register(chain, who="alice"):
    r = httpx.post(chain.relay + "/notify/registrations", headers=relay_headers(who), timeout=10)
    assert r.status_code == 201, r.text
    return r.json()


def rpc(method, params):
    return {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params}


def send_params(demo, hook_url=None, immediately=True):
    cfg = {"returnImmediately": immediately}
    if hook_url:
        cfg["taskPushNotificationConfig"] = {"url": hook_url}
    return {"message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": "サンプル企業の決算"}], "metadata": {"demo": demo}},
            "configuration": cfg}


def start(chain, who="alice", **kw):
    r = httpx.post(chain.agent_url + "/", json=rpc("SendMessage", send_params(**kw)), headers=a2a_headers(who), timeout=10).json()
    assert "result" in r, r
    return r["result"]["task"]


def relay_events(chain, rid, who="alice"):
    """notify-relay の SSE を、(受信時刻、event 名、data) で返す。"""
    with httpx.Client(timeout=20) as c, c.stream("GET", f"{chain.relay}/notify/registrations/{rid}/events", headers=relay_headers(who)) as r:
        if not r.headers.get("content-type", "").startswith("text/event-stream"):
            yield time.monotonic(), "http", {"status": r.status_code}
            return
        ev = "message"
        for line in r.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                yield time.monotonic(), ev, json.loads(line[5:])
                ev = "message"


def test_push_notifications_reach_the_screen_through_the_relay_while_running(chain):
    reg = register(chain)
    t0 = time.monotonic()
    task = start(chain, demo={"stages": 4, "stage_seconds": 0.4}, hook_url=reg["hookUrl"])
    assert time.monotonic() - t0 < 1.0 and task["status"]["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING")   # 受付は、完了を待たない
    events = list(relay_events(chain, reg["registrationId"]))
    data = [(t - t0, d) for t, e, d in events if e == "notification"]
    assert events[-1][1] == "end" and data[-1][1]["state"] == "completed"
    assert [d["seq"] for _, d in data] == sorted(d["seq"] for _, d in data) and len(data) >= 4        # 作業開始・各段階・成果物・完了
    assert data[-1][0] - data[0][0] > 1.0 and data[len(data) // 2][0] < data[-1][0] - 0.3            # 完了前に、少しずつ、画面へ流れる
    assert all(d["task_id"] == task["id"] for _, d in data)
    assert chain.agent.push_sender.stats[task["id"]]["failed"] == 0


def test_other_user_cannot_read_the_registration(chain):
    reg = register(chain, "alice")
    start(chain, demo={"stages": 2, "stage_seconds": 0.5}, hook_url=reg["hookUrl"])
    ev = list(relay_events(chain, reg["registrationId"], who="bob"))
    assert ev[0][1] == "http" and ev[0][2]["status"] == 404
    r = httpx.get(f"{chain.relay}/notify/registrations/{reg['registrationId']}", headers=relay_headers("bob"), timeout=10)
    assert r.status_code == 404


def test_hook_url_must_be_the_internal_relay_url(chain):
    """画面が、任意の URL を通知先に指定しても、ドメイン Agent は、受け付けない (許可したホストとパスだけ)。"""
    r = httpx.post(chain.agent_url + "/", json=rpc("SendMessage", send_params({"stages": 1, "stage_seconds": 0}, "http://evil.example/hooks/a2a/x")),
                   headers=a2a_headers(), timeout=10).json()
    assert "error" in r


def test_a2a_stream_from_the_agent_arrives_while_running(chain):
    t0 = time.monotonic()
    body = rpc("SendStreamingMessage", send_params({"stages": 4, "stage_seconds": 0.4}, immediately=False))
    arrivals = []
    with httpx.Client(timeout=20) as c, c.stream("POST", chain.agent_url + "/", json=body, headers=a2a_headers()) as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                arrivals.append((time.monotonic() - t0, json.loads(line[5:])))
    kinds = [next(iter(d.get("result", {}))) for _, d in arrivals]
    assert kinds[0] == "task" and "statusUpdate" in kinds and "artifactUpdate" in kinds
    assert arrivals[-1][0] - arrivals[0][0] > 1.0 and arrivals[len(arrivals) // 2][0] < arrivals[-1][0] - 0.3


def test_cancel_through_a2a(chain):
    task = start(chain, demo={"stages": 5, "stage_seconds": 1})
    r = httpx.post(chain.agent_url + "/", json=rpc("CancelTask", {"id": task["id"]}), headers=a2a_headers(), timeout=10).json()
    assert r["result"]["status"]["state"] == "TASK_STATE_CANCELED"
    time.sleep(0.3)
    g = httpx.post(chain.agent_url + "/", json=rpc("GetTask", {"id": task["id"]}), headers=a2a_headers(), timeout=10).json()
    assert g["result"]["status"]["state"] == "TASK_STATE_CANCELED"
