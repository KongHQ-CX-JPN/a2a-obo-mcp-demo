# A2A Catalog デモ

Kong AI Gateway の上で、A2A の Agent と MCP サーバーを Konnect の Catalog から発見して呼び出すデモを、docker-compose でローカルに動かす構成である。認証と認可は Entra ID を使い、それ以外（Kong のデータプレーン、Agent、MCP の元になる REST API、LLM への中継、回数制限、可観測性）はすべてローカルのコンテナーで動く。

質問を受けた Agent X が、Catalog から Agent を探し、必要な Agent だけを A2A で呼んで回答を統合する。Agent 間の呼び出し、MCP、LLM は、すべて Kong を通る。Kong は、Entra の JWT を検証し、On-Behalf-Of（OBO）で token を段ごとに交換し、業務権限（グループ）で認可する。

## デモの前提

| 種類 | 名前 | 役割 |
|---|---|---|
| Agent | Agent X（agent-x） | 利用者の質問を受け、必要な Agent に振り分け、回答を統合する |
| Agent | weather / ipo / earnings | 天気予報、直近の IPO 予定、企業の決算予定と業績予想を返す。同じイメージを `DEMO_DOMAIN` で切り替える |
| Agent | report（agent-report） | 段階的にレポートを作る長時間タスクのデモ。Task、SSE、Push 通知を扱う |
| MCP | 天気 / IPO / 決算 | 各 Agent が使う tool。Kong が REST API（demo-api）を MCP に変換して公開する |

利用者は 2 種類いる。IPO の情報を見られる利用者と、見られない利用者である。後者が質問すると、天気と決算は答えが返り、IPO だけが Kong に拒否されて部分回答になる。決算の業績予想は、さらに別のグループの利用者だけが取得でき、同じ MCP の中で Tool ごとに分かれる。これがデモの中心となる場面である。

## 構成

![A2A Catalog デモのアーキテクチャ](docs/architecture.svg)

ブラウザから Agent X まで、業務の要求はすべて Kong を通る（図の番号順にたどる）。Konnect の Catalog は接続先の発見だけを担い、通信は中継しない。図の生成元は [docs/architecture.py](docs/architecture.py) である。

| コンポーネント | 責務 |
|---|---|
| ブラウザ（SPA） | MSAL.js で Entra にサインインし、T0 を取る。質問を `/agent-x/` へ A2A で送る。長時間タスクは `/agents/report/` へ直接つなぎ、通知は notify-relay の SSE で受けてポップアップを出す |
| edge（nginx） | SPA の静的ファイルを返し、`/agent-x`、`/agents/`、`/mcp/`、`/llm/` を Kong へ、`/notify/` を notify-relay へ中継する。SPA と Kong を同じオリジンにして、CORS を避ける。`/hooks/` は外に出さない |
| Kong AI Gateway | JWT の検証、OBO、業務認可（ACL）、A2A と MCP のプロキシ、LLM の保護（PII のマスク、Citadel）、回数制限、サイズ制限、緊急停止、相関 ID、OpenTelemetry |
| agent-x | 質問を分解し、Catalog から Agent を発見し、LLM に必要な Agent を選ばせ、A2A で並列に呼び、回答を統合する |
| agent-weather / ipo / earnings | 受けた T1 を自分で検証し、Catalog から MCP の接続先を取り、LLM が提案した tool と引数をコードで検証してから、Kong 経由で MCP を呼ぶ |
| agent-report | 段階的に進むレポート作成を模す。Task、SSE、Push 通知、取消を A2A v1.0 で提供する（Task はメモリだけに保存するため、1 レプリカで動かす） |
| demo-api | デモ用の REST API。Kong が MCP に変換して公開する |
| notify-relay | agent-report の Webhook を受け、送信元の認証、重複と順序の判定、Task の登録確認を行い、画面へ SSE で流す。ブラウザは Webhook を受けられないため、受信だけを担う |
| pii-sanitizer | Kong の `ai-sanitizer` が、LLM への入出力を渡して、個人情報を検出させる（`kong/ai-pii-service`） |
| Redis | Kong の回数制限（`rate-limiting-advanced`）の共有カウンター |
| OTel Collector、Tempo、Loki、Grafana | Kong と各サービスから OTLP を受け、トレースとログを保存して可視化する。認証ヘッダーは、Collector で削除する |
| Konnect | AI Gateway の Control Plane（`kongctl` で宣言を apply する）と、Catalog |
| Entra ID | サインイン、JWKS、OBO |

