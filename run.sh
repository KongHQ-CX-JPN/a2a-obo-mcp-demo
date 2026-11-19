#!/bin/bash
set -euo pipefail

# run.sh — A2A Catalog デモ（ローカル版）を起動する。
#
# 使い方:  ./run.sh [up|down]      既定は up
#
# up の流れ:
#   1. ./kongctl の宣言を、Konnect の AI Gateway 2.0 に apply する（作成と更新だけ。削除はしない）。
#   2. AI Gateway の ID を引き、ローカルのデータプレーン用の証明書を作って登録し、接続先を取得する。
#   3. docker-compose.yaml.tmpl を展開し、サービスをビルドして起動する。
#
# 必要なもの: kongctl, curl, jq, openssl, envsubst, docker (compose プラグイン)
# 設定は .env（秘密でない値）と .env-secret（秘密の値）から読む。どちらも Git に入れない。

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
ACTION="${1:-up}"

for bin in kongctl curl jq openssl envsubst docker; do
  command -v "$bin" >/dev/null 2>&1 || { echo "ERROR: '$bin' が見つかりません。" >&2; exit 1; }
done

# --- 設定の読み込み -------------------------------------------------------
[ -f "$HERE/.env" ] || { echo "ERROR: .env がありません。.env.example をコピーして値を入れてください。" >&2; exit 1; }
[ -f "$HERE/.env-secret" ] || { echo "ERROR: .env-secret がありません。.env-secret.example をコピーして値を入れてください。" >&2; exit 1; }
set -a
# shellcheck source=.env
source "$HERE/.env"
# shellcheck source=.env-secret
source "$HERE/.env-secret"
set +a

OUT="$HERE/out"
mkdir -p "$OUT" "$HERE/certs"
COMPOSE_FILE="$HERE/docker-compose.generated.yaml"

if [ "$ACTION" = "down" ]; then
  [ -f "$COMPOSE_FILE" ] || { echo "docker-compose.generated.yaml がありません（起動していません）。"; exit 0; }
  docker compose -f "$COMPOSE_FILE" down
  echo "停止しました。Konnect の AI Gateway と、データのボリュームは、残しています。"
  exit 0
fi
[ "$ACTION" = "up" ] || { echo "使い方: $0 [up|down]" >&2; exit 1; }

# --- 必須の設定 -----------------------------------------------------------
: "${AI_GATEWAY_NAME:?AI_GATEWAY_NAME を .env に設定してください}"
: "${KONNECT_TOKEN:?KONNECT_TOKEN を .env-secret に設定してください}"
for v in ENTRA_TENANT_ID ENTRA_SPA_CLIENT_ID ENTRA_AGENT_X_CLIENT_ID ENTRA_ADAPTER_CLIENT_ID ENTRA_LLM_API_CLIENT_ID \
         ENTRA_MCP_WEATHER_CLIENT_ID ENTRA_MCP_IPO_CLIENT_ID ENTRA_MCP_EARNINGS_CLIENT_ID ENTRA_NOTIFY_API_CLIENT_ID \
         ENTRA_AGENT_CLIENT_ID ENTRA_IPO_GROUP_ID ENTRA_EARNINGS_ESTIMATE_GROUP_ID \
         LLM_UPSTREAM_URL LLM_MODEL LLM_AUTH_HEADER_NAME; do
  [ -n "${!v:-}" ] || { echo "ERROR: $v を .env に設定してください。" >&2; exit 1; }
done
for v in ENTRA_AGENT_X_CLIENT_SECRET ENTRA_ADAPTER_CLIENT_SECRET ENTRA_AGENT_CLIENT_SECRET LLM_API_KEY KONNECT_SPAT; do
  [ -n "${!v:-}" ] || { echo "ERROR: $v を .env-secret に設定してください。" >&2; exit 1; }
done
REGION="${KONNECT_REGION:-us}"

