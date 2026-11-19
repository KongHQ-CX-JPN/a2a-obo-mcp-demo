# サービスの API（画面、Kong、他のサービスが使う形）

サービスの実装（`services/`）が実際に返す形を、ここに書く。画面（`web/`）と Kong の宣言（`kongctl/`）は、この形に合わせる。

## Agent X（`/agent-x`、A2A）

画面は、Kong の `/agent-x` へ、A2A（JSON-RPC）で質問を送る。同じ endpoint が、v1.0 と v0.3 を受ける。

```http
POST /agent-x/  （Kong の strip_path により、agent-x では `/`）
Authorization: Bearer <T0>           audience は Agent X の API (ENTRA_AGENT_X_CLIENT_ID)、scope は agent-x.invoke
X-Exchanged-Token: <T1>              Kong が T0 を OBO で交換したもの。画面は付けない
A2A-Version: 1.0                     0.3 も可
```

```json
{"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {
  "message": {"messageId": "<uuid>", "role": "ROLE_USER", "parts": [{"text": "明日の東京の天気と、直近のIPOを教えて"}],
              "metadata": {"a2a_version": "1.0"}},
  "configuration": {}}}
```

- 質問は 1〜2000 文字。`message.metadata.a2a_version`（`"0.3"` か `"1.0"`）で、Agent X が委譲先の Agent を呼ぶときの A2A のバージョンを選ぶ。省略すると、リクエストの `A2A-Version` ヘッダー、それもなければ `1.0`。
- v0.3 の場合は、`method: "message/send"`、`role: "user"`、`parts: [{"kind": "text", "text": "..."}]`（応答は Message そのもの）。

応答は、A2A の Message。`result.message.parts[0].text`（v0.3 は `result.parts[0].text`）が、次の JSON の文字列である。

```json
{
  "answer": "統合した回答 (取得できなかった項目と理由が、末尾に付く)",
  "agents": [
    {"id": "weather", "name": "Weather Agent", "status": "ok|denied|working|error",
     "http_status": 200, "reason": "IPO_ACCESS_DENIED など (ok 以外)", "detail": "各 Agent の回答、または理由の文",
     "elapsed_ms": 1234, "a2a_version": "1.0", "card_url": "...", "url_source": "catalog|convention",
     "response_body": "200 以外のときの本文 (500 字まで)",
     "token_trace": {"t1_received": {"fingerprint": "...", "claims": {}}, "t2": {"fingerprint": "...", "claims": {}}},
     "adapter_timing": {"domain_ms": 1000},
     "task": {"id": "...", "state": "working", "domain": "report"}}
  ],
  "correlation_id": "...", "a2a_version": "1.0", "user": "利用者の表示名",
  "token_trace": {"t0": {"fingerprint": "...", "claims": {}}, "t1": {"fingerprint": "...", "claims": {}}},
  "timings": {"agent_x": {"discover_ms": 0, "plan_ms": 0, "agents_ms": 0, "final_ms": 0, "total_ms": 0}, "request": {"total_ms": 0}}
}
```

- `status` が `working` の Agent は、長時間タスク（report）を受け付けたことを表す。`task.id` で、画面が Kong の `/agents/report` へ、`GetTask`、`SubscribeToTask`（SSE）、`CancelTask` を直接送る。
- token 本体は、どこにも含まれない（claim と fingerprint だけ）。
- エラーは、A2A のエラー（`error.code`、`error.message`、`error.data.error_type`）。Agent X 自身のエラーは `error_type: agent_x_error`。認証の失敗は、HTTP の 401 / 403 で、本文は `{"error": "...", "message": "..."}`。

## 長時間タスク（`/agents/report`、A2A v1.0 のみ）

画面は、Kong の `/agents/report` へ、A2A を直接送る。