compose のサービス名とコンテナー内のポートは、次のとおりである。Agent 同士と、Agent から MCP と LLM への通信は、すべて `http://kong-dp:8000`（`KONG_INTERNAL_URL`）の経由になる。ホストに公開するのは、edge、Kong、Grafana だけで、ポートは `.env` で変えられる。

| サービス名 | ポート | 内容 |
|---|---|---|
| `kong-dp` | 8000（proxy）、8100（status） | Data Plane（`kong/kong-ai-gateway:2.3.1`）。ネットワーク内のエイリアスは `kong-dp` |
| `edge` | 8080 | nginx。SPA と中継 |
| `agent-x` | 8080 | Agent X |
| `agent-weather`、`agent-ipo`、`agent-earnings`、`agent-report` | 8080 | ドメイン Agent と長時間タスク（同じイメージ） |
| `demo-api` | 8080 | デモ用の REST API |
| `notify-relay` | 8080 | Webhook の受信と SSE |
| `pii-sanitizer` | 8080 | PII の検出 |
| `redis` | 6379 | 回数制限のカウンター |
| `otel-collector` | 4317、4318 | OTLP の受信 |
| `tempo`、`loki`、`grafana` | 3200、3100、3000 | トレース、ログ、可視化 |

## 前提

- Docker（compose プラグイン付き）、`kongctl`（1.25 以降で確認）、`curl`、`jq`、`openssl`、`envsubst`
- Konnect のアカウント。AI Gateway を作れる権限の個人アクセストークンと、Catalog を読むためのトークン
- Entra ID のテナント（アプリ登録とグループを作れる権限）。`az` CLI でサインイン済みであること（Agent 用のアプリの作成に使う）
- OpenAI 互換の LLM の API（URL、モデル名、認証ヘッダーの値）
- Kong のデータプレーンのイメージは `kong/kong-ai-gateway:2.3.1`。Entra の OBO（`token_exchange`）は、AI Gateway 2.3 以降で使える

## Entra ID の準備

Entra のアプリ登録、スコープ、アプリロール、グループは、各自のテナントに作る。ローカル版で必要なものは、次のとおりである。API のアプリは、トークンのバージョンを 2 にする（`requestedAccessTokenVersion = 2`）。

| `.env` の変数 | 内容 |
|------|------|
| `ENTRA_SPA_CLIENT_ID` | ブラウザの SPA のアプリ（SPA の種類）。リダイレクト URI に `PUBLIC_BASE_URL` と同じ URL（末尾に `/`）を登録する。Agent X の API の `agent-x.invoke` と、ドメイン Agent の API の `report.read` の権限を付け、同意する |
| `ENTRA_AGENT_X_CLIENT_ID` | Agent X の API。スコープ `agent-x.invoke` を公開し、SPA を事前承認する。client secret を作る（Kong が OBO に使う）。ドメイン Agent の API の `weather.read`、`ipo.read`、`earnings.read` の権限を付ける |
| `ENTRA_ADAPTER_CLIENT_ID` | ドメイン Agent の API（T1 の audience）。スコープ `weather.read`、`ipo.read`、`earnings.read`、`report.read` を公開し、Agent X のアプリを事前承認する。トークンに `groups` claim が載るようにする（`groupMembershipClaims = SecurityGroup`）。client secret を作る（Kong が OBO に使う）。各 MCP の API の権限を付ける |
| `ENTRA_MCP_WEATHER_CLIENT_ID` | 天気 MCP の API（T2 の audience）。スコープ `weather-data.read` を公開し、ドメイン Agent の API のアプリを事前承認する |
| `ENTRA_MCP_IPO_CLIENT_ID` | IPO MCP の API。スコープ `ipo-data.read`。`groups` claim を載せる |
| `ENTRA_MCP_EARNINGS_CLIENT_ID` | 決算 MCP の API。スコープ `earnings-data.read`。`groups` claim を載せる |
| `ENTRA_LLM_API_CLIENT_ID` | `/llm` の API。アプリロール `llm.invoke`（アプリケーションに割り当てる種類） |
| `ENTRA_NOTIFY_API_CLIENT_ID` | 通知専用の API。アプリロール `notify.send`（アプリケーションに割り当てる種類） |
| `ENTRA_AGENT_CLIENT_ID` | Agent が `/llm` の呼び出しと通知の送信に使うアプリ（クライアント資格情報）。`./scripts/create-agent-app.sh` が、アプリの作成、`llm.invoke` と `notify.send` の割り当て、client secret の作成（`.env-secret` への書き込み）を行う |
| `ENTRA_IPO_GROUP_ID` | IPO を閲覧できるグループの object ID |
| `ENTRA_EARNINGS_ESTIMATE_GROUP_ID` | 業績予想の Tool を使えるグループの object ID |

