#!/bin/bash
# Agent が Kong の /llm を呼び、Push 通知を送るための Entra アプリ（confidential client）を作る。
# Agent 専用のアプリを 1 つ作り、
# 次のアプリロールだけを割り当てる（最小の権限）。
#   - /llm の API の llm.invoke
#   - 通知専用 API の notify.send
# 実行する利用者には、アプリの登録と、アプリロールの割り当て（管理者の同意相当）ができる権限が要る。
# 何度実行しても、同じ名前のアプリを再利用する。client ID は .env、secret は .env-secret に書く（どちらも Git に入れない）。
# 使い方: az login 済みで ./scripts/create-agent-app.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"
set -a; source ./.env; source ./.env-secret; set +a

: "${ENTRA_LLM_API_CLIENT_ID:?.env に ENTRA_LLM_API_CLIENT_ID が必要}"
: "${ENTRA_NOTIFY_API_CLIENT_ID:?.env に ENTRA_NOTIFY_API_CLIENT_ID が必要}"
APP_NAME="${AGENT_APP_NAME:-a2a-demo-local-agent}"

setv() { # file name value  (.env は NAME=value、.env-secret は export NAME=value)
  local f=$1 n=$2 v=$3 pre=""
  [[ "$f" == *.env-secret ]] && pre="export "
  if grep -q "^${pre}${n}=" "$f"; then V="$v" N="$n" P="$pre" perl -pi -e 'BEGIN{$n=$ENV{N};$v=$ENV{V};$p=$ENV{P}} s/^\Q$p$n\E=.*/$p$n=$v/' "$f"
  else printf '%s%s=%s\n' "$pre" "$n" "$v" >> "$f"; fi
}

# 1. アプリ（同じ名前があれば再利用）
APP_ID=$(az ad app list --display-name "$APP_NAME" --query "[0].appId" -o tsv)
if [[ -z "$APP_ID" ]]; then
  APP_ID=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg --query appId -o tsv)
  echo "アプリを作成した: $APP_NAME"
else
  echo "既存のアプリを再利用する: $APP_NAME"
fi

# 2. Service Principal
SP_ID=$(az ad sp list --filter "appId eq '$APP_ID'" --query "[0].id" -o tsv)
[[ -n "$SP_ID" ]] || SP_ID=$(az ad sp create --id "$APP_ID" --query id -o tsv)

# 3. アプリロールの割り当て（llm.invoke と notify.send）。割り当て済みなら、そのまま
assign() { # api-client-id role-value
  local api=$1 role=$2 rsp rid
  rsp=$(az ad sp list --filter "appId eq '$api'" --query "[0].id" -o tsv)
  rid=$(az ad sp show --id "$api" --query "appRoles[?value=='$role'].id | [0]" -o tsv)
  [[ -n "$rsp" && -n "$rid" ]] || { echo "ERROR: $api に、アプリロール $role が見つからない" >&2; exit 1; }
  local have
  have=$(az rest --method GET --url "https://graph.microsoft.com/v1.0/servicePrincipals/$SP_ID/appRoleAssignments" \
    --query "value[?appRoleId=='$rid' && resourceId=='$rsp'] | length(@)" -o tsv)
  if [[ "$have" == "0" ]]; then
    az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/$SP_ID/appRoleAssignments" \
      --body "{\"principalId\":\"$SP_ID\",\"resourceId\":\"$rsp\",\"appRoleId\":\"$rid\"}" -o none
    echo "アプリロールを割り当てた: $role"
  else
    echo "アプリロールは割り当て済み: $role"
  fi
}
assign "$ENTRA_LLM_API_CLIENT_ID" "llm.invoke"
assign "$ENTRA_NOTIFY_API_CLIENT_ID" "notify.send"

# 4. client secret（.env-secret に無いときだけ作る。1 年）
setv ./.env ENTRA_AGENT_CLIENT_ID "$APP_ID"
if [[ -z "${ENTRA_AGENT_CLIENT_SECRET:-}" ]]; then
  SECRET=$(az ad app credential reset --id "$APP_ID" --append --display-name local-demo --years 1 --query password -o tsv)
  setv ./.env-secret ENTRA_AGENT_CLIENT_SECRET "$SECRET"
  echo "client secret を作り、.env-secret に書いた"
else
  echo "client secret は、.env-secret にある（作り直さない）"
fi
echo "完了: ENTRA_AGENT_CLIENT_ID を .env に書いた"
