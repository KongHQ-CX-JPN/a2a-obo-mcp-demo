# サービス（`services/`）

A2A Catalog デモのローカル版で動く Python のサービスである。docker-compose で動く。全体の設計は `../README.md`、API の形は `API.md` にある。

| ディレクトリ | サービス | 内容 |
|------|------|------|
| `agent_x/` | `agent-x` | Agent X。A2A サーバー。Catalog から専門 Agent を発見し、LLM が必要な Agent だけを選び、A2A で並列に呼び、結果を統合する。1 つが失敗（権限なし、時間切れなど）しても、部分回答にする |
| `domain_agent/` | `agent-weather`、`agent-ipo`、`agent-earnings`、`agent-report` | ドメイン Agent。A2A サーバー。同じイメージを、環境変数 `DEMO_DOMAIN` で切り替える。weather、ipo、earnings は、Catalog から MCP を発見し、LLM が MCP の tool を呼ぶ。report は、LLM も MCP も呼ばず、Task、SSE、Push 通知を扱う長時間タスクのデモ |
| `notify_relay/` | `notify-relay` | A2A の Push 通知（Webhook）の受信と、画面への SSE 配信 |
| `demo_api/` | `demo-api` | デモ用の REST API（標準ライブラリだけ）。Kong が MCP に変換する |
| `demo_common/` | （各イメージに入る） | Catalog（Konnect）、MCP クライアント、LLM（Kong の `/llm`）、tool 引数の検証、URL の検証、Entra の token の検証、サービス token、A2A サーバーの共通部分、Task の保存 |
| `tests/` | | 単体テストと、長時間タスクの通しのテスト（`pytest`） |

認証の流れは次のとおりである。`Authorization` の token（そのサービス宛）を検証し、Kong が OBO で交換した次の宛先の token は `X-Exchanged-Token` で受け取って、検証せずに次へ渡す。Agent が Kong の `/llm` を呼ぶ token は、Entra のクライアント資格情報（`ENTRA_AGENT_CLIENT_ID` と `ENTRA_AGENT_CLIENT_SECRET`）で取る。

## 環境変数

| 変数 | 使うサービス | 内容 |
|------|------|------|
| `ENTRA_TENANT_ID` | すべて | Entra のテナント |
| `ENTRA_AGENT_X_CLIENT_ID` | agent-x、notify-relay | T0 の audience（Agent X の API）。notify-relay は、画面の利用者の token の検証にも使う |
| `AGENT_X_REQUIRED_SCOPE` | agent-x、notify-relay | T0 に必要な scope（既定 `agent-x.invoke`） |
| `ENTRA_ADAPTER_CLIENT_ID` | agent-weather、ipo、earnings、report | T1 の audience（ドメイン Agent の API） |
| `ENTRA_IPO_GROUP_ID` | agent-ipo | IPO の閲覧権限のグループ。未設定なら、全員を拒否する |
| `ENTRA_LLM_API_CLIENT_ID`、`ENTRA_AGENT_CLIENT_ID`、`ENTRA_AGENT_CLIENT_SECRET` | agent-x、agent-weather、ipo、earnings | Kong の `/llm` を呼ぶ token（クライアント資格情報）。`..._SECRET` は秘密 |
| `ENTRA_NOTIFY_API_CLIENT_ID` | agent-report、notify-relay | 通知専用 API の audience。Agent は、この audience の token（クライアント資格情報、同じ `ENTRA_AGENT_CLIENT_ID` と `_SECRET`）で通知を送り、notify-relay が検証する |
| `KONG_INTERNAL_URL` | agent-x、agent-weather、ipo、earnings | コンテナーから届く Kong の URL（例 `http://kong-dp:8000`） |
| `ALLOWED_KONG_HOSTS`、`ALLOW_INSECURE_HTTP` | agent-x、agent-weather、ipo、earnings、agent-report | URL の検証。ホスト名の許可リスト（例 `kong-dp`）と、http と任意のポートを許すか（ローカルは `true`） |
| `KONNECT_SPAT`、`KONNECT_API_URL` | agent-x、agent-weather、ipo、earnings | Konnect の Catalog の読み取り専用トークン（秘密）と、API の URL（既定 `https://us.api.konghq.com`） |
| `LLM_ROUTE_MODEL` | agent-x、agent-weather、ipo、earnings | `/llm` のリクエストの `model` に載せる、Kong のモデル定義の名前（既定 `llm`）。上流の LLM のモデル名（`LLM_MODEL`）ではない |
| `PUBLIC_BASE_URL` | agent-* | AgentCard に載せる URL の元（Host がないときの fallback。既定 `http://localhost:8080`） |
| `DEMO_DOMAIN` | domain_agent | `weather` / `ipo` / `earnings` / `report` |
| `NOTIFY_ALLOWED_HOSTS` | agent-report | 通知先として許すホスト（既定 `notify-relay`）。パスは `/hooks/a2a/` の下だけ |
| `NOTIFY_INTERNAL_URL` | notify-relay | agent-report から届く notify-relay の URL（既定 `http://notify-relay:8080`）。`hookUrl` の元 |
| `TASK_DEADLINE_SECONDS`、`MAX_STAGE_SECONDS`、`MAX_STAGES`、`MAX_ACTIVE_PER_OWNER` ほか | agent-report | 長時間タスクの制限（`domain_agent/config.py`） |
| `OTEL_EXPORTER_OTLP_ENDPOINT`、`OTEL_SERVICE_NAME` | すべて | トレースの宛先（`http://otel-collector:4318`）とサービス名。他の `OTEL_*` は、Dockerfile の既定 |

## テスト

```bash
cd services
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q
```

Entra と Konnect には接続しない。署名の検証は本物（テスト用の RSA 鍵）で、Catalog、LLM、MCP は、偽物に差し替える。`tests/test_e2e_tasks.py` は、実際の HTTP（ループバック）で、Agent と notify-relay をつなぎ、Push 通知と SSE が、完了前に少しずつ届くことを確かめる。Kong は含まれない。

## イメージのビルド

ビルドコンテキストは `services/`（共通の `demo_common/` を、各イメージに含めるため）。

```bash
docker build -f agent_x/Dockerfile -t a2a-demo-agent-x .
docker build -f domain_agent/Dockerfile -t a2a-demo-domain-agent .
docker build -f notify_relay/Dockerfile -t a2a-demo-notify-relay .
docker build -f demo_api/Dockerfile -t a2a-demo-api .
```

起動コマンドは、`opentelemetry-instrument uvicorn <package>.main:app`（ポート 8080）。`/healthz` が、ヘルスチェックに使える（認証不要）。

## 設計上の判断

- Agent X は、A2A のサーバーとして Kong に直接つながる。応答の整形も、Agent X が行う。
- ドメイン Agent は、A2A サーバーが、処理を同一プロセスで行う。
- LLM は、Kong の `/llm` 経由だけで呼ぶ。呼び出しの資格情報は、Entra のクライアント資格情報。
- Push 通知の受信は、notify-relay が担う。Kong を通らず、コンテナー間の内部通信で届く。
