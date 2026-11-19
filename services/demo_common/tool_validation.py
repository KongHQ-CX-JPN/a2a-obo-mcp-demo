"""MCP の tool を呼ぶ前の入力検証 (LLM が提案した引数を、コードで検証する)。

LLM が作った引数は、そのまま MCP に送らない。次の順に確認し、1つでも外れたら、tool は実行しない。
  1. JSON として読める (オブジェクトであること)
  2. tools/list の inputSchema (JSON Schema) に合う。schema にない引数は、受け付けない
  3. 業務の条件 (日付の形式と範囲、件数、文字数)

引数名は、Kong の ai-mcp-proxy が tool 化した名前 (query_location など) でも、元の名前 (location) でも読む。
"""
import json
from datetime import date, timedelta

import jsonschema

MAX_TEXT = 40          # 地域名・企業名の最大文字数
MAX_LIMIT = 20         # IPO の最大件数
MAX_DAYS_AHEAD = 30    # 天気: 今日から前後に、この日数まで
MAX_SPAN_DAYS = 366    # 決算予定: 期間の最大日数


class InvalidToolInput(Exception):
    """tool の引数が、検証に通らなかった (メッセージは、LLM にそのまま返してよい短い理由)。"""


def _arg(args: dict, name: str):
    return args.get(f"query_{name}", args.get(name))


def _text(v, label: str, required: bool = False):
    if v is None:
        if required:
            raise InvalidToolInput(f"{label} は必須")
        return None
    if not isinstance(v, str) or not v.strip():
        raise InvalidToolInput(f"{label} は空でない文字列")
    if len(v.strip()) > MAX_TEXT:
        raise InvalidToolInput(f"{label} は {MAX_TEXT} 文字まで")
    return v.strip()


def _date(v, label: str):
    if v is None:
        return None
    try:
        if not isinstance(v, str) or len(v) != 10:
            raise ValueError
        return date.fromisoformat(v)
    except ValueError:
        raise InvalidToolInput(f"{label} は YYYY-MM-DD の日付") from None


def _weather(args: dict, today: date) -> None:
    _text(_arg(args, "location"), "location", required=True)
    d = _date(_arg(args, "date"), "date")
    if d and abs((d - today).days) > MAX_DAYS_AHEAD:
        raise InvalidToolInput(f"date は今日から前後 {MAX_DAYS_AHEAD} 日以内")


def _ipo(args: dict, today: date) -> None:
    n = _arg(args, "limit")
    if n is not None and (isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_LIMIT):
        raise InvalidToolInput(f"limit は 1〜{MAX_LIMIT} の整数")


def _earnings(args: dict, today: date) -> None:
    _text(_arg(args, "company"), "company")
    start, end = _date(_arg(args, "from"), "from"), _date(_arg(args, "to"), "to")
    if start and end:
        if end < start:
            raise InvalidToolInput("to は from 以降の日付")
        if (end - start).days > MAX_SPAN_DAYS:
            raise InvalidToolInput(f"期間は {MAX_SPAN_DAYS} 日まで")


def _estimates(args: dict, today: date) -> None:
    _text(_arg(args, "company"), "company")


RULES = {"get_weather_forecast": _weather, "get_upcoming_ipos": _ipo, "get_earnings_schedule": _earnings,
         "get_earnings_estimates": _estimates}


def validate_tool_args(tool: str, raw_arguments: str | None, input_schema: dict | None, today: date | None = None) -> dict:
    """検証に通った引数 (dict) を返す。通らなければ InvalidToolInput。"""
    try:
        args = json.loads(raw_arguments or "{}")
    except ValueError:
        raise InvalidToolInput("引数が JSON ではない") from None
    if not isinstance(args, dict):
        raise InvalidToolInput("引数は JSON のオブジェクト")
    schema = input_schema or {"type": "object"}
    err = next(iter(jsonschema.Draft202012Validator(schema).iter_errors(args)), None)
    if err is not None:
        where = ".".join(str(p) for p in err.path)
        raise InvalidToolInput(f"schema に合わない{f' ({where})' if where else ''}: {err.message[:100]}")
    props = schema.get("properties")
    if props is not None:
        extra = sorted(set(args) - set(props))
        if extra:
            raise InvalidToolInput(f"schema にない引数: {', '.join(extra)}")
    rule = RULES.get(tool)
    if rule is None:
        raise InvalidToolInput(f"検証ルールのない tool: {tool}")
    rule(args, today or date.today())
    return args
