"""tool 引数の検証 (demo_common/tool_validation.py)。MCP や LLM には、接続しない。"""
import os
import sys
from datetime import date

import pytest

from demo_common.tool_validation import InvalidToolInput, validate_tool_args

TODAY = date(2026, 10, 20)
WEATHER = {"type": "object", "properties": {"query_location": {"type": "string"}, "query_date": {"type": "string"}}, "required": ["query_location"]}
IPO = {"type": "object", "properties": {"query_limit": {"type": "integer"}}}
EARN = {"type": "object", "properties": {"query_company": {"type": "string"}, "query_from": {"type": "string"}, "query_to": {"type": "string"}}}


def ok(tool, raw, schema):
    return validate_tool_args(tool, raw, schema, TODAY)


def bad(tool, raw, schema, word=""):
    with pytest.raises(InvalidToolInput) as e:
        validate_tool_args(tool, raw, schema, TODAY)
    assert word in str(e.value)


def test_valid_calls_pass():
    assert ok("get_weather_forecast", '{"query_location":"東京","query_date":"2026-10-21"}', WEATHER)["query_location"] == "東京"
    assert ok("get_upcoming_ipos", '{"query_limit":5}', IPO) == {"query_limit": 5}
    assert ok("get_upcoming_ipos", "", IPO) == {}
    ok("get_earnings_schedule", '{"query_company":"7203","query_from":"2026-10-20","query_to":"2026-12-31"}', EARN)


def test_not_json_or_not_object():
    bad("get_upcoming_ipos", "{broken", IPO, "JSON")
    bad("get_upcoming_ipos", "[1]", IPO, "オブジェクト")


def test_schema_violations():
    bad("get_weather_forecast", "{}", WEATHER, "schema")            # 必須の location がない
    bad("get_upcoming_ipos", '{"query_limit":"5"}', IPO, "schema")   # 型が違う
    bad("get_upcoming_ipos", '{"query_limit":5,"evil":1}', IPO, "schema にない")


def test_business_rules():
    bad("get_upcoming_ipos", '{"query_limit":0}', IPO, "limit")
    bad("get_upcoming_ipos", '{"query_limit":21}', IPO, "limit")
    bad("get_weather_forecast", '{"query_location":"東京","query_date":"2026-13-40"}', WEATHER, "YYYY-MM-DD")
    bad("get_weather_forecast", '{"query_location":"東京","query_date":"2027-10-20"}', WEATHER, "前後")
    bad("get_weather_forecast", '{"query_location":"' + "あ" * 41 + '"}', WEATHER, "文字まで")
    bad("get_earnings_schedule", '{"query_from":"2026-12-31","query_to":"2026-10-20"}', EARN, "to は from 以降")
    bad("get_earnings_schedule", '{"query_from":"2026-01-01","query_to":"2027-12-31"}', EARN, "期間")


def test_unknown_tool_has_no_rule():
    bad("drop_database", "{}", {"type": "object"}, "検証ルールのない")


def test_earnings_estimates_accepts_company_and_rejects_non_string():
    ok("get_earnings_estimates", '{"query_company":"7203"}', EARN)
    ok("get_earnings_estimates", '{}', EARN)
    bad("get_earnings_estimates", '{"query_company":123}', EARN, "company")
