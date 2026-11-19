"""ドメイン Agent (A2A サーバー) のローカルテスト。署名検証は本物 (テスト用の RSA 鍵)、MCP と LLM を呼ぶ処理 (domain.handle) だけをスタブにする。
Agent は、自分宛の T1 (Authorization) を検証し、Kong が OBO で交換した T2 (X-Exchanged-Token) は、検証せず、そのまま MCP を呼ぶ処理に渡す。
実行: cd services && python -m pytest tests -q"""
import json
import sys
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from tests.helpers import forget

TENANT = "11111111-1111-1111-1111-111111111111"
ADAPTER = "22222222-2222-2222-2222-222222222222"
IPO_GROUP = "44444444-4444-4444-4444-444444444444"

ENV = {
    "DEMO_DOMAIN": "ipo", "PUBLIC_BASE_URL": "http://kong.example", "ENTRA_TENANT_ID": TENANT,
    "ENTRA_ADAPTER_CLIENT_ID": ADAPTER, "ENTRA_IPO_GROUP_ID": IPO_GROUP,
}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
FRESH = ("domain_agent.main", "domain_agent.config", "domain_agent.domain", "domain_agent.executor", "domain_agent.handler",
         "domain_agent.push", "domain_agent.report")


class FakeJwks:
    def get_signing_key_from_jwt(self, _):
        class K:
            key = KEY.public_key()
        return K()


def load_main(monkeypatch, **env):
    """環境変数を設定して、domain_agent.main を読み込み直す (設定は、読み込み時に決まる)。署名の鍵は、テスト用に差し替える。"""
    for k, v in {**ENV, **env}.items():
        monkeypatch.setenv(k, v)
    forget(*FRESH)
    import domain_agent.main as main  # noqa: PLC0415
    main.validator._jwks = FakeJwks()
    return main


@pytest.fixture()
def env(monkeypatch):
    main = load_main(monkeypatch)
    import domain_agent.domain as domain  # noqa: PLC0415
    calls = {}

    async def fake_handle(question, t2, correlation_id):
        calls.update(question=question, t2=t2, correlation_id=correlation_id)
        return {"status": "ok", "answer": "IPOの回答です"}

    monkeypatch.setattr(domain, "handle", fake_handle)
    return main, calls


def token(**over):
    now = int(time.time())
    claims = {"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "aud": ADAPTER, "tid": TENANT, "oid": "user-oid",
              "scp": "ipo.read", "groups": [IPO_GROUP], "iat": now, "exp": now + 600}
    claims.update(over)
    return jwt.encode(claims, KEY, algorithm="RS256")


def rpc(text="直近のIPOは？"):
    return {"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {
        "message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": text}]}, "configuration": {}}}


def post(client, tok, body=None):
    h = {"A2A-Version": "1.0", "Content-Type": "application/json", "X-Exchanged-Token": "T2-opaque"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return client.post("/", json=body or rpc(), headers=h)


def test_success_and_headers(env):
    main, calls = env
    r = post(TestClient(main.app), token())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["result"]["message"]["parts"][0]["text"] == "IPOの回答です"
    assert calls["t2"] == "T2-opaque" and calls["correlation_id"]   # Kong が交換した T2 を、検証せず、そのまま MCP を呼ぶ処理に渡す


def test_card_v10_uses_own_url(env):
    """v1.0 のカードも、Agent 自身の URL (Host) を載せる (Kong が書き換える対象)。PUBLIC_BASE_URL は使わない。"""
    main, _ = env
    r = TestClient(main.app).get("/.well-known/agent-card.json",
                                 headers={"Authorization": f"Bearer {token()}", "Host": "adapter.internal", "X-Exchanged-Token": "T2-opaque"})
    assert r.status_code == 200
    card = r.json()
    assert card["supportedInterfaces"] == [{"url": "http://adapter.internal", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]


@pytest.mark.parametrize("tok,status", [
    (None, 401),
    ("garbage", 401),
    (lambda: token(aud="other"), 401),
    (lambda: token(iss="https://evil/v2.0"), 401),
    (lambda: token(exp=int(time.time()) - 3600), 401),
    (lambda: token(tid="x"), 401),
    (lambda: token(scp="weather.read"), 403),
    (lambda: token(groups=[]), 403),
    (lambda: token(groups=None), 403),
])
def test_rejections_do_not_reach_upstream(env, tok, status):
    main, calls = env
    t = tok() if callable(tok) else tok
    r = post(TestClient(main.app), t)
    assert r.status_code == status, r.text
    assert "t2" not in calls  # MCP を呼ぶ処理は呼ばれない


def test_missing_exchanged_token_401(env):
    main, calls = env
    r = TestClient(main.app).post("/", json=rpc(), headers={"A2A-Version": "1.0", "Authorization": f"Bearer {token()}"})
    assert r.status_code == 401 and r.json()["error"] == "no_exchanged_token" and "t2" not in calls


def test_ipo_denied_has_code(env):
    main, _ = env
    r = post(TestClient(main.app), token(groups=["other-group"]))
    assert r.status_code == 403 and r.json()["error"] == "IPO_ACCESS_DENIED"


def test_upstream_error_becomes_a2a_error(env, monkeypatch):
    main, _ = env

    async def agent_err(*a, **k):
        return {"status": "error", "error_type": "mcp_forbidden", "message": "MCP が拒否"}

    monkeypatch.setattr(sys.modules["domain_agent.domain"], "handle", agent_err)
    j = post(TestClient(main.app), token()).json()
    assert "error" in j and "mcp_forbidden" in json.dumps(j["error"])


def test_empty_question(env):
    main, _ = env
    j = post(TestClient(main.app), token(), rpc("   ")).json()
    assert "error" in j


def test_card_v03_uses_own_url(env):
    """A2A-Version: 0.3 のカードは、v0.3 形式で、Agent 自身の URL (Host) を載せる (Kong が書き換える対象)。"""
    main, _ = env
    r = TestClient(main.app).get("/.well-known/agent-card.json",
                                 headers={"Authorization": f"Bearer {token()}", "A2A-Version": "0.3", "Host": "adapter.internal", "X-Exchanged-Token": "T2-opaque"})
    assert r.status_code == 200
    card = r.json()
    assert "supportedInterfaces" not in card
    assert card["protocolVersion"].startswith("0.3") and card["preferredTransport"] == "JSONRPC"
    assert card["url"] == "http://adapter.internal"
    assert card["additionalInterfaces"] == [{"url": "http://adapter.internal", "transport": "JSONRPC"}]


def test_message_send_v03(env):
    main, calls = env
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send", "params": {
        "message": {"messageId": str(uuid.uuid4()), "role": "user", "kind": "message",
                    "parts": [{"kind": "text", "text": "直近のIPOは？"}]}}}
    r = TestClient(main.app).post("/", json=body, headers={"Authorization": f"Bearer {token()}", "A2A-Version": "0.3", "X-Exchanged-Token": "T2-opaque"})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert res["kind"] == "message" and res["parts"][0]["text"] == "IPOの回答です"
    assert calls["t2"] == "T2-opaque" and calls["question"] == "直近のIPOは？"
