"""Agent X (A2A サーバー) のローカルテスト。署名検証は本物 (テスト用の RSA 鍵)、オーケストレーション (orchestrator.orchestrate) だけをスタブにする。
Agent X は、自分宛の T0 (Authorization) を検証し、Kong が OBO で交換した T1 (X-Exchanged-Token) は、検証せず、そのまま委譲先の呼び出しに渡す。
応答は A2A の Message で、text part に JSON を入れる (services/API.md)。"""
import json
import sys
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from demo_common.auth import AuthError  # noqa: F401
from demo_common.trace import token_summary
from tests.helpers import forget

TENANT, AGENT_X = "11111111-1111-1111-1111-111111111111", "33333333-3333-3333-3333-333333333333"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
FRESH = ("agent_x.main", "agent_x.config", "agent_x.executor", "agent_x.orchestrator")


class FakeJwks:
    def get_signing_key_from_jwt(self, _):
        class K:
            key = KEY.public_key()
        return K()


def token(**over):
    now = int(time.time())
    c = {"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "aud": AGENT_X, "tid": TENANT, "oid": "user-oid",
         "scp": "agent-x.invoke", "preferred_username": "user@example.com", "iat": now, "exp": now + 600}
    c.update(over)
    return jwt.encode({k: v for k, v in c.items() if v is not None}, KEY, algorithm="RS256")


@pytest.fixture()
def env(monkeypatch):
    for k, v in {"ENTRA_TENANT_ID": TENANT, "ENTRA_AGENT_X_CLIENT_ID": AGENT_X, "PUBLIC_BASE_URL": "http://kong.example"}.items():
        monkeypatch.setenv(k, v)
    forget(*FRESH)
    import agent_x.main as main
    import agent_x.orchestrator as orch
    main.validator._jwks = FakeJwks()
    calls = {"result": {"answer": "A", "agents": []}}

    async def fake_orchestrate(question, t1, cid, version="1.0"):
        calls.update(question=question, t1=t1, cid=cid, version=version)
        if isinstance(calls["result"], Exception):
            raise calls["result"]
        return calls["result"]

    monkeypatch.setattr(orch, "orchestrate", fake_orchestrate)
    return main, calls


