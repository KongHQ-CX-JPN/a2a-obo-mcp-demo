# web（ブラウザの画面）と edge

Entra ID でサインインし、Kong AI Gateway 経由で Agent X に質問する画面である。ブラウザが A2A で Kong に直接つなぐ（仲介するサーバーはない）。

## 構成

| ファイル | 内容 |
|------|------|
| `index.html`、`app.js`、`styles.css` | 質問の画面。Agent X の応答（回答、各 Agent の状態、トークン交換の表、遅延の内訳）を表示する |
| `tasks.js` | 長時間タスク（report Agent）の画面。ポーリング、SSE、Push 通知の 3 通り |
| `config.js.template` | 設定のテンプレート。edge の起動時に、環境変数から `config.js` を生成する（値を書かない） |
| `vendor/msal-browser.min.js` | MSAL.js（Entra ID のサインイン） |
| `../edge/` | nginx。SPA の配信と、Kong・notify-relay への中継 |

## 経路

質問は、`POST {PUBLIC_BASE_URL}/agent-x/` に、A2A の JSON-RPC で送る。v1.0 は `SendMessage`、v0.3 は `message/send`（画面の「A2A」ボタンで切り替える）。`Authorization: Bearer` には、Entra から取った T0（Agent X 宛）を載せる。T0 の検証と、ドメイン Agent 宛の T1 への交換（OBO）は、Kong が行う。応答は、A2A の Message の text part に入った JSON（`answer`、`agents`、`timings`、`token_trace`）である。

長時間タスクは、`POST {PUBLIC_BASE_URL}/agents/report/` に、A2A v1.0 で、直接つなぐ。

- ポーリング: `SendMessage`（`returnImmediately`）→ `GetTask` を 2 秒おき
- SSE: `SendStreamingMessage`（切れたら、`GetTask` のあと `SubscribeToTask` で再購読）
- Push 通知: notify-relay（`/notify/`）に通知先を登録して `hookUrl` を得て、Task の `taskPushNotificationConfig` に載せる。通知は、agent-report → notify-relay に届き、画面は、notify-relay の SSE（`/notify/registrations/{id}/events`）で受けて、ブラウザの Notification API でポップアップを出す。SSE に失敗したときは、`/notify/registrations/{id}` を 2 秒おきに取得する。
- 取消: `CancelTask`

ポップアップは、Task を開始するときに、ブラウザの通知の許可を求める。タブを開いている間だけ動く（タブを閉じたあとの通知は、Web Push が必要で、対象外）。

## 設定

edge のコンテナーに、次の環境変数を渡す（compose の `environment`）。値は `.env` で設定する。

| 変数 | 用途 |
|------|------|
| `ENTRA_TENANT_ID` | Entra のテナント |
| `ENTRA_SPA_CLIENT_ID` | ブラウザ（SPA）のアプリ登録。リダイレクト URI に `${PUBLIC_BASE_URL}/` を登録する |
| `ENTRA_AGENT_X_CLIENT_ID` | T0 の audience |
| `ENTRA_AGENT_X_SCOPE` | 省略可。省略時は `api://<ENTRA_AGENT_X_CLIENT_ID>/agent-x.invoke` |
| `PUBLIC_BASE_URL` | ブラウザから見える URL（既定 `http://localhost:8080`） |
| `ENTRA_ADAPTER_CLIENT_ID`、`ENTRA_MCP_CLIENT_ID`、`ENTRA_LLM_API_CLIENT_ID`、`ENTRA_NOTIFY_API_CLIENT_ID` | トークン交換の表で、audience を名前で表示するため（省略可） |

## 実装の補足

- Agent X の結果を画面向けの ok / denied / error に揃える処理と、Task の応答を画面向けの形にする処理は、画面側（`app.js` の `mapAgent`、`tasks.js` の `summarizeTask`）に移した。
- トークン交換の表は、T0 をブラウザが、T1 以降を Agent X の応答（`token_trace`）から読む。Agent X が `token_trace` を返さないときは、表を出さない。
- 遅延の内訳は、「全体 − Agent X」を、ネットワーク・Kong・起動待ちの推定とする。

## 確認

- `node --check app.js tasks.js`
- edge の nginx の設定: `docker build -f edge/Dockerfile -t edge-test .`（リポジトリのルートで）のあと、`docker run --rm --entrypoint nginx edge-test -t`
