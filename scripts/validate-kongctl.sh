#!/usr/bin/env bash
# kongctl/ の宣言を検証する（Konnect への書き込みはしない。plan は読み取りだけ）。
# 環境変数は、ダミーの値で埋める。実在の AI Gateway は作らない。KONNECT_TOKEN だけは、.env-secret から読む。
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env-secret; set +a
: "${KONNECT_TOKEN:?KONNECT_TOKEN を .env-secret に設定してください}"
for v in $(grep -rhoE '!env [A-Z_0-9]+' kongctl | sed 's/!env //' | sort -u); do
  export "$v=${!v:-dummy-$v}"
done
export AI_GATEWAY_NAME=a2a-validate-only
mkdir -p out
kongctl plan --mode apply -f ./kongctl --recursive --pat "$KONNECT_TOKEN" --region "${KONNECT_REGION:-us}" --output-file out/plan-check.json
jq -r '.summary // .' out/plan-check.json