def rpc(text="明日の東京の天気は？", metadata=None):
    msg = {"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": text}]}
    if metadata:
        msg["metadata"] = metadata
    return {"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {"message": msg, "configuration": {}}}


T1 = "SECRET-T1-VALUE"


def post(client, tok="default", body=None, **hdr):
    h = {"A2A-Version": "1.0", "Content-Type": "application/json", "X-Exchanged-Token": T1, **hdr}
    tok = token() if tok == "default" else tok
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return client.post("/", json=body or rpc(), headers=h)


def answer(r) -> dict:
    assert r.status_code == 200, r.text
    return json.loads(r.json()["result"]["message"]["parts"][0]["text"])


def test_no_token_401(env):
    main, calls = env
    assert post(TestClient(main.app), tok=None).status_code == 401 and "t1" not in calls


@pytest.mark.parametrize("tok,status", [
    ("garbage", 401),
    (lambda: token(aud="other"), 401),
    (lambda: token(exp=int(time.time()) - 3600), 401),
    (lambda: token(tid="x"), 401),
    (lambda: token(scp="weather.read"), 403),
    (lambda: token(oid=None), 401),
])
def test_rejections_do_not_reach_orchestration(env, tok, status):
    main, calls = env
    r = post(TestClient(main.app), tok() if callable(tok) else tok)
    assert r.status_code == status, r.text
    assert "t1" not in calls


def test_missing_exchanged_token_401(env):
    main, calls = env
    r = TestClient(main.app).post("/", json=rpc(), headers={"A2A-Version": "1.0", "Authorization": f"Bearer {token()}"})
    assert r.status_code == 401 and r.json()["error"] == "no_exchanged_token" and "t1" not in calls


def test_empty_question_is_an_error(env):
    main, calls = env
    assert "error" in post(TestClient(main.app), body=rpc("   ")).json() and "t1" not in calls


def test_success_maps_agents_and_passes_t1(env):
    main, calls = env
    calls["result"] = {"answer": "A", "agents": [
        {"agent": "weather", "name": "Weather Agent", "status": "ok", "text": "晴れ", "reason": ""},
        {"agent": "ipo", "name": "IPO Agent", "status": "denied", "text": "", "reason": "権限がない (IPO_ACCESS_DENIED)"},
        {"agent": "earnings", "name": "Earnings Agent", "status": "timeout", "text": "", "reason": "時間切れ"}]}
    r = post(TestClient(main.app), **{"X-Correlation-ID": "cid-9"})
    j = answer(r)
    assert calls["t1"] == T1 and calls["cid"] == "cid-9" and calls["question"] == "明日の東京の天気は？"   # Kong が交換した T1 を、検証せず、そのまま渡す
    assert j["correlation_id"] == "cid-9" and j["user"] == "user@example.com" and j["answer"] == "A"
    assert [(a["id"], a["status"]) for a in j["agents"]] == [("weather", "ok"), ("ipo", "denied"), ("earnings", "error")]
    assert j["agents"][1]["reason"] == "IPO_ACCESS_DENIED" and j["agents"][1]["http_status"] == 403
    assert T1 not in r.text and "Bearer" not in r.text          # token を応答に出さない


def test_orchestration_error_becomes_a2a_error(env):
    main, calls = env
    calls["result"] = {"answer": "", "agents": [], "error": "Catalog が空"}
    j = post(TestClient(main.app)).json()
    assert "error" in j and "Catalog が空" in j["error"]["message"] and j["error"]["data"]["error_type"] == "agent_x_error"


def test_unexpected_exception_does_not_leak(env):
    main, calls = env
    calls["result"] = RuntimeError(f"boom {T1}")
    j = post(TestClient(main.app)).json()
    assert "error" in j and T1 not in json.dumps(j)


def _jwt(claims):
    import base64
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


def test_token_summary_has_fingerprint_not_token():
    tok = _jwt({"aud": "A", "azp": "Z", "scp": "s", "oid": "0123456789abcdef", "sub": "subsubsubsub", "groups": ["g1", "g2"], "exp": 1})
    s = token_summary(tok)
    c = s["claims"]
    assert c["aud"] == "A" and c["azp"] == "Z" and c["oid"] == "0123456789abcdef" and c["groups"] == ["g1", "g2"] and len(s["fingerprint"]) == 8
    assert tok not in str(s) and tok.split(".")[2] not in str(s)  # claim は生の値、token 本体と署名は含まない
    assert token_summary("opaque-token") == {"fingerprint": token_summary("opaque-token")["fingerprint"], "opaque": True}


def test_success_includes_token_trace_t0_t1_and_agent_trace(env):
    main, calls = env
    t1 = _jwt({"aud": "adapter", "azp": "agent-x", "scp": "weather.read", "oid": "o"})
    calls["result"] = {"answer": "A", "agents": [{"agent": "weather", "name": "W", "status": "ok", "text": "x", "reason": "",
                                                   "token_trace": {"t2": {"fingerprint": "ffff0000"}},
                                                   "elapsed_ms": 1234, "adapter_timing": {"domain_ms": 1000.0}}],
                       "timings": {"discover_ms": 5, "plan_ms": 900, "agents_ms": 1234, "final_ms": 800, "total_ms": 3000}}
    t0 = token()
    j = answer(post(TestClient(main.app), tok=t0, **{"X-Exchanged-Token": t1}))
    assert j["token_trace"]["t0"]["claims"]["aud"] == AGENT_X and j["token_trace"]["t1"]["claims"]["azp"] == "agent-x"
    assert j["token_trace"]["t0"]["fingerprint"] != j["token_trace"]["t1"]["fingerprint"]
    assert calls["t1"] == t1
    assert j["agents"][0]["token_trace"]["t2"]["fingerprint"] == "ffff0000"
    assert j["agents"][0]["elapsed_ms"] == 1234 and j["agents"][0]["adapter_timing"] == {"domain_ms": 1000}
    assert set(j["timings"]) == {"agent_x", "request"} and j["timings"]["agent_x"]["plan_ms"] == 900 and "total_ms" in j["timings"]["request"]


def test_non_200_response_body_and_http_status_are_passed_to_the_screen(env):
    main, calls = env
    calls["result"] = {"answer": "A", "agents": [
        {"agent": "earnings", "name": "Earnings Agent", "status": "error", "text": "", "reason": "AgentCard の取得に失敗: HTTP 503",
         "http_status": 503, "response_body": '{"message":"This agent is stopped by the administrator."}'}]}
    a = answer(post(TestClient(main.app)))["agents"][0]
    assert a["http_status"] == 503 and a["response_body"] == '{"message":"This agent is stopped by the administrator."}'


def test_working_task_is_passed_to_the_screen(env):
    main, calls = env
    calls["result"] = {"answer": "A", "agents": [
        {"agent": "report", "name": "Report Agent", "status": "working", "text": "Task を受け付けた", "reason": "",
         "task": {"id": "task-1", "state": "working", "domain": "report"}}]}
    a = answer(post(TestClient(main.app)))["agents"][0]
    assert a["status"] == "working" and a["task"]["id"] == "task-1"


def test_a2a_version_comes_from_metadata_then_header(env):
    main, calls = env
    assert post(TestClient(main.app)).status_code == 200 and calls["version"] == "1.0"                      # 既定
    post(TestClient(main.app), body=rpc(metadata={"a2a_version": "0.3"}))
    assert calls["version"] == "0.3"                                                                         # message.metadata
    post(TestClient(main.app), **{"A2A-Version": "0.3"})
    assert calls["version"] == "0.3"                                                                         # ヘッダー
    post(TestClient(main.app), body=rpc(metadata={"a2a_version": "9.9"}))
    assert calls["version"] == "1.0"                                                                         # 未知の値は、既定に戻す


def test_message_send_v03_returns_message(env):
    main, calls = env
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send", "params": {
        "message": {"messageId": str(uuid.uuid4()), "role": "user", "kind": "message", "parts": [{"kind": "text", "text": "質問"}]}}}
    r = TestClient(main.app).post("/", json=body, headers={"Authorization": f"Bearer {token()}", "A2A-Version": "0.3", "X-Exchanged-Token": T1})
    res = r.json()["result"]
    assert res["kind"] == "message" and json.loads(res["parts"][0]["text"])["answer"] == "A" and calls["version"] == "0.3"


def test_card_uses_own_url_and_scheme_from_public_base(env):
    main, _ = env
    r = TestClient(main.app).get("/.well-known/agent-card.json",
                                 headers={"Authorization": f"Bearer {token()}", "Host": "agent-x:8080", "X-Exchanged-Token": T1})
    assert r.status_code == 200
    card = r.json()
    assert card["supportedInterfaces"] == [{"url": "http://agent-x:8080", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]
    assert card["capabilities"].get("streaming") in (None, False)       # Agent X は、同期の Message のみ