OBO が動くためには、SPA のアプリ、Agent X の API、ドメイン Agent の API、各 MCP の API の間で、事前承認（または管理者の同意）が必要である。長時間タスク（report）の画面は、Agent X を通らず、ドメイン Agent の API の `report.read` の token を SPA が直接取る。そのため、SPA のアプリにも、この権限と同意が要る。

## 準備

```bash
cp .env.example .env
cp .env-secret.example .env-secret
```

`.env` に、Entra の ID と LLM の接続先を、`.env-secret` に、各種トークンと client secret を入れる。`.env` と `.env-secret` は、`.gitignore` で Git から外してある。

認証ヘッダーが `Authorization` ではなく、モデルをヘッダーで指定するゲートウェイを LLM に使うときの例:

```bash
# .env
LLM_UPSTREAM_URL=https://<ゲートウェイ>/chat/completions
LLM_MODEL=<モデル名>
LLM_AUTH_HEADER_NAME=apikey
LLM_EXTRA_HEADER=x-model:<モデルを選ぶ値>
# .env-secret
export LLM_API_KEY=<ヘッダーの値そのまま>
```

PII のマスキング（`ENABLE_PII`）は、既定で有効である。Citadel Radar は外部のサービスで、既定では無効にしてある（`ENABLE_CITADEL=false`）。使うときは、`.env` の `CITADEL_APP_ID` と、`.env-secret` の `CITADEL_API_KEY` を設定して、`ENABLE_CITADEL=true` にする。

## 起動

```bash
./run.sh
```

`run.sh` が行うことは、次の 4 つである。

1. `kongctl/` の宣言を、Konnect に apply する（`kongctl apply`。作成と更新だけで、削除はしない）。`AI_GATEWAY_NAME` の AI Gateway が、なければ作られる。すでにある AI Gateway と同じ名前を使うと、その AI Gateway に、このデモの設定が追加される。
2. データプレーンの証明書を作り、Konnect に登録する。
3. 各サービスの設定ファイル（`out/runtime.env`、`docker-compose.generated.yaml`）を作る。どちらも `.gitignore` の対象である。
4. サービスをビルドして起動し、データプレーンが設定を受け取るまで待つ。

起動したら、Konnect の Catalog に、Agent と MCP サーバーを登録する（初回のみ）。

```bash
./scripts/register-catalog.sh
```

ブラウザで `PUBLIC_BASE_URL`（既定 `http://localhost:8080`）を開き、Entra でサインインして質問する。Grafana は `http://localhost:<GRAFANA_PORT>`（既定 3000）である（ローカルのデモ用に、ログインなしで管理者として入れる設定にしてある）。

停止は、`./run.sh down` である。Konnect の AI Gateway は、残る。不要になったら、Konnect の画面か `kongctl delete` で消す。

## 確認

- `./test.sh` が、画面の入口、Kong の認証、Catalog の発見を確認する。
- Konnect の AI Gateway のノード一覧に、データプレーンが表示され、設定の版が一致していること。
- 画面から天気を質問し、回答が返ること。Grafana の「A2A Demo: Kong のリクエストとトレース」に、トレースが出ること。
- IPO のグループに入っていない利用者が、IPO の質問をすると、「権限なし」と区別して回答に載ること。
- 長時間タスクのレポートを開始し、進捗が流れ、完了時にブラウザの通知（ポップアップ）が出ること。通知の許可を、初回に求められる。ポップアップが出るのは、タブが開いている間だけである。

