"""Kong の ai-mcp-proxy (REST → MCP の変換) を模した、ローカル用の MCP サーバ (Streamable HTTP)。
Authorization の Bearer が、期待する値でなければ、401 を返す (T2 の検証の代わり)。"""
import json
import sys

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.middleware.base import BaseHTTPMiddleware

EXPECTED = sys.argv[1] if len(sys.argv) > 1 else "T2-token"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 18765

mcp = FastMCP("fake-weather", stateless_http=True, json_response=True)


@mcp.tool()
def get_weather_forecast(query_location: str, query_date: str = "") -> str:
    """指定した地域・日付の天気予報を返す。"""
    return json.dumps({"location": query_location, "date": query_date or "today", "forecast": "晴れ", "max_c": 24, "min_c": 16},
                      ensure_ascii=False)


class Auth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        from starlette.responses import JSONResponse
        if request.headers.get("authorization") != f"Bearer {EXPECTED}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


app = mcp.streamable_http_app()
app.add_middleware(Auth)
if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
