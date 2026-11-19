"""Kong の A2A Route (/agents/*) を模した、ローカル用のサーバ。weather は成功、ipo は 403、earnings は遅延 (タイムアウト)。"""
import asyncio, json
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

BASE = "http://127.0.0.1:18766/agents"

def card_for(name):
    async def card(request):
        if name == "ipo":  # Kong が、カード取得の時点で 403 にする
            return JSONResponse({"error": "IPO_ACCESS_DENIED"}, status_code=403)
        url = f"{BASE}/{name}"
        if request.headers.get("a2a-version") == "0.3":
            return JSONResponse({"protocolVersion": "0.3.0", "url": url, "additionalInterfaces": [{"url": url, "transport": "JSONRPC"}]})
        return JSONResponse({"supportedInterfaces": [{"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]})
    return card

async def weather(request):
    assert request.headers.get("authorization") == "Bearer T1-token"
    body = await request.json()
    q = body["params"]["message"]["parts"][0]["text"]
    text = f"(天気Agent {request.headers.get('a2a-version')}) {q} → 大阪は晴れ、最高24度"
    if body["method"] == "message/send":  # v0.3: result が Message そのもの
        return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": {"kind": "message", "messageId": "m", "role": "agent",
                                                                          "parts": [{"kind": "text", "text": text}]}})
    return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": {"message": {
        "messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": text}]}}})

async def ipo(request):
    return JSONResponse({"error": "IPO_ACCESS_DENIED", "message": "user lacks IPO permission"}, status_code=403)

async def earnings(request):
    await asyncio.sleep(5)
    return JSONResponse({})

app = Starlette(routes=[*[Route(f"/agents/{n}/.well-known/agent-card.json", card_for(n)) for n in ("weather", "ipo", "earnings")],
                        Route("/agents/weather/", weather, methods=["POST"]), Route("/agents/ipo/", ipo, methods=["POST"]),
                        Route("/agents/earnings/", earnings, methods=["POST"])])
if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=18766, log_level="warning")