PII のマスクは、地名も対象にすることがある。たとえば、質問の「東京」が `PLACEHOLDER1` に置き換わり、LLM が場所を聞き返すことがある。デモの質問文は、この挙動を見て選ぶ。

## 設定を直すとき

- Kong の設定は `kongctl/` にある。直したら、`./run.sh` をもう一度実行する（apply は何度でも実行できる）。
- 構文と参照の確認だけをしたいときは、`./scripts/validate-kongctl.sh`（Konnect への書き込みはしない。実際の AI Gateway も作らない。`.env-secret` の `KONNECT_TOKEN` だけを使い、読み取りの plan を実行する）。
- Agent の緊急停止は、`kongctl/policies.yaml` の `request-termination-<agent>` の `enabled` を `true` にして、`./run.sh` を実行する。
- 回数制限は、Agent ごとの `rate-limiting-<agent>` ポリシーで、`limit` を変える（利用者ごとの 1 分あたりの回数。超えると 429）。

## トラブルシュート

| 症状 | 確認すること |
|------|------|
| `run.sh` が、設定が足りないと言って止まる | `.env` と `.env-secret` の、該当する変数に値を入れる |
| ポートが使われていると言って止まる | 他のコンテナーを止めるか、`.env` のポート（`KONG_PROXY_HTTP_PORT`、`EDGE_PORT`、`GRAFANA_PORT`）を変える。`run.sh` は、他のコンテナーを削除しない |
| データプレーンの同期が確認できない | `docker logs kong-dp`。Konnect への接続（外向きの 443）と、AI Gateway のイメージのタグを確認する |
| 401 | 画面で再サインインする。トークンの `aud` と `scp` が、`kongctl/auth_strategies.yaml` と合っているか確認する。OBO が失敗すると、401 になる |
| 403 | IPO のグループ、または業績予想のグループに、利用者が入っていない（`groups` claim に載るまで、サインインし直しが要る） |
| 429 / 413 | 回数制限（`rate-limiting-*`）か、リクエストサイズの制限（64 KB、`/llm` は 256 KB）に達した |
| `/llm` が 500（上流の名前解決に失敗） | リクエストの `model` が、Kong のモデル定義の名前（`llm`）になっているか確認する（`LLM_ROUTE_MODEL`） |
| `/llm` が 502 | `LLM_UPSTREAM_URL`、`LLM_AUTH_HEADER_NAME`、`LLM_API_KEY` を確認する。`docker logs kong-dp` に、上流のエラーが出る |
| `/llm` が 400（Blocked） | PII のマスキングか Citadel が、入出力を遮断した |
| Catalog から Agent が見つからない | `./scripts/register-catalog.sh` を実行したか。`.env-secret` の `KONNECT_SPAT` が Catalog を読めるか |
| ブラウザの通知が出ない | ブラウザの通知の許可と、タブが開いていることを確認する |

## token と利用者のコンテキスト

OBO は、Kong が confidential client として Entra に要求する（`token_exchange.grant_type = jwt_bearer`、`provider = microsoft`）。Agent は client secret を持たない。

| 記号 | 取得する主体と方法 | 宛先（aud） | 使う場所 |
|---|---|---|---|
| T0 | ブラウザ。Authorization Code + PKCE | Agent X の API（scope は `agent-x.invoke`） | ブラウザ → Kong。Kong が検証し、T1 に交換する |
| T1 | Kong（Agent X のアプリの client）。T0 を assertion にした OBO | ドメイン Agent の API（scope は `weather.read` など） | Kong → agent-x（`X-Exchanged-Token`）。agent-x が Kong の `/agents/*` を呼ぶときの `Authorization`。Kong とドメイン Agent が検証する |
| T2 | Kong（ドメイン Agent の API のアプリの client）。T1 を assertion にした OBO | 各 MCP の API（scope は `weather-data.read` など） | Kong → ドメイン Agent（`X-Exchanged-Token`）。ドメイン Agent が Kong の `/mcp/*` を呼ぶときの `Authorization` |
| LLM 用の token | Agent。専用の Entra アプリのクライアント資格情報 | `/llm` の API（アプリロール `llm.invoke`） | Agent → Kong の `/llm` |
| 通知用の token | agent-report。同じアプリのクライアント資格情報 | 通知専用の API（アプリロール `notify.send`） | agent-report → notify-relay。notify-relay が検証する |
| SPAT | Konnect のトークン | Catalog の読み取り | agent-x とドメイン Agent の発見 |
| report 用の token | ブラウザ。MSAL で取得 | ドメイン Agent の API（scope は `report.read`） | ブラウザ → Kong の `/agents/report`。OBO はせず、Kong とドメイン Agent が検証する |

