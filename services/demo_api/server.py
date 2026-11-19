"""A2A Catalog デモ用のダミーAPI。天気・IPO・決算予定をメモリ上のデータで返す。
標準ライブラリのみ。MCPはKongのai-mcp-proxy（conversion-listener）がこのREST APIをtoolに変換する。
"""
import json
import os
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

WEATHER = {
    "東京": ("晴れ", 24, 10), "大阪": ("曇り", 22, 30), "名古屋": ("雨", 20, 80),
    "札幌": ("晴れ", 15, 0), "福岡": ("曇り時々晴れ", 23, 20),
}
IPOS = [
    {"company": "サンプルテクノロジー株式会社", "code": "9901", "market": "グロース", "listing_date": "+7", "offer_price": 1500},
    {"company": "デモバイオ株式会社", "code": "9902", "market": "グロース", "listing_date": "+14", "offer_price": 2300},
    {"company": "ダミーロジスティクス株式会社", "code": "9903", "market": "スタンダード", "listing_date": "+21", "offer_price": 980},
    {"company": "テストエナジー株式会社", "code": "9904", "market": "プライム", "listing_date": "+35", "offer_price": 3100},
]
EARNINGS = [
    {"company": "デモ自動車株式会社", "code": "7203", "event": "第2四半期決算発表", "date": "+3"},
    {"company": "サンプル銀行株式会社", "code": "8306", "event": "第2四半期決算発表", "date": "+5"},
    {"company": "ダミー商事株式会社", "code": "8058", "event": "第2四半期決算発表", "date": "+8"},
    {"company": "テスト電機株式会社", "code": "6758", "event": "決算説明会（IR）", "date": "+10"},
    {"company": "デモ自動車株式会社", "code": "7203", "event": "株主総会（IR）", "date": "+40"},
]


def day(offset):
    return (date.today() + timedelta(days=int(offset))).isoformat()


def weather(q):
    loc = q.get("location", ["東京"])[0]
    when = q.get("date", [day(0)])[0]
    cond, temp, pop = WEATHER.get(loc, ("晴れ", 21, 10))
    return 200, {"location": loc, "date": when, "condition": cond, "temperature_c": temp, "precipitation_probability": pop}


def ipo(q):
    limit = int(q.get("limit", ["10"])[0])
    items = [{**i, "listing_date": day(i["listing_date"][1:])} for i in IPOS]
    return 200, {"count": len(items[:limit]), "ipos": items[:limit]}


def earnings(q):
    company = q.get("company", [""])[0]
    start = q.get("from", [day(0)])[0]
    end = q.get("to", [day(90)])[0]
    items = [{**e, "date": day(e["date"][1:])} for e in EARNINGS]
    items = [e for e in items if start <= e["date"] <= end and (not company or company in (e["company"], e["code"]) or company in e["company"])]
    return 200, {"count": len(items), "events": items}


ESTIMATES = {
    "7203": {"company": "デモ自動車株式会社", "fiscal_year": "2027年3月期", "revenue_billion_yen": 4520, "operating_income_billion_yen": 380, "eps_yen": 215.4},
    "8306": {"company": "サンプル銀行株式会社", "fiscal_year": "2027年3月期", "revenue_billion_yen": 1890, "operating_income_billion_yen": 520, "eps_yen": 98.7},
    "8058": {"company": "ダミー商事株式会社", "fiscal_year": "2027年3月期", "revenue_billion_yen": 3110, "operating_income_billion_yen": 240, "eps_yen": 176.2},
    "6758": {"company": "テスト電機株式会社", "fiscal_year": "2027年3月期", "revenue_billion_yen": 2760, "operating_income_billion_yen": 310, "eps_yen": 132.9},
}


def earnings_estimates(q):
    company = q.get("company", [""])[0]
    items = [{"code": c, **e} for c, e in ESTIMATES.items() if not company or company == c or company in e["company"]]
    return 200, {"count": len(items), "estimates": items}


ROUTES = {"/weather/forecast": weather, "/ipo/upcoming": ipo, "/earnings/schedule": earnings, "/earnings/estimates": earnings_estimates,
          "/healthz": lambda q: (200, {"status": "ok"})}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        fn = ROUTES.get(url.path)
        try:
            status, body = fn(parse_qs(url.query)) if fn else (404, {"error": "not found"})
        except (ValueError, KeyError) as e:
            status, body = 400, {"error": str(e)}
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        print(f"{datetime.now().isoformat()} {self.client_address[0]} {fmt % args}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
