"""Agent X の応答を、画面向けの形に整える。"""
import re


def plain(v):
    """A2A の metadata (protobuf の Struct) を経由すると、整数が 4.0 のような小数になるため、整数に戻す。"""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [plain(x) for x in v]
    return v


def map_agent(a: dict) -> dict:
    """各 Agent の結果 (ok / denied / unauthorized / timeout / working / error) を、画面向けの ok / denied / working / error に揃える。"""
    status, reason_text = a.get("status", "error"), a.get("reason", "")
    out = {"id": a.get("agent"), "name": a.get("name") or a.get("agent"), "elapsed_ms": a.get("elapsed_ms"),
           "a2a_version": a.get("a2a_version"), "card_url": a.get("card_url"),
           "url_source": a.get("url_source")}  # 接続先の出どころ: catalog (supported_interfaces) か convention (規約)
    if a.get("response_body"):  # Agent の応答が 200 以外のときの本文 (Kong の request-termination の 503 などを画面で確かめるため)
        out["response_body"] = str(a["response_body"])[:500]
    if a.get("task"):           # 未完了の Task (長時間タスク)。画面が、Kong の /agents/<ドメイン> で照会・購読・取消をする
        out["task"] = a["task"]
    if status == "ok":
        return {**out, "status": "ok", "http_status": 200, "detail": a.get("text", ""), "token_trace": plain(a.get("token_trace")),
                "adapter_timing": plain(a.get("adapter_timing"))}
    if status == "working":
        return {**out, "status": "working", "http_status": 200, "detail": a.get("text", "")}
    if status == "denied":
        m = re.search(r"\(([A-Z_]+)\)", reason_text)
        return {**out, "status": "denied", "http_status": 403, "reason": m.group(1) if m else "ACCESS_DENIED", "detail": reason_text}
    if status == "unauthorized":
        return {**out, "status": "error", "http_status": 401, "reason": "UNAUTHORIZED", "detail": reason_text}
    return {**out, "status": "error", "http_status": a.get("http_status"), "reason": status.upper() if status != "error" else "ERROR", "detail": reason_text}
