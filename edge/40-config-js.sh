#!/bin/sh
# edge コンテナーの起動時に、環境変数から SPA の config.js を生成する（nginx 公式イメージの /docker-entrypoint.d/ で、nginx の起動前に実行される）。
# 値は、compose の environment（.env）から来る。未設定の変数は、空文字になる。
set -eu

: "${PUBLIC_BASE_URL:=}"
export ENTRA_TENANT_ID="${ENTRA_TENANT_ID:-}" ENTRA_SPA_CLIENT_ID="${ENTRA_SPA_CLIENT_ID:-}" \
  ENTRA_AGENT_X_CLIENT_ID="${ENTRA_AGENT_X_CLIENT_ID:-}" ENTRA_AGENT_X_SCOPE="${ENTRA_AGENT_X_SCOPE:-}" \
  ENTRA_ADAPTER_CLIENT_ID="${ENTRA_ADAPTER_CLIENT_ID:-}" ENTRA_MCP_CLIENT_ID="${ENTRA_MCP_CLIENT_ID:-}" \
  ENTRA_LLM_API_CLIENT_ID="${ENTRA_LLM_API_CLIENT_ID:-}" ENTRA_NOTIFY_API_CLIENT_ID="${ENTRA_NOTIFY_API_CLIENT_ID:-}" \
  PUBLIC_BASE_URL

# 置き換える変数を、明示する（JavaScript の ${...} などを、誤って置き換えないため）
VARS='${ENTRA_TENANT_ID} ${ENTRA_SPA_CLIENT_ID} ${ENTRA_AGENT_X_CLIENT_ID} ${ENTRA_AGENT_X_SCOPE} ${ENTRA_ADAPTER_CLIENT_ID} ${ENTRA_MCP_CLIENT_ID} ${ENTRA_LLM_API_CLIENT_ID} ${ENTRA_NOTIFY_API_CLIENT_ID} ${PUBLIC_BASE_URL}'
envsubst "$VARS" < /usr/share/nginx/templates-spa/config.js.template > /usr/share/nginx/html/config.js
echo "40-config-js.sh: config.js を生成した (tenant=${ENTRA_TENANT_ID:+set}, spa=${ENTRA_SPA_CLIENT_ID:+set}, agent-x=${ENTRA_AGENT_X_CLIENT_ID:+set})"