- `Authorization: Bearer <T1>`: audience はドメイン Agent の API（`ENTRA_ADAPTER_CLIENT_ID`）、scope は `report.read`。report は MCP を呼ばないため、OBO で交換した token（`X-Exchanged-Token`）は要らない。画面は、このスコープで、MSAL から token を取る。
- 開始: `SendMessage`（`configuration.returnImmediately: true`）か `SendStreamingMessage`（SSE）。デモの制御は、`message.metadata.demo = {"stages": 1〜10, "stage_seconds": 0〜30, "fail_at": 1〜stages}`。
- 通知: `configuration.taskPushNotificationConfig = {"url": "<notify-relay の登録で得た hookUrl>"}`。通知先は、`notify-relay` の `hookUrl` だけが許される（他のホストとパスは、拒否される）。
- 照会、購読、取消: `GetTask`、`SubscribeToTask`、`CancelTask`。Task の所有者（検証済みの tid と oid）だけが使える。
- 1 利用者あたり、実行中の Task は 3、SSE の購読は 3 まで（環境変数で変えられる）。Task はメモリだけに保存される。agent-report は、1 レプリカ・1 プロセスで動かすこと。

## notify-relay（`/notify/`、画面の Webhook 受信と通知）

Webhook は、ブラウザが受けられない。ドメイン Agent が、notify-relay に送り、画面は SSE で受ける。edge は、`/notify/` を、パスを変えずに notify-relay へ中継する。

| API | 認証 | 内容 |
|------|------|------|
| `POST /notify/registrations` | 利用者の token（T0。audience は `ENTRA_AGENT_X_CLIENT_ID`、scope は `agent-x.invoke`） | 登録を作る。`201 {"registrationId", "hookUrl", "expiresInSeconds"}`。Task を開始する前に呼ぶ |
| `POST /notify/registrations/{id}/task` | 同上 | 本文 `{"taskId": "..."}`。登録と Task を結び付ける（省略可。最初の通知でも結び付く） |
| `GET /notify/registrations/{id}` | 同上 | `{"task_id", "state", "count", "items": [...]}`（poll 用） |
| `GET /notify/registrations/{id}/events` | 同上 | SSE。`event: notification` に、`data: {seq, id, kind, state, text, task_id, late, state_applied, received_at}`。Task が終端状態になると、`event: end` で終わる。15 秒ごとに、`: keepalive` を送る |
| `POST /hooks/a2a/{id}` | サービス token（内部。ドメイン Agent だけ） | A2A の Push 通知の受信。画面は呼ばない |

- 登録は、作った利用者（oid）だけが見られる。他人の登録は、存在しないのと同じ（404）。
- 登録は 1 時間で期限が切れる。Task ごとに、新しく登録する。
- `hookUrl` は、`http://notify-relay:8080/hooks/a2a/<登録 ID>`（`NOTIFY_INTERNAL_URL` で変えられる）。コンテナーの内側の URL で、画面からは届かない。画面は、`configuration.taskPushNotificationConfig.url` に、そのまま入れる。

## Catalog（Konnect）に必要な登録

Agent X とドメイン Agent は、Konnect の Catalog から接続先を探す（読み取り専用のトークン `KONNECT_SPAT`）。

- Agent: `slug` が `agent-weather`、`agent-ipo`、`agent-earnings`、`agent-report`。`labels` は `demo`（既定 `a2a-catalog`。ローカル版の登録は `a2a-catalog-local`）、`protocol: a2a`。接続先は、最新バージョンの `supported_interfaces[].url`（コンテナーから届く Kong の URL。例: `http://kong-dp:8000/agents/weather`）。取れないときだけ、`KONG_INTERNAL_URL` + `/agents/<名前>` で組み立てる。
- MCP サーバー: 名前が `a2a-demo-weather-mcp`、`a2a-demo-ipo-mcp`、`a2a-demo-earnings-mcp`。最新バージョンの `remotes[0]`（`streamable-http`）の URL が、Kong の `/mcp/<名前>`（例: `http://kong-dp:8000/mcp/weather`）。
- 接続先の URL は、`ALLOWED_KONG_HOSTS`（ホスト名）と、パスの接頭辞（`/agents/`、`/mcp/`、`/llm/`）で検証される。http は、`ALLOW_INSECURE_HTTP=true` のときだけ許される。