T0、T1、T2 は利用者を表す委任の token で、LLM 用と通知用の token はサービスを表す。利用者の下流の権限を、サービスの token で置き換えるフォールバックは行わない。OBO の失敗時に、MCP をアプリ権限で再試行することもしない。

OBO の assertion の宛先は、交換を行う中間 API 自身でなければならない。そのため、T0 の宛先は Agent X の API で、その client が T1 を取る。T1 の宛先はドメイン Agent の API で、その client が T2 を取る。Kong 全体で 1 つの client、ということはない。

### Kong での OBO の設定

認証ストラテジー（`kongctl/auth_strategies.yaml`）が、Agent と MCP サーバー、モデルごとに 1 つずつある。次の点が要である。

- `audience_required` と `scopes_required` は、交換**後**の token に対する判定である。交換前の token の条件は `token_exchange.subject_token_issuers[].conditions`（`has_audience`、`has_scopes`）に書く。
- 上流には `upstream_access_token_header` を `x-exchanged-token` にして、交換後の token を渡す。交換前の `Authorization` を上流に残すには、`hide_credentials: false` を明示する必要がある（指定しないと、上流に届かない）。
- OBO を使う Agent と MCP サーバーには、`access.metadata` を設定しない。AI Gateway 2.3 の制約で、`access.metadata` を設定した MCP サーバーでは、token exchange が使えない。
- 交換できるのはアクセストークンだけで、subject の issuer での `verify_signature` と、actor token は使えない。
- Agent は、自分宛（aud が自分の API）の `Authorization` の token だけを検証し、交換後の token は検証せず渡す。この検証は token が正しいことの確認であり、要求が Kong を通ったことの証明ではない。Kong の迂回は、ネットワークの到達制御（compose では、Agent をホストに公開しない）で防ぐ前提である。

OBO の client secret は、Konnect の Config Store に入る。Agent のコンテナーには渡さない。コンテナーが持つ秘密は、LLM 用の token を取るクライアント資格情報（`ENTRA_AGENT_CLIENT_SECRET`）と、Catalog を読むトークン（`KONNECT_SPAT`）だけである。

## 処理の流れ

1 回の質問は次の順に進む。

1. ブラウザが Entra にサインインし、T0 を得る。
2. ブラウザが質問を、edge と Kong 経由で agent-x に A2A で送る。Kong は T0 を検証し、OBO で T1 を得て、`X-Exchanged-Token` で agent-x に渡す。
3. agent-x が Catalog で Agent を発見し、LLM に必要な Agent を選ばせる。
4. agent-x が、選ばれた Agent に A2A で並列に問い合わせる（Kong の `/agents/*`、T1）。Kong は T1 を検証し、業務認可を判定し、OBO で T2 を得て、ドメイン Agent に渡す。
5. ドメイン Agent が、Catalog で MCP の接続先を取り、LLM が提案した tool と引数をコードで検証してから、Kong 経由で MCP を呼ぶ（T2）。Kong は REST を MCP に変換し、Tool の ACL を判定する。必要なら繰り返して回答を作る。
6. agent-x が結果を統合する。取得できなかった Agent の理由は、LLM に任せずコードで末尾に追記する。

LLM が提案するのは、Agent の選択と tool の引数だけである。通信、引数の検証、認証は Agent のコードが行い、URL、scope、token、認可の判断を LLM に作らせない。入力が足りないときは推測で埋めず、確認事項として返す。

ループの回数、委譲の回数を制限し、403 を同じ要求で再試行しない。実装の値は次のとおりである。