# --- 派生する値と、既定値 ------------------------------------------------
export ENTRA_ISSUER="https://login.microsoftonline.com/${ENTRA_TENANT_ID}/v2.0"
export SCOPE_ADAPTER_WEATHER="api://${ENTRA_ADAPTER_CLIENT_ID}/weather.read"
export SCOPE_ADAPTER_IPO="api://${ENTRA_ADAPTER_CLIENT_ID}/ipo.read"
export SCOPE_ADAPTER_EARNINGS="api://${ENTRA_ADAPTER_CLIENT_ID}/earnings.read"
export SCOPE_MCP_WEATHER="api://${ENTRA_MCP_WEATHER_CLIENT_ID}/weather-data.read"
export SCOPE_MCP_IPO="api://${ENTRA_MCP_IPO_CLIENT_ID}/ipo-data.read"
export SCOPE_MCP_EARNINGS="api://${ENTRA_MCP_EARNINGS_CLIENT_ID}/earnings-data.read"
# OIDC のキャッシュ用の salt は、初回に作り、以後は同じ値を使う
[ -f "$OUT/oidc_salt" ] || openssl rand -hex 16 > "$OUT/oidc_salt"
export OIDC_SALT="${OIDC_SALT:-$(cat "$OUT/oidc_salt")}"
export LLM_EXTRA_HEADER="${LLM_EXTRA_HEADER:-x-demo:a2a-catalog}"
export CITADEL_API_KEY="${CITADEL_API_KEY:-unused}"
export ENABLE_PII="${ENABLE_PII:-true}" ENABLE_CITADEL="${ENABLE_CITADEL:-false}"
export KONG_INTERNAL_URL="${KONG_INTERNAL_URL:-http://kong-dp:8000}"
export PUBLIC_BASE_URL="${PUBLIC_BASE_URL:-http://localhost:${EDGE_PORT:-8080}}"
export EDGE_PORT="${EDGE_PORT:-8080}" GRAFANA_PORT="${GRAFANA_PORT:-3000}"
export PII_SANITIZER_IMAGE="${PII_SANITIZER_IMAGE:-kong/ai-pii-service:v0.3.1-ja}"
export REDIS_IMAGE="${REDIS_IMAGE:-redis:7-alpine}"
export OTEL_COLLECTOR_IMAGE="${OTEL_COLLECTOR_IMAGE:-otel/opentelemetry-collector-contrib:0.119.0}"
export TEMPO_IMAGE="${TEMPO_IMAGE:-grafana/tempo:2.7.2}"
export LOKI_IMAGE="${LOKI_IMAGE:-grafana/loki:3.4.2}"
export GRAFANA_IMAGE="${GRAFANA_IMAGE:-grafana/grafana:11.5.2}"

# --- Step 1: 宣言を、Konnect に apply する ---------------------------------
# kongctl/ を out/kongctl にコピーし、Citadel の app-id などの置き換えと、機能の有効・無効の切り替えを行ってから適用する。
echo "== kongctl/ を Konnect に apply します（リージョン: ${REGION}、AI Gateway: ${AI_GATEWAY_NAME}）=="
rm -rf "$OUT/kongctl" && cp -R "$HERE/kongctl" "$OUT/kongctl"
sed -i.bak "s/__CITADEL_APP_ID__/${CITADEL_APP_ID:-unused}/" "$OUT/kongctl/policies.yaml"
if [ "$ENABLE_PII" != "true" ]; then sed -i.bak '/^      - ai-sanitizer$/d' "$OUT/kongctl/models.yaml"; fi
if [ "$ENABLE_CITADEL" != "true" ]; then sed -i.bak '/^      - ai-custom-guardrail$/d' "$OUT/kongctl/models.yaml"; fi
find "$OUT/kongctl" -name '*.bak' -delete

kongctl apply -f "$OUT/kongctl" --recursive \
  --pat "$KONNECT_TOKEN" --region "$REGION" \
  --write-secret 'llm-api-key-secret#value' \
  --write-secret 'obo-agent-x-secret#value' \
  --write-secret 'obo-adapter-secret#value' \
  --write-secret 'citadel-api-key-secret#value' \
  --auto-approve -o json \
  > "$OUT/apply-result.json"

