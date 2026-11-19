#!/usr/bin/env bash
# Konnect Catalog の Agent（A2A AgentCard）と MCP Server を、冪等に登録する。
# Agent X は、Catalog からドメイン Agent と MCP の接続先を探す（services/demo_common/catalog.py）。
# 接続先の URL は、コンテナーから見た Kong の URL（KONG_INTERNAL_URL。既定 http://kong-dp:8000）で登録する。
#
# 使い方: ./scripts/register-catalog.sh [apply|delete]
#   読み込む設定: .env（KONNECT_API_URL、KONG_INTERNAL_URL など）と .env-secret（KONNECT_TOKEN: 個人アクセストークン）
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; source .env-secret; set +a

: "${KONNECT_TOKEN:?KONNECT_TOKEN を .env-secret に設定してください}"
KONNECT_API_URL=${KONNECT_API_URL:-https://us.api.konghq.com}
KONG_URL=${KONG_INTERNAL_URL:-http://kong-dp:8000}
MCP_REGISTRY_NAME=${MCP_REGISTRY_NAME:-}          # Registry（Tech Preview）に登録するときだけ設定する
KONNECT_LABS_API_URL=${KONNECT_LABS_API_URL:-https://klabs.us.api.konghq.com}
ACTION=${1:-apply}
H=(-H "Authorization: Bearer $KONNECT_TOKEN" -H 'Accept: application/json')
SLUGS=(weather ipo earnings)
# Catalog は Org 内で他のデモと共有される。ローカル版は、ラベルと名前を分けて、他の登録に触れない（delete も、この名前だけを消す）
CATALOG_DEMO_LABEL=${CATALOG_DEMO_LABEL:-a2a-catalog-local}
CATALOG_AGENT_SLUG_PREFIX=${CATALOG_AGENT_SLUG_PREFIX:-agent-local-}
CATALOG_MCP_NAME_PREFIX=${CATALOG_MCP_NAME_PREFIX:-a2a-local-}

render() { sed "s#__KONG_URL__#${KONG_URL%/}#g" "$1"; }

existing_agent_id() {
  curl -sS --fail-with-body "${H[@]}" "$KONNECT_API_URL/v1/agents?page%5Bsize%5D=100" |
    jq -r --arg s "$1" '.data[]? | select(.slug == $s) | .id' | head -n1
}

for s in "${SLUGS[@]}"; do
  slug="${CATALOG_AGENT_SLUG_PREFIX}$s"
  id=$(existing_agent_id "$slug")
  if [ "$ACTION" = delete ]; then
    [ -z "$id" ] || { curl -sS --fail-with-body -X DELETE "${H[@]}" "$KONNECT_API_URL/v1/agents/$id" && echo "deleted agent $slug"; }
    continue
  fi
  card=$(render "catalog/agents/$s.json")
  if [ -z "$id" ]; then
    payload=$(jq -n --argjson card "$card" --arg slug "$slug" --arg label "$CATALOG_DEMO_LABEL" --arg domain "$s" '{
      source_type: "manual", slug: $slug, display_name: $card.name,
      overview: $card.description, labels: {demo: $label, protocol: "a2a", domain: $domain}}')
    id=$(curl -sS --fail-with-body -X POST "${H[@]}" -H 'Content-Type: application/json' -d "$payload" \
      "$KONNECT_API_URL/v1/agents" | jq -er .id)
    echo "created agent $slug ($id)"
  fi
  # AgentCard は「バージョン」として登録する。同じ version が既にあれば何もしない（URL を変えるときは version を上げる）
  ver=$(jq -r .version <<<"$card")
  if curl -sS --fail-with-body "${H[@]}" "$KONNECT_API_URL/v1/agents/$id/versions?page%5Bsize%5D=100" |
      jq -e --arg v "$ver" '.data[]? | select(.version == $v)' >/dev/null; then
    echo "agent $slug: version $ver は登録済み（カードを変える場合は version を上げる）"
  else
    curl -sS --fail-with-body -X POST "${H[@]}" -H 'Content-Type: application/json' \
      -d "$(jq -n --argjson c "$card" '{agent_card: $c}')" "$KONNECT_API_URL/v1/agents/$id/versions" |
      jq -c '{agent: "'"$slug"'", version, supported_interfaces}'
  fi
done

# ---- MCP: Catalog の MCP Server（/v1/mcp-servers）とバージョン ----
existing_mcp_id() {
  curl -sS --fail-with-body "${H[@]}" "$KONNECT_API_URL/v1/mcp-servers?page%5Bsize%5D=100" |
    jq -r --arg n "$1" '.data[]? | select(.name == $n) | .id' | head -n1
}
for s in "${SLUGS[@]}"; do
  body=$(render "catalog/mcp-servers/$s.json"); body=$(jq --arg p "$CATALOG_MCP_NAME_PREFIX" '.server.name |= sub("^a2a-demo-"; $p)' <<<"$body"); name=$(jq -r .server.name <<<"$body")
  id=$(existing_mcp_id "$name")
  if [ "$ACTION" = delete ]; then
    [ -z "$id" ] || { curl -sS --fail-with-body -X DELETE "${H[@]}" "$KONNECT_API_URL/v1/mcp-servers/$id" && echo "deleted mcp server $name"; }
    continue
  fi
  if [ -z "$id" ]; then
    id=$(curl -sS --fail-with-body -X POST "${H[@]}" -H 'Content-Type: application/json' \
      -d "$(jq .server <<<"$body")" "$KONNECT_API_URL/v1/mcp-servers" | jq -er .id)
    echo "created mcp server $name ($id)"
  fi
  ver=$(jq -r .version.version <<<"$body")
  if curl -sS --fail-with-body "${H[@]}" "$KONNECT_API_URL/v1/mcp-servers/$id/versions?page%5Bsize%5D=100" |
      jq -e --arg v "$ver" '.data[]? | select(.version == $v)' >/dev/null; then
    echo "mcp server $name: version $ver は登録済み"
  else
    curl -sS --fail-with-body -X POST "${H[@]}" -H 'Content-Type: application/json' \
      -d "$(jq .version <<<"$body")" "$KONNECT_API_URL/v1/mcp-servers/$id/versions" |
      jq -c '{mcp_server: "'"$name"'", version, remotes}'
  fi
done

# ---- MCP: Registry（Tech Preview。MCP_REGISTRY_NAME を設定したときだけ） ----
[ -n "$MCP_REGISTRY_NAME" ] || exit 0
REG_URL="$KONNECT_LABS_API_URL/v0/mcp-registries/$MCP_REGISTRY_NAME/v0.1"
if [ "$(curl -s -o /dev/null -w '%{http_code}' "${H[@]}" "$REG_URL/servers")" != 200 ]; then
  echo "mcp registry: '$MCP_REGISTRY_NAME' を利用できないためスキップ（この Org では Registry API が 404）"
  exit 0
fi
for s in "${SLUGS[@]}"; do
  body=$(render "catalog/mcp/$s.json"); name=$(jq -r .name <<<"$body")
  if [ "$ACTION" = delete ]; then
    echo "NOTE: Registry の Server 削除 API は未確認のため $name は手動で削除してください" >&2; continue
  fi
  if curl -sS --fail-with-body "${H[@]}" "$REG_URL/servers" | jq -e --arg n "$name" '.servers[]? | select(.server.name == $n)' >/dev/null; then
    echo "mcp registry: $name は登録済み"
  else
    curl -sS --fail-with-body -X POST "${H[@]}" -H 'Content-Type: application/json' -d "$body" "$REG_URL/publish" | jq -c '.server.name // .'
  fi
done
