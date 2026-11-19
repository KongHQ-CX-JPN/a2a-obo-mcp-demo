"""ドメイン Agent の設定。1つの実装を、環境変数 DEMO_DOMAIN で4つ (weather / ipo / earnings / report) に切り替える。
OBO (T1 → T2) は Kong が行うので、Agent は client secret (OBO 用) を持たない。
検証するのは、自分宛の T1 (Authorization)。Kong が OBO で交換した T2 (X-Exchanged-Token) は、検証せず、MCP の呼び出しに使うだけ。
Agent が持つ資格情報は、Kong の /llm を呼ぶためのもの (Entra のクライアント資格情報。demo_common/service_token.py)。"""
import os
from dataclasses import dataclass

from demo_common.a2a_server import EXCHANGED_HEADER, public_base_url

DOMAINS = {
    "weather": {
        "name": "Weather Agent", "scope": "weather.read",
        "description": "天気予報を提供するAgent。天気予報MCPを利用して回答する。",
        "skill": {"id": "get-weather-forecast", "name": "天気予報の取得", "tags": ["weather"],
                  "description": "指定した地域・日付の天気予報を回答する。", "examples": ["明日の東京の天気を教えて"]},
        "mcp": "a2a-demo-weather-mcp",
        "tools": {"get_weather_forecast"},
        "system": "あなたは天気予報を担当するAgentです。天気予報の質問には、必ず get_weather_forecast ツールで取得した結果だけを根拠に、"
                  "日本語で簡潔に回答してください。地域が不明な場合は、推測せず、地域を尋ねてください。",
    },
    "ipo": {
        "name": "IPO Agent", "scope": "ipo.read",
        "description": "直近のIPO予定の企業を提供するAgent。IPO情報MCPを利用して回答する。IPO閲覧権限を持つ利用者のみ利用できる。",
        "skill": {"id": "get-upcoming-ipos", "name": "直近IPO予定の取得", "tags": ["ipo", "finance", "restricted"],
                  "description": "直近のIPO予定企業の一覧と概要を回答する。IPO業務権限が必要。", "examples": ["直近のIPO予定企業を教えて"]},
        "mcp": "a2a-demo-ipo-mcp",
        "tools": {"get_upcoming_ipos"},
        "system": "あなたは直近のIPO予定企業を担当するAgentです。IPOの質問には、必ず get_upcoming_ipos ツールで取得した結果だけを根拠に、"
                  "日本語で簡潔に回答してください。",
    },
    "earnings": {
        "name": "Earnings Agent", "scope": "earnings.read",
        "description": "企業の決算発表日とIRイベントの予定を提供するAgent。決算MCPを利用して回答する。",
        "skill": {"id": "get-earnings-schedule", "name": "決算予定の取得", "tags": ["earnings", "finance"],
                  "description": "指定した企業・期間の決算発表日とIRイベントの予定を回答する。", "examples": ["サンプル企業の決算発表はいつ？"]},
        "mcp": "a2a-demo-earnings-mcp",
        "tools": {"get_earnings_schedule", "get_earnings_estimates"},
        "system": "あなたは企業の決算発表日とIRイベントの予定、および業績予想を担当するAgentです。決算発表日やIRの質問には get_earnings_schedule、"
                  "業績予想の質問には get_earnings_estimates ツールを使い、取得した結果だけを根拠に、日本語で簡潔に回答してください。"
                  "業績予想の質問で get_earnings_estimates ツールが利用できない、または呼び出しが拒否されたときは、"
                  "権限がないため取得できないと答え、推測で補わないでください。",
    },
    # 長時間タスク・SSE・Push 通知のデモ。LLM も MCP も呼ばず、段階的に進むレポート作成を、このサービス内で模す (時間と進捗を制御できる)。
    # OBO (T1 → T2) は不要 (MCP を呼ばない)。Task / ストリーミング / Push 通知を宣言する (v1.0 のみ)
    "report": {
        "name": "Report Agent", "scope": "report.read", "long_running": True,
        "description": "段階的にレポートを作成する長時間タスクのAgent。進捗をSSEで配信し、完了をPush通知で知らせる。デモ用の模擬処理で、LLMは呼ばない。",
        "skill": {"id": "build-report", "name": "レポートの作成 (長時間タスク)", "tags": ["report", "long-running", "streaming"],
                  "description": "指定したテーマのレポートを、数段階に分けて作成する。Taskとして受け付け、状態の照会・SSEの購読・Push通知・取消ができる。",
                  "examples": ["サンプル企業の決算レポートを作って"]},
    },
}


@dataclass(frozen=True)
class Settings:
    domain: str
    required_scope: str       # T1 の scope (ドメイン Agent の API。例: ipo.read)
    card_name: str
    card_description: str
    skill: dict
    public_url: str           # AgentCard に載せる URL (Host がないときの fallback)
    tenant_id: str
    adapter_client_id: str    # T1 の audience (ドメイン Agent の API)
    ipo_group_id: str
    exchanged_header: str = EXCHANGED_HEADER   # Kong が OBO で交換した T2 を入れるヘッダー (Kong の upstream_access_token_header)
    long_running: bool = False          # Task / SSE / Push 通知を扱うドメイン (report)
    # --- 長時間タスクの制限 (long_running のとき) ---
    task_deadline_seconds: float = 300      # Task 全体の実行期限
    max_stage_seconds: float = 30           # デモ処理の 1 段階の最大秒数 (リクエストの指定を、この値までに制限する)
    max_stages: int = 10
    max_active_per_owner: int = 3           # 実行中 Task の上限 (利用者ごと / 全体)
    max_active_total: int = 20
    max_streams_per_owner: int = 3          # SSE 購読の同時接続の上限 (利用者ごと / 全体)
    max_streams_total: int = 30
    task_retention_seconds: float = 3600    # 終端状態の Task を、保存しておく期間
    # --- Push 通知 (long_running のとき) ---
    notify_allowed_hosts: tuple = ()        # 通知先として許すホスト (notify-relay)
    notify_path_prefix: str = "/hooks/a2a/"


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def load() -> Settings:
    domain = os.environ["DEMO_DOMAIN"]
    d = DOMAINS[domain]
    long_running = bool(d.get("long_running"))
    return Settings(
        domain=domain, required_scope=d["scope"],
        card_name=d["name"], card_description=d["description"], skill=d["skill"],
        public_url=f"{public_base_url()}/agents/{domain}",
        tenant_id=os.environ["ENTRA_TENANT_ID"],
        adapter_client_id=os.environ["ENTRA_ADAPTER_CLIENT_ID"],
        ipo_group_id=os.environ.get("ENTRA_IPO_GROUP_ID", ""),
        long_running=long_running,
        task_deadline_seconds=_f("TASK_DEADLINE_SECONDS", 300), max_stage_seconds=_f("MAX_STAGE_SECONDS", 30),
        max_stages=int(_f("MAX_STAGES", 10)),
        max_active_per_owner=int(_f("MAX_ACTIVE_PER_OWNER", 3)), max_active_total=int(_f("MAX_ACTIVE_TOTAL", 20)),
        max_streams_per_owner=int(_f("MAX_STREAMS_PER_OWNER", 3)), max_streams_total=int(_f("MAX_STREAMS_TOTAL", 30)),
        task_retention_seconds=_f("TASK_RETENTION_SECONDS", 3600),
        notify_allowed_hosts=tuple(h.strip().lower() for h in os.environ.get("NOTIFY_ALLOWED_HOSTS", "notify-relay").split(",") if h.strip()),
        notify_path_prefix=os.environ.get("NOTIFY_PATH_PREFIX", "/hooks/a2a/"),
    )
