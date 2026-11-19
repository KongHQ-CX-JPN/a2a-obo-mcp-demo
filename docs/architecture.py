import os
# アーキテクチャ図 (docs/architecture.svg) の生成スクリプト。Kong ブランド (Dark テーマ) に合わせている。
# 使い方: python3 docs/architecture.py   (座標を直して、再生成できる。SVG を直接編集してもよい)
W, H = 1360, 1040
NAVY, LIME, BAY, WHITE = "#001408", "#CCFF00", "#CDD4CB", "#FFFFFF"
G700, G500, G800, GRID = "#4A4D49", "#858983", "#1A1F1B", "#313919"
FONT = "'Funnel Sans','Hiragino Sans','Noto Sans JP','Yu Gothic','Meiryo',system-ui,sans-serif"
o = []
add = o.append


def esc(t): return t.replace("&", "&amp;").replace("<", "&lt;")


def text(x, y, t, size=14, fill=WHITE, weight=700, anchor="start", extra=""):
    add(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}" {extra}>{esc(t)}</text>')


def label(x, y, t, anchor="middle", fill=BAY, size=12):
    add(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="700" fill="{fill}" text-anchor="{anchor}" paint-order="stroke" stroke="{NAVY}" stroke-width="4" stroke-linejoin="round">{esc(t)}</text>')


def line(pts, kind="main", marker=True, dots=()):
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    if kind == "main":
        st = f'stroke="{LIME}" stroke-opacity="0.85" stroke-width="2" stroke-dasharray="7 5"'; m = 'marker-end="url(#arr)"'
    else:
        st = f'stroke="{G500}" stroke-width="1.6" stroke-dasharray="2 5" stroke-linecap="round"'; m = 'marker-end="url(#arrg)"'
    add(f'<path d="{d}" fill="none" {st} {m if marker else ""}/>')
    for (x, y) in dots:
        add(f'<circle cx="{x}" cy="{y}" r="3.5" fill="{LIME if kind == "main" else G500}"/>')


def step(x, y, n):
    add(f'<circle cx="{x}" cy="{y}" r="12" fill="{LIME}"/>')
    text(x, y + 4.5, str(n), 13, NAVY, 800, "middle")


def node(x, y, w, h, title, sub, kind="app", chip=None):
    if kind == "app":      # 標準ノード
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="{G700}"/>')
    elif kind == "ai":     # AI ノード: 暗い背景 + lime の枠
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="{G800}" stroke="{LIME}" stroke-width="1.5"/>')
    elif kind == "focal":  # 焦点ノード: 白
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{WHITE}"/>')
    tc, sc = (NAVY, G700) if kind == "focal" else (WHITE, BAY)
    text(x + 18, y + 29, title, 16, tc)
    text(x + 18, y + 50, sub, 12, sc, 700)
    if chip:
        cw = 20 + 7.2 * len(chip)
        add(f'<rect x="{x + w - cw - 12}" y="{y + 12}" width="{cw}" height="22" rx="11" fill="{NAVY}" stroke="{LIME}" stroke-width="1"/>')
        text(x + w - cw / 2 - 12, y + 27, chip, 11, LIME, 700, "middle")


add(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="{FONT}">')
add('<title>A2A Catalog デモ（ローカル版）アーキテクチャ</title>')
add('<desc>ブラウザからAgent Xまで、すべての業務リクエストがKong AI Gatewayを通る構成。Entra ID以外はdocker-composeでローカルに動く。</desc>')
add(f'<defs><pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" stroke="{GRID}" stroke-width="0.6" opacity="0.55"/></pattern>'
    f'<marker id="arr" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M1 1L9 5L1 9z" fill="{LIME}"/></marker>'
    f'<marker id="arrg" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1L9 5L1 9z" fill="{G500}"/></marker></defs>')
add(f'<rect width="{W}" height="{H}" fill="{NAVY}"/><rect width="{W}" height="{H}" fill="url(#grid)"/>')

# ---- 行の位置 ----
R = [105, 211, 317, 423, 529, 635]     # Agent X, ドメイン Agent, agent-report, demo-api, LLM, notify-relay
NX, NW, NH = 800, 250, 72              # 右のノード列
KX0, KX1 = 540, 624                    # Kong のバー

# ---- Kong のバー ----
add(f'<rect x="{KX0}" y="56" width="{KX1 - KX0}" height="{R[5] + 62 - 56}" rx="42" fill="{LIME}"/>')
add(f'<g transform="translate({(KX0 + KX1) / 2},{(56 + R[5] + 62) / 2}) rotate(-90)"><text text-anchor="middle" font-size="22" font-weight="800" fill="{NAVY}" letter-spacing="2" y="-6">KONG AI GATEWAY</text>'
    f'<text text-anchor="middle" font-size="13" font-weight="700" fill="{NAVY}" y="16">ローカルの Data Plane  ·  すべての業務通信の入口</text></g>')

# ---- 左: 利用者とエッジ ----
node(40, R[0] - 36, 190, NH, "ブラウザ（SPA）", "Entraにサインイン", "app")
node(290, R[0] - 36, 180, NH, "edge（nginx）", "同じオリジンで中継", "app")
text(40, R[0] + 62, "利用者A: IPO権限あり", 12, BAY, 700)
text(40, R[0] + 82, "利用者B: IPO権限なし", 12, BAY, 700)

# ---- 右: ノード列 ----
node(NX, R[0] - 36, NW, NH, "agent-x", "A2A サーバー（Agent X）", "ai", "LLM")
node(NX, R[1] - 36, NW, NH, "ドメイン Agent ×3", "agent-weather / ipo / earnings", "ai", "LLM")
node(NX, R[2] - 36, NW, NH, "agent-report", "長時間タスク（Task・SSE・Push）", "app")
node(NX, R[3] - 36, NW, NH, "demo-api", "REST API（天気・IPO・決算）", "app")
node(NX, R[4] - 36, NW, NH, "LLM（OpenAI 互換）", "宛先は .env の LLM_UPSTREAM_URL", "ai", "LLM")
node(NX, R[5] - 36, NW, NH, "notify-relay", "Webhook の受信 → SSE", "app")

# ---- 右端: Entra ID と Konnect Catalog ----
add(f'<rect x="1296" y="69" width="54" height="{R[3] - R[0] + 72}" rx="27" fill="{WHITE}"/>')
add(f'<g transform="translate(1323,{(69 + R[3] + 36) / 2}) rotate(-90)"><text text-anchor="middle" font-size="15" font-weight="800" fill="{NAVY}" letter-spacing="1.5" y="-3">MICROSOFT ENTRA ID</text><text text-anchor="middle" font-size="11" font-weight="700" fill="{G700}" y="14">OIDC · OBO · JWKS</text></g>')
node(1086, R[1] - 36, 180, R[2] - R[1] + NH, "Konnect Catalog", "Agent / MCP Server", "focal")
text(1102, R[1] + 52, "Agent  3 件", 13, G700, 700)
text(1102, R[1] + 74, "（天気・IPO・決算）", 12, G500, 700)
text(1102, R[2] + 0, "MCP Server  3 件", 13, G700, 700)
text(1102, R[2] + 22, "tool 名と remote の URL", 12, G500, 700)

# ---- 業務リクエスト (Kong を通る) ----
line([(230, R[0]), (290, R[0])], dots=[(230, R[0])]);                       step(260, R[0] - 22, 1)
line([(470, R[0]), (KX0, R[0])], dots=[(470, R[0])]);                       step(505, R[0] - 22, 2); label(505, R[0] + 22, "T0")
line([(KX1, R[0] - 12), (NX, R[0] - 12)], dots=[(KX1, R[0] - 12)]);         step(650, R[0] - 34, 3); label(712, R[0] + 6 - 12, "T0 検証・OBO → T1", "middle", BAY, 11)
line([(NX, R[0] + 14), (KX1, R[0] + 14)], dots=[(NX, R[0] + 14)]);          step(650, R[0] + 36, 4); label(712, R[0] + 33, "A2A（T1）", "middle", BAY, 11)
line([(KX1, R[1] - 12), (NX, R[1] - 12)], dots=[(KX1, R[1] - 12)]);         step(650, R[1] - 34, 5); label(712, R[1] + 6 - 12, "T1 検証・ACL・OBO → T2", "middle", BAY, 11)
line([(NX, R[1] + 14), (KX1, R[1] + 14)], dots=[(NX, R[1] + 14)]);          step(650, R[1] + 36, 6); label(712, R[1] + 33, "MCP（T2）", "middle", BAY, 11)
line([(KX1, R[2]), (NX, R[2])], dots=[(KX1, R[2])]);                        label(712, R[2] + 22, "/agents/report · T1", "middle", BAY, 11)
line([(KX1, R[3]), (NX, R[3])], dots=[(KX1, R[3])]);                        step(650, R[3] - 22, 7); label(712, R[3] + 22, "/mcp/* · REST → MCP", "middle", BAY, 11)
label(712, R[3] + 38, "Tool 単位の ACL", "middle", BAY, 11)
# Agent X と各 Agent の LLM の呼び出しも、Kong の /llm を通る (Entra のクライアント資格情報の token)
line([(KX1, R[4]), (NX, R[4])], dots=[(KX1, R[4])]);                        label(712, R[4] + 22, "/llm · PII · Citadel", "middle", BAY, 11)
label(712, R[4] + 38, "（LLM 用 token）", "middle", BAY, 11)
# Webhook は、Kong を通らず、agent-report から notify-relay へ直接送る (AI Gateway 2.x に、一般の Route がないため)
line([(NX + NW, R[2]), (1068, R[2]), (1068, R[5]), (NX + NW, R[5])], "main");  step(1068, (R[2] + R[5]) // 2 - 40, 8)
label(1080, (R[2] + R[5]) // 2 + 8, "Webhook", "start", BAY, 11)
label(1080, (R[2] + R[5]) // 2 + 24, "（Kong を通らない）", "start", BAY, 11)
# notify-relay から画面へ (SSE)。Kong のバーの下をくぐって、edge へ戻る
line([(NX + NW // 2, R[5] + 36), (NX + NW // 2, 732), (420, 732), (420, R[0] + 36)], "main");  step(420, 560, 9)
label(560, 748, "SSE（edge の /notify/）→ ポップアップ通知", "middle", BAY, 11)

# ---- 認証・発見 (Kong を通らない) ----
line([(135, R[0] - 36), (135, 22), (1337, 22), (1337, 69)], "sub")
label(700, 16, "サインイン（Authorization Code + PKCE）→ T0", "middle")
line([((KX0 + KX1) // 2, 56), ((KX0 + KX1) // 2, 40), (1310, 40), (1310, 69)], "sub")
label(950, 36, "OBO（T0 → T1、T1 → T2）と JWKS の取得は、Kong が Entra ID に要求する", "middle")
line([(NX + NW, R[0]), (1296, R[0])], "sub");                              label(1150, R[0] - 8, "JWKS")
line([(NX + NW, R[1]), (1086, R[1])], "sub");                               label(1068, R[1] - 8, "SPAT", "middle")
line([(NX + NW, R[0] + 24), (1176, R[0] + 24), (1176, R[1] - 36)], "sub");  label(1120, R[0] + 18, "SPAT", "middle")

# ---- 左: 補足パネル ----
def panel(x, y, w, h, title, lines):
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="none" stroke="{G700}" stroke-width="1"/>')
    text(x + 16, y + 26, title, 11, LIME, 700, "start", 'letter-spacing="1.2"')
    for i, t in enumerate(lines):
        text(x + 16, y + 52 + i * 22, t, 13, BAY, 700)


panel(40, 222, 360, 194, "KONG が行うこと", ["JWT 検証（issuer・audience・scope）", "OBO（T0 → T1 → T2。Entra の On-Behalf-Of）", "IPO の業務認可（groups claim の ACL）", "A2A Proxy / MCP Proxy（REST → MCP 変換）", "LLM の保護（PII のマスク・Citadel）と回数制限", "相関 ID・OpenTelemetry"])
panel(40, 434, 360, 150, "ローカルの構成", ["1 つの Docker ネットワークで動く", "公開: edge · Kong · Grafana（ポートは .env）", "コンテナー間は http（kong-dp:8000）", "Catalog: ラベルと名前を分けて共有"])

# ---- 下段: Konnect、Redis、可観測性 ----
YI = 786
node(40, YI, 310, NH, "Konnect AI Gateway", "Control Plane。kongctl で宣言を apply", "focal")
node(380, YI, 150, NH, "Redis", "回数制限のカウンター", "app")
node(570, YI, 190, NH, "OTel Collector", "Kong と各サービスから OTLP", "app")
node(800, YI, 250, NH, "Tempo ・ Loki", "トレース ・ ログ", "app")
node(1090, YI, 190, NH, "Grafana", "可視化（トレースとログ）", "app")
line([(350, YI + 36), (570, YI + 36)], "sub", marker=False)
line([(190, YI), (190, 770), (560, 770), (560, 697)], "sub");   label(300, 764, "設定の同期（Data Plane ← Control Plane）", "middle")
line([(455, YI), (455, 774), (590, 774), (590, 697)], "sub", marker=False)
line([(760, YI + 36), (800, YI + 36)], "main");                  line([(1050, YI + 36), (1090, YI + 36)], "main")
label(780, YI - 8, "OTLP", "middle", BAY, 11)

# ---- 凡例 ----
y0 = 888
add(f'<line x1="40" y1="{y0}" x2="{W - 40}" y2="{y0}" stroke="{G700}" stroke-width="0.8"/>')
add(f'<path d="M40 {y0 + 34} L96 {y0 + 34}" stroke="{LIME}" stroke-opacity="0.85" stroke-width="2" stroke-dasharray="7 5"/>')
text(108, y0 + 39, "業務リクエスト・データの流れ", 13, BAY, 700)
add(f'<path d="M340 {y0 + 34} L396 {y0 + 34}" stroke="{G500}" stroke-width="1.6" stroke-dasharray="2 5" stroke-linecap="round"/>')
text(408, y0 + 39, "認証・発見・設定（Kong の業務通信ではない）", 13, BAY, 700)
add(f'<circle cx="752" cy="{y0 + 34}" r="12" fill="{LIME}"/>')
text(752, y0 + 38.5, "1", 13, NAVY, 800, "middle")
text(772, y0 + 39, "処理の順序（番号順にたどる）", 13, BAY, 700)
add(f'<rect x="1020" y="{y0 + 20}" width="34" height="28" rx="9" fill="{G800}" stroke="{LIME}" stroke-width="1.5"/>')
text(1066, y0 + 39, "AI ノード（LLM を呼ぶ。Kong 経由）", 13, BAY, 700)
text(40, y0 + 70, "T0: ブラウザが取得。宛先（aud）= Agent X の API、scope = agent-x.invoke。Kong が検証し、OBO で T1 に交換する（元の Authorization は残し、T1 は X-Exchanged-Token で渡す）", 12, G500, 700)
text(40, y0 + 90, "T1: Kong が T0 を OBO で交換。aud = ドメイン Agent の API、scope = weather.read など。agent-x が Kong の /agents/* を呼ぶときに使い、Kong とドメイン Agent が検証する", 12, G500, 700)
text(40, y0 + 110, "T2: Kong が T1 を OBO で交換。aud = 各 MCP の API、scope = weather-data.read など。ドメイン Agent は検証せず、MCP（Kong の /mcp/*）を呼ぶときに使う", 12, G500, 700)
text(40, y0 + 130, "LLM 用 token: Agent が、専用の Entra アプリ（クライアント資格情報、アプリロール llm.invoke）で取得し、Kong の /llm を呼ぶ ／ SPAT: Konnect の Catalog を読むトークン", 12, G500, 700)
add('</svg>')
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'architecture.svg'), 'w', encoding='utf-8').write('\n'.join(o) + '\n')
print("written")
