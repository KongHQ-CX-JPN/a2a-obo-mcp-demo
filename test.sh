#!/bin/bash
# 起動後の簡単な確認。画面の入口、Kong の認証（認証なしは 401）、Catalog からの発見を確かめる。
# 使い方: ./test.sh   （./run.sh で起動し、./scripts/register-catalog.sh で登録したあと）
set -uo pipefail
cd "$(dirname "$0")"
set -a; source ./.env; source ./.env-secret; set +a
BASE="${PUBLIC_BASE_URL:-http://localhost:8080}"
ng=0
check() { # 説明 期待 実際
  if [ "$2" = "$3" ]; then echo "OK   $1 ($3)"; else echo "NG   $1 (期待 $2、実際 $3)"; ng=1; fi
}
check "画面（SPA）"                          200 "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/")"
check "/agent-x は認証なしで拒否"             401 "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/agent-x/" -H 'Content-Type: application/json' -d '{}')"
check "AgentCard は認証なしで拒否"            401 "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/agents/weather/.well-known/agent-card.json")"
check "/hooks は外に出さない"                 404 "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/hooks/a2a/x")"
n=$(docker exec a2a-agent-x python -c "
import asyncio
from demo_common.catalog import Catalog
print(len(asyncio.run(Catalog().list_agents())))" 2>/dev/null || echo 0)
check "Catalog から発見した Agent の数"       3 "$n"
exit $ng