AIGW_ID=$(jq -r '.execution.applied_changes[] | select(.resource_type=="ai_gateway") | .resource_id' "$OUT/apply-result.json")
if [[ -z "$AIGW_ID" || "$AIGW_ID" == "null" ]]; then
  # すでにあるときは、名前から引く
  AIGW_ID=$(kongctl get ai-gateway "$AI_GATEWAY_NAME" --pat "$KONNECT_TOKEN" --region "$REGION" -o json | jq -r '.id')
fi
[[ -n "$AIGW_ID" && "$AIGW_ID" != "null" ]] || { echo "ERROR: AI Gateway の ID を引けませんでした" >&2; exit 1; }
echo "AI Gateway ID: $AIGW_ID"

# --- Step 2: ローカルのデータプレーンの証明書を作り、登録する -----------------
echo "== データプレーンの準備 =="
find "$HERE/certs" -type f ! -name .gitkeep -delete
openssl req -new -x509 -nodes -newkey ec:<(openssl ecparam -name secp384r1) \
  -keyout "$HERE/certs/cluster.key" -out "$HERE/certs/cluster.crt" \
  -days 1 -subj "/CN=kong_clustering" > /dev/null 2>&1
chmod 644 "$HERE/certs/cluster.crt" "$HERE/certs/cluster.key"
CERT_CONTENT=$(awk 'NF {sub(/\r/, ""); printf "%s\\r\\n",$0;}' "$HERE/certs/cluster.crt")

EXISTING_CERT_IDS=$(curl -s "https://$REGION.api.konghq.com/v1/ai-gateways/$AIGW_ID/data-plane-certificates" \
  -H "Authorization: Bearer $KONNECT_TOKEN" -H "Accept: application/json" | jq -r '.data[]?.id // empty')
for CERT_ID in $EXISTING_CERT_IDS; do
  curl -s -o /dev/null -X DELETE \
    "https://$REGION.api.konghq.com/v1/ai-gateways/$AIGW_ID/data-plane-certificates/$CERT_ID" \
    -H "Authorization: Bearer $KONNECT_TOKEN"
done

PIN_STATUS=$(curl -s -o "$OUT/pin-result.json" -w '%{http_code}' --request POST \
  --url "https://$REGION.api.konghq.com/v1/ai-gateways/$AIGW_ID/data-plane-certificates" \
  --header 'Accept: application/json' --header "Authorization: Bearer $KONNECT_TOKEN" \
  --header 'Content-Type: application/json' \
  --data "{\"cert\": \"${CERT_CONTENT}\", \"title\": \"${KONG_CONTAINER_NAME}-cert\"}")
[[ "$PIN_STATUS" == "200" || "$PIN_STATUS" == "201" ]] || { echo "ERROR: 証明書の登録に失敗しました ($PIN_STATUS)"; cat "$OUT/pin-result.json"; exit 1; }

AIGW_INFO=$(curl -sX GET "https://$REGION.api.konghq.com/v1/ai-gateways/$AIGW_ID" \
  --fail-with-body -H "Authorization: Bearer $KONNECT_TOKEN" -H "Accept: application/json")
CP_ENDPOINT=$(echo "$AIGW_INFO" | jq -r '.endpoints.configuration')
TELEMETRY_ENDPOINT=$(echo "$AIGW_INFO" | jq -r '.endpoints.telemetry')

export KONG_CLUSTER_CONTROL_PLANE="${CP_ENDPOINT#https://}:443"
export KONG_CLUSTER_SERVER_NAME="${CP_ENDPOINT#https://}"
export KONG_CLUSTER_TELEMETRY_ENDPOINT="${TELEMETRY_ENDPOINT#https://}:443"
export KONG_CLUSTER_TELEMETRY_SERVER_NAME="${TELEMETRY_ENDPOINT#https://}"