| 項目 | 値 |
|---|---|
| ドメイン Agent の LLM の推論 | 最大 3 回 |
| ドメイン Agent の tool call | 総数で最大 3 回（検証で却下した提案も数える） |
| agent-x からの委譲 | 1 要求で、各 Agent に 1 回まで、総数で 3 回まで。並列に呼ぶ |
| 各 Agent に渡す質問 | 2000 文字まで |
| agent-x が Agent を待つ時間 | 60 秒（`A2A_TIMEOUT_SECONDS`） |

agent-x の応答は、A2A の Message の text part に、JSON（`answer`、`agents[]`、`timings`、`token_trace`）を入れて返す。Agent ごとの状態は `ok`、`denied`（業務権限なし）、`unauthorized`（token 不正）、`timeout`、`error`、`working`（長時間タスク）で区別する。形の詳細は [services/API.md](services/API.md) にある。

## IPO の業務認可

同じクライアントアプリに、IPO を見られる利用者と見られない利用者がサインインする。scope への同意と業務権限は別に判定する。T1 に `ipo.read` があっても、IPO の閲覧権限がなければ拒否する。

```mermaid
sequenceDiagram
  participant X as agent-x
  participant K as Kong
  participant AD as agent-ipo
  X->>K: agent-ipo へ SendMessage（T1）
  K->>K: JWT と ipo.read は正常
  K->>K: IPO の業務権限がない（groups に IPO のグループがない）
  K-->>X: HTTP 403（ACL の拒否）
  Note over K,AD: agent-ipo と IPO の MCP は呼ばれない
  X->>X: 天気と決算予定だけで部分回答
```

業務権限は、Entra の security group への所属を、token の `groups` claim で確認する。この claim を出すのは、T1 の宛先のドメイン Agent の API と、T2 の宛先の IPO の MCP の API である。Kong は、`/agents/ipo` と `/mcp/ipo` の ACL（`access.acls.allow`）で、IPO のグループだけを許可する。グループは `ENTRA_IPO_GROUP_ID` で渡す。ドメイン Agent も T1 の `groups` を再確認し、グループが未設定のときは許可しない（fail closed）。

OBO の失敗（同意不足、Conditional Access、client secret の不備）は、Kong が 401 で返す。Entra のエラーコードや claims challenge は取れない。agent-x は、403 を `denied`、401 を `unauthorized`、時間切れを `timeout`、それ以外を `error` として区別する。

### MCP の Tool 単位の認可

決算の MCP（`/mcp/earnings`）では、**同じ接続先のまま**、Tool ごとに call できる利用者を分けている。MCP サーバーの `tools[].access.acls` を使う。

| Tool | 内容 | 許可 |
|---|---|---|
| `get_earnings_schedule` | 決算発表日と IR 予定 | 利用者全員 |
| `get_earnings_estimates` | 業績予想 | 業績予想のグループ（`ENTRA_EARNINGS_ESTIMATE_GROUP_ID`）だけ |

許可されない利用者は、業績予想の Tool を呼べない（Kong が拒否する）。決算の Agent は、その場合、権限がないため取得できないと答え、推測で補わない。

## 長時間タスクと通知

agent-report のデモは、Task、SSE、Push 通知、取消を、画面から確認するためのものである。画面は、Agent X を通らず、Kong の `/agents/report` に A2A v1.0 で直接つなぐ。このとき使う token は、ドメイン Agent の API の `report.read`（OBO はしない）である。

進捗の確認には 3 つの方式があり、画面で切り替える。

| 方式 | 内容 |
|---|---|
| poll | 画面が `GetTask` を定期的に呼ぶ |
| SSE | 画面が `SendStreamingMessage` と `SubscribeToTask` で、進捗を受ける |
| Push 通知 | 画面が notify-relay に登録して `hookUrl` を得て、Task の通知先に載せる。agent-report が Webhook を送り、画面は notify-relay の SSE で受けて、ブラウザの Notification API でポップアップを出す |

Webhook は、Kong を通らず、agent-report から notify-relay へ、内部のネットワークで直接届く。AI Gateway 2.x には、Agent、MCP サーバー、モデル以外の一般の Route を定義するリソースがないためである。送信元は、`notify.send` のアプリロールを持つクライアント資格情報の token で認証する。

notify-relay は、通知の重複（通知 ID）と順序の逆転（連番）を判定し、終端状態を後から上書きしない。登録は、作った利用者だけが見られ、1 時間で期限が切れる。ポップアップが出るのは、タブが開いている間だけである。タブを閉じたあとの通知は、Web Push（Service Worker と VAPID）が必要で、対象外である。

## Catalog、AgentCard、MCP の発見

Agent X とドメイン Agent は、Konnect の Catalog から接続先を探す（読み取り専用のトークン `KONNECT_SPAT`）。

- **Agent:** ラベルで、このデモの Agent だけに絞る。接続先は、各 Agent の最新バージョン（AgentCard）の `supported_interfaces` の URL を使う。取れないときだけ、Kong の URL と Agent の名前から組み立てる（警告を出す）。
- **MCP:** Catalog の MCP サーバーの最新バージョンの `remotes` から、streamable-http の URL を取る。
- **URL の検証:** 許可したホスト（`ALLOWED_KONG_HOSTS`、compose では `kong-dp`）と、決まったパスの接頭辞（`/agents/`、`/mcp/`、`/llm/`）だけを許す。compose の内側は http のため、`ALLOW_INSECURE_HTTP=true` で http を許す。任意の URL へ token を送らない。
- **キャッシュ:** 結果は TTL 付きで保存し、Catalog が落ちたときは、有効期限内の最後の正常値を使う。キャッシュがないときは、推測した URL へ接続せず、エラーにする。
- **登録の分離:** Catalog は、Org 内で他のデモと共有されることがある。このデモは、ラベル（`a2a-catalog-local`）、Agent の名前（`agent-local-*`）、MCP の名前（`a2a-local-*-mcp`）を決め、`.env` の `CATALOG_*` で指定する。他の登録と混ざると、許可外の URL が 1 つあるだけで、一覧の取得が全体で失敗する。

登録は `scripts/register-catalog.sh` で行う。`delete` は、このデモ用の名前だけを消す。

## Route と Kong の構成

Kong の構成は、`kongctl/` の宣言（Konnect の AI Gateway のリソース）が正本である。`./run.sh` が、`kongctl apply` で Konnect に反映し、Data Plane を起動する。

| 入口の Path | Kong のリソース | 上流 | 認可 |
|---|---|---|---|
| `/agent-x` | Agent（a2a） | agent-x | OBO（T0 → T1） |
| `/agents/weather`、`/agents/earnings` | Agent（a2a） | 各ドメイン Agent | OBO（T1 → T2） |
| `/agents/ipo` | Agent（a2a） | agent-ipo | OBO（T1 → T2）、IPO のグループの ACL |
| `/agents/report` | Agent（a2a） | agent-report | T1 の検証（`report.read`） |
| `/mcp/weather`、`/mcp/ipo`、`/mcp/earnings` | MCP サーバー（conversion-only） | demo-api | T2 の検証、IPO と業績予想は ACL |
| `/llm` | モデル | OpenAI 互換の LLM | LLM 用 token の検証（`llm.invoke`） |

`/llm` へのリクエストでは、`model` に、Kong のモデル定義の名前（`llm`）を指定する。上流の LLM のモデル名ではない（`LLM_ROUTE_MODEL`）。

### LLM への入出力の保護と緊急停止

`/llm` には、次のポリシーを付ける。

| 順 | ポリシー | 内容 |
|---|---|---|
| 1 | `ai-sanitizer`（`ENABLE_PII=true`） | 氏名、電話番号、メールアドレス、社員 ID（`[A-Z]` と数字 6 桁）、顧客 ID（`CUST-` と数字 6 桁）などを、pii-sanitizer で検出し、プレースホルダー（`PLACEHOLDER1` など）に置き換える。応答のプレースホルダーは元に戻さず、検出した原文はログに残さない。サービスに届かないときは、遮断する |
| 2 | `ai-custom-guardrail`（`ENABLE_CITADEL`） | Citadel によるプロンプトインジェクションなどの検査。外部のサービスで、キーが要るため、既定では無効 |
| - | `request-size-limiting` | `/llm` は 256 KB まで |
| - | `llm-extra-header` | 上流の LLM に、追加のヘッダー（ゲートウェイがモデルを選ぶヘッダーなど）を付ける |

各 Agent には、緊急停止用の `request-termination`（503）のポリシーがあり、既定では無効（`enabled: false`）である。止めるときは、`enabled` を `true` にして `./run.sh` で適用する。