# --- Step 3: 各サービスに渡す環境変数と、compose ファイルを作る --------------
# out/runtime.env: .env の変数と、派生した値（秘密でない値）。compose の env_file で、サービスに渡す。
# out/runtime-secret.env: サービスが実行時に使う秘密の値だけ（Agent が /llm を呼ぶ client secret と、Catalog を読むトークン）。
# Kong の OBO の client secret、LLM の API キー、Konnect の個人アクセストークンは、サービスには渡さない（Konnect の Config Store に入る）。
{
  grep -oE '^[A-Z][A-Z0-9_]*=' "$HERE/.env" | sed -E 's/=$//'
  printf '%s\n' ENTRA_ISSUER OIDC_SALT KONG_INTERNAL_URL PUBLIC_BASE_URL
} | sort -u | while read -r name; do
  printf '%s=%s\n' "$name" "${!name:-}"
done > "$OUT/runtime.env"
printf '%s=%s\n' ENTRA_AGENT_CLIENT_SECRET "$ENTRA_AGENT_CLIENT_SECRET" KONNECT_SPAT "$KONNECT_SPAT" > "$OUT/runtime-secret.env"
# Agent が Kong の URL を検証するための設定（compose 内のホスト名と、http を許す）
cat >> "$OUT/runtime.env" <<'EOF'
ALLOWED_KONG_HOSTS=kong-dp
ALLOW_INSECURE_HTTP=true
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=none
OTEL_LOGS_EXPORTER=none
OTEL_PROPAGATORS=tracecontext
EOF
chmod 600 "$OUT/runtime.env" "$OUT/runtime-secret.env"

# テンプレートにある ${NAME} だけを置き換える（それ以外の $ は、そのまま残す）
TEMPLATE_VARS=$(grep -oE '\$\{[A-Z_0-9]+\}' docker-compose.yaml.tmpl | sort -u | tr '\n' ' ')
# shellcheck disable=SC2016
envsubst "$TEMPLATE_VARS" < docker-compose.yaml.tmpl > "$COMPOSE_FILE"

# --- Step 4: サービスをビルドして起動する ------------------------------------
# 同じポートを使っているコンテナーがあるときは、警告して止める（他のコンテナーは、削除しない）。
for P in "$KONG_PROXY_HTTP_PORT" "$EDGE_PORT" "$GRAFANA_PORT"; do
  CONFLICT=$(docker ps --filter "publish=${P}" --format '{{.Names}}' | grep -v -E "^(${KONG_CONTAINER_NAME}|a2a-)" || true)
  if [[ -n "$CONFLICT" ]]; then
    echo "ERROR: ポート ${P} を、次のコンテナーが使っています: $CONFLICT" >&2
    echo "       そのコンテナーを止めるか、.env のポート（KONG_PROXY_HTTP_PORT、EDGE_PORT、GRAFANA_PORT）を変えてください。" >&2
    exit 1
  fi
done

echo "== サービスをビルドして起動します =="
docker compose -f "$COMPOSE_FILE" up -d --build

echo "== データプレーンの同期を待ちます =="
for i in $(seq 1 60); do
  DP_VERSION=$(curl -sX GET "https://$REGION.api.konghq.com/v1/ai-gateways/$AIGW_ID/nodes" \
    -H "Authorization: Bearer $KONNECT_TOKEN" \
    | jq -r --arg h "$KONG_CONTAINER_NAME" '.data[]? | select(.hostname==$h) | .config_version // empty')
  EXPECTED_VERSION=$(curl -sX GET "https://$REGION.api.konghq.com/v1/ai-gateways/$AIGW_ID/expected-config-version" \
    -H "Authorization: Bearer $KONNECT_TOKEN" | jq -r '.expected_config_version // empty')
  [[ -n "$DP_VERSION" && "$DP_VERSION" == "$EXPECTED_VERSION" ]] && { SYNCED=1; break; }
  sleep 2
done
[[ "${SYNCED:-0}" == "1" ]] || echo "WARNING: 2 分待ちましたが、同期を確認できません。docker logs $KONG_CONTAINER_NAME を確認してください。"

echo ""
echo "起動しました。"
echo "  画面 (SPA)  : ${PUBLIC_BASE_URL}"
echo "  Kong (HTTP) : http://localhost:${KONG_PROXY_HTTP_PORT}"
echo "  Grafana     : http://localhost:${GRAFANA_PORT}"
echo "Catalog への登録（初回のみ）: ./scripts/register-catalog.sh"
echo "停止: ./run.sh down"