### 呼び出し回数とリクエストサイズの制限

| 対象 | 回数制限（60 秒、スライディング） | サイズ |
|---|---|---|
| `/agent-x` | 10 回 | 64 KB |
| `/agents/*` | 各 20 回 | 64 KB |
| `/llm` | なし | 256 KB |

回数制限は、`rate-limiting-advanced` で、ローカルの Redis に保存する。

## 可観測性

Kong の `opentelemetry` ポリシーと、各サービスの OpenTelemetry が、OTel Collector（`http://otel-collector:4318`）に OTLP で送る。Prometheus とログ系のプラグインは使わず、Collector に一本化している。Collector は、`Authorization`、`X-Exchanged-Token` などのヘッダーの属性を削除してから、トレースを Tempo に、ログを Loki に送る。Grafana に、Tempo と Loki のデータソースと、リクエストの一覧のダッシュボードがあり、ログからトレースへ移れる。相関 ID（`X-Correlation-ID`）は、Kong が付け、Agent が引き継ぐ。

## 制約

- **一般の Route がない。** AI Gateway 2.x は、Agent、MCP サーバー、モデル以外の Route を定義できない。Webhook を Kong に載せられないため、agent-report から notify-relay へ直接送る。
- **`access.metadata` と OBO は両立しない。** OBO を使う MCP サーバーには、RFC 9728 の探索情報（`access.metadata`）を付けていない。
- **Kong の迂回は、ネットワークで防ぐ。** Agent の token の検証は、要求が Kong を通った証明にならない。compose では、Agent をホストに公開しない。
- **ポップアップ通知は、タブが開いている間だけ。** タブを閉じたあとの通知は、Web Push が要る。
- **Task は、メモリだけに保存する。** agent-report は、1 レプリカで動かし、再起動で Task を失う。
- **Entra の準備は、各自が行う。** アプリの登録、scope、事前承認、グループ、client secret が要る。

## 秘密情報の扱い

- `.env`、`.env-secret`、`certs/`、`out/`、`docker-compose.generated.yaml` は、`.gitignore` の対象である。公開前に、`git status` で、これらが含まれていないことを確認する。
- このリポジトリのコードと設定に、個人名、テナント ID、client ID、FQDN、社内の URL は書いていない。値は、すべて `.env` から渡す。
- Grafana の匿名ログイン（管理者）は、ローカルのデモ用である。他のホストに公開するときは、`docker-compose.yaml.tmpl` の `GF_AUTH_*` を外す。
- `kongctl/` の宣言には、秘密の値を書かない。client secret と API キーは、Konnect の Config Store に書き込まれ、設定からは `{vault://...}` で参照される。
- Kong のデータプレーンの証明書（`certs/`）は、起動のたびに作り直す（有効期間 1 日。Konnect に登録する公開鍵だけを使う）。

## ディレクトリ

| パス | 内容 |
|------|------|
| `kongctl/` | Konnect の AI Gateway の宣言（Agent、MCP サーバー、モデル、認証ストラテジー、ポリシー、Vault） |
| `services/` | Agent X、ドメイン Agent、notify-relay、demo-api、共通ライブラリ、テスト（環境変数は [services/README.md](services/README.md)、API の形は [services/API.md](services/API.md)） |
| `web/`、`edge/` | SPA と、nginx の入口 |
| `config/` | OTel Collector、Tempo、Loki、Grafana の設定とダッシュボード |
| `catalog/`、`scripts/` | Konnect Catalog への登録（`register-catalog.sh`）、Agent 用の Entra アプリの作成（`create-agent-app.sh`）、設定の検証 |
| `docker-compose.yaml.tmpl`、`run.sh` | compose のテンプレートと、起動のスクリプト |
| `docs/` | 構成図（`architecture.svg`、生成元の `architecture.py`） |

## 参考資料

- Kong AI Gateway: <https://developer.konghq.com/ai-gateway/>
- OIDC の認証ストラテジー: <https://developer.konghq.com/ai-gateway/openid-connect/>
- A2A プロトコル: <https://a2a-protocol.org/>
- Microsoft Entra の On-Behalf-Of フロー: <https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow>
