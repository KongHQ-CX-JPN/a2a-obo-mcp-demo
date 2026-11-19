const cfg = window.APP_CONFIG;
const $ = (s) => document.querySelector(s);
const el = {
  form: $("#chat-form"), prompt: $("#prompt"), messages: $("#messages"), send: $("#send-button"),
  authGate: $("#auth-gate"), workspace: $("#workspace"), badge: $("#session-badge"), label: $("#session-label"),
  login: $("#login-button"), logout: $("#logout-button"), switchUser: $("#switch-button"),
  ver: $("#a2a-version-button"), claimsBtn: $("#claims-button"), claims: $("#claims"),
};

// ブラウザが見る Kong のオリジン。edge が Kong へ中継するので、通常は SPA と同じオリジン
const baseUrl = () => (cfg.publicBaseUrl || location.origin).replace(/\/$/, "");
// token の audience の表示名（空の ID は除く）
const appNames = {};
for (const [key, name] of [["spa", "ブラウザ(SPA)"], ["agentX", "Agent X API"], ["adapter", "ドメインAgent API"], ["mcp", "MCP API"], ["llm", "LLM API"], ["notify", "通知 API"]]) {
  if (cfg.appIds?.[key]) appNames[cfg.appIds[key]] = name;
}

const msal = new window.msal.PublicClientApplication({
  auth: {
    clientId: cfg.clientId,
    authority: `https://login.microsoftonline.com/${cfg.tenantId}`,
    redirectUri: `${location.origin}/`,
    postLogoutRedirectUri: `${location.origin}/`,
  },
  cache: { cacheLocation: "sessionStorage" },
});
const scopes = [cfg.agentXScope];
let account = null;

// A2Aのバージョン（0.3 / 1.0）。リクエストの形式（message/send か SendMessage）を切り替える
const getVer = () => { try { return localStorage.getItem("a2a-version") === "0.3" ? "0.3" : "1.0"; } catch { return "1.0"; } };
const setVer = (v) => { try { localStorage.setItem("a2a-version", v); } catch { /* 何もしない */ } renderVer(); };
function renderVer() { el.ver.textContent = `A2A: v${getVer()}`; el.ver.classList.toggle("is-on", getVer() === "0.3"); }

function decode(jwt) {
  const p = jwt.split(".")[1];
  return JSON.parse(decodeURIComponent(escape(atob(p.replace(/-/g, "+").replace(/_/g, "/")))));
}

async function summarize(jwt) {
  const claims = decode(jwt);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(jwt));
  const fingerprint = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 8);
  return { fingerprint, claims };
}

async function getToken(tokenScopes = scopes) {
  try {
    return (await msal.acquireTokenSilent({ scopes: tokenScopes, account })).accessToken;
  } catch (e) {
    // 同意不足・Conditional Accessなど対話が必要な場合は、ここで再認証する
    await msal.acquireTokenRedirect({ scopes: tokenScopes, account });
    throw new Error("再認証へ移動します");
  }
}

function renderSession() {
  el.badge.classList.remove("is-checking");
  if (account) {
    el.badge.classList.remove("is-anonymous");
    el.label.textContent = account.username || account.name;
    el.authGate.hidden = true;
    el.workspace.hidden = false;
  } else {
    el.badge.classList.add("is-anonymous");
    el.label.textContent = "Sign in required";
    el.authGate.hidden = false;
    el.workspace.hidden = true;
  }
}

function addMessage(role, content, state = "") {
  const article = document.createElement("article");
  article.className = `message ${role}-message ${state}`.trim();
  const avatar = Object.assign(document.createElement("div"), { className: "avatar" });
  avatar.setAttribute("aria-hidden", "true");
  avatar.textContent = role === "user" ? "YOU" : state === "error-message" ? "!" : "AI";
  const body = document.createElement("div");
  const label = Object.assign(document.createElement("p"), { className: "message-label" });
  label.textContent = role === "user" ? "You" : state === "error-message" ? "Error" : "Agent X";
  const text = document.createElement("p");
  text.textContent = content;
  body.append(label, text);
  article.append(avatar, body);
  el.messages.append(article);
  el.messages.scrollTop = el.messages.scrollHeight;
  return article;
}

// ---- A2A の呼び出しと、応答の読み替え ----

const partText = (parts) => (parts || []).map((p) => p.text ?? "").join("");

// A2A の Message / Task の応答 (v1.0: result = {message} / {task}。v0.3: result が Message / Task そのもの) から、本文と metadata を読む
function readA2aResult(result) {
  const message = result.message || (result.kind === "message" ? result : null);
  const task = result.task || (result.kind === "task" ? result : null);
  if (message) return { text: partText(message.parts), metadata: message.metadata || {} };
  if (task) {
    const art = (task.artifacts || []).map((a) => partText(a.parts)).join("");
    return { text: art || partText(task.status?.message?.parts), metadata: task.metadata || {} };
  }
  return { text: "", metadata: {} };
}

// Agent X の結果 (ok / denied / unauthorized / timeout / error) を、画面向けの ok / denied / error に揃える
function mapAgent(a) {
  const status = a.status || "error";
  const reason = a.reason || "";
  const out = { id: a.agent || a.id, name: a.name || a.agent || a.id, elapsed_ms: a.elapsed_ms, a2a_version: a.a2a_version,
    card_url: a.card_url, url_source: a.url_source };
  if (a.response_body) out.response_body = String(a.response_body).slice(0, 500);  // 200以外のときの本文（Kongのrequest-terminationの503など）
  if (status === "ok") return { ...out, status: "ok", http_status: 200, detail: a.text || "", token_trace: a.token_trace, adapter_timing: a.adapter_timing };
  if (status === "denied") {
    const m = reason.match(/\(([A-Z_]+)\)/);
    return { ...out, status: "denied", http_status: 403, reason: m ? m[1] : "ACCESS_DENIED", detail: reason };
  }
  if (status === "unauthorized") return { ...out, status: "error", http_status: 401, reason: "UNAUTHORIZED", detail: reason };
  return { ...out, status: "error", http_status: a.http_status, reason: status === "error" ? "ERROR" : status.toUpperCase(), detail: reason };
}

function a2aBody(question, version) {
  const id = crypto.randomUUID();
  if (version === "0.3") {
    return { jsonrpc: "2.0", id, method: "message/send", params: { message: {
      kind: "message", messageId: crypto.randomUUID(), role: "user", parts: [{ kind: "text", text: question }] } } };
  }
  return { jsonrpc: "2.0", id, method: "SendMessage", params: { message: {
    messageId: crypto.randomUUID(), role: "ROLE_USER", parts: [{ text: question }] } } };
}

function statusLabel(a) {
  if (a.status === "ok") return "OK";
  if (a.status === "denied") return a.reason || "DENIED";
  return a.reason || "ERROR";
}

function renderResult(payload, meta) {
  const wrap = Object.assign(document.createElement("div"), { className: "result" });
  const answer = Object.assign(document.createElement("div"), { className: "answer" });
  answer.textContent = payload.answer || "";
  const agents = Object.assign(document.createElement("div"), { className: "agents" });
  for (const a of payload.agents || []) {
    const card = Object.assign(document.createElement("div"), { className: `agent-card ${a.status === "denied" ? "is-denied" : ""}` });
    const h = document.createElement("h3");
    const name = document.createElement("span");
    name.textContent = a.name || a.id;
    const st = Object.assign(document.createElement("span"), { className: `status ${a.status}` });
    st.textContent = `${statusLabel(a)}${a.http_status ? ` · ${a.http_status}` : ""}`;
    h.append(name, st);
    const p = document.createElement("p");
    p.textContent = a.detail || "";
    card.append(h, p);
    if (a.response_body) {  // Agentの応答が200以外のときの本文（Kongのrequest-terminationの503など）
      const d = document.createElement("details");
      d.open = true;
      const sm = document.createElement("summary");
      sm.textContent = `レスポンスボディ（HTTP ${a.http_status ?? "-"}）`;
      const pre = document.createElement("pre");
      pre.className = "response-body";
      pre.textContent = a.response_body;
      d.append(sm, pre);
      card.append(d);
    }
    if (a.card_url) {  // AgentCardから読んだ接続先（v0.3ではKongが書き換えたURL）
      const u = Object.assign(document.createElement("p"), { className: "card-url" });
      u.textContent = `A2A v${a.a2a_version} · AgentCardのURL: ${a.card_url}`;
      card.append(u);
    }
    agents.append(card);
  }
  const trace = Object.assign(document.createElement("div"), { className: "trace" });
  const add = (k, v) => { const s = document.createElement("span"); const b = document.createElement("b"); b.textContent = `${k} `; s.append(b, document.createTextNode(v)); trace.append(s); };
  add("http", String(meta.status));
  add("correlation-id", meta.correlationId || "-");
  add("a2a", `v${meta.version}`);
  add("elapsed", `${meta.elapsed}ms`);
  wrap.append(answer, agents, trace);
  el.messages.append(wrap);
  el.messages.scrollTop = el.messages.scrollHeight;
}

// トークン交換の可視化: T0（ブラウザ。Kongが検証）→ T1（KongがOBOで交換。Agent Xが検証せず Kong へ渡す。ドメインAgentが検証）→ T2（KongがOBOで交換。ドメインAgentがMCPへ渡す。Agentごと）。
// claimは生の値で表示する。表示するのはclaimとFingerprint（トークンのSHA-256の先頭8文字）だけで、token本体（署名を含む文字列）は扱わない
function renderTokenTrace(payload, sentT0) {
  const tt = payload.token_trace;
  const cols = [{ label: "T0", sub: "ブラウザ → Kong（OBO）", s: sentT0 }];
  if (tt?.t1) cols.push({ label: "T1", sub: "KongがOBO → Agent X → Kong → ドメインAgent", s: tt.t1 });
  for (const a of payload.agents || []) {
    const t2 = a.token_trace?.t2;
    if (t2) cols.push({ label: `T2 ${a.id}`, sub: "KongがOBO → ドメインAgent → Kong → MCP", s: t2, agent: a });
  }
  if (cols.length < 2) return; // 交換の情報が無い場合は表示しない

  const cl = (c) => c.s.claims || {};
  const time = (v) => (v == null ? "-" : `${v}  (${new Date(v * 1000).toLocaleTimeString()})`);
  const str = (v) => (v == null ? "-" : Array.isArray(v) ? (v.length ? v.join("\n") : "(空)") : String(v));
  // [行名, 値の取り出し, 期待: "change"=前の列から変わるはず / "same"=変わらないはず / null=比較しない, 補足(アプリ名)]
  const rows = [
    ["Fingerprint", (c) => c.s.fingerprint, "change"],
    ["iss", (c) => str(cl(c).iss), "same"],
    ["aud", (c) => str(cl(c).aud), "change", true],
    ["azp", (c) => str(cl(c).azp ?? cl(c).appid), "change", true],
    ["scp", (c) => str(cl(c).scp), "change"],
    ["tid", (c) => str(cl(c).tid), "same"],
    ["oid", (c) => str(cl(c).oid), "same"],
    ["sub", (c) => str(cl(c).sub), "change"],
    ["name", (c) => str(cl(c).name), null],
    ["preferred_username", (c) => str(cl(c).preferred_username), null],
    ["ver", (c) => str(cl(c).ver), null],
    ["iat", (c) => time(cl(c).iat), "change"],
    ["exp", (c) => time(cl(c).exp), "change"],
    ["uti / jti", (c) => str(cl(c).uti ?? cl(c).jti), "change"],
    ["groups", (c) => (cl(c).groups ? str(cl(c).groups) : "（claimなし）"), null],
  ];
  const table = document.createElement("table");
  table.className = "tokens";
  const head = table.createTHead().insertRow();
  head.append(document.createElement("th"));
  for (const c of cols) {
    const th = document.createElement("th");
    const b = document.createElement("b"); b.textContent = c.label;
    const sm = document.createElement("small"); sm.textContent = c.sub;
    th.append(b, sm); head.append(th);
  }
  const body = table.createTBody();
  for (const [name, f, expect, isApp] of rows) {
    const tr = body.insertRow();
    const th = document.createElement("th"); th.scope = "row"; th.textContent = name; tr.append(th);
    cols.forEach((c, i) => {
      const td = tr.insertCell();
      td.textContent = f(c);
      if (isApp) { // GUID の下に、どのアプリかを薄く添える（値そのものは生のまま）
        const id = f(c);
        if (appNames[id]) { const small = document.createElement("small"); small.textContent = appNames[id]; td.append(document.createElement("br"), small); }
      }
      // T0 の次の列（T1）と、T1 の次の列（T2）で比べる。変わるはずの項目が変わったら緑、変わらないはずの項目が変わったら赤
      const prev = i === 0 ? null : (c.agent ? cols[1] : cols[i - 1]);
      if (prev && expect) {
        const changed = f(c) !== f(prev);
        td.className = expect === "change" ? (changed ? "changed" : "") : (changed ? "bad" : "same");
      }
    });
  }

  const checks = document.createElement("div");
  checks.className = "trace";
  const add = (ok, text) => { const s = document.createElement("span"); s.textContent = `${ok ? "✓" : "✗"} ${text}`; s.style.color = ok ? "var(--green)" : "#ff9090"; checks.append(s); };
  // OBO は Kong が行う。ドメイン Agent は自分宛のT1を検証する (交換後のT1・T2は、検証せず、渡すだけ)
  for (const a of payload.agents || []) {
    const r = a.token_trace?.t1_received;
    if (r && tt?.t1) add(r.fingerprint === tt.t1.fingerprint, `${a.id}: ドメインAgentが検証したT1 = KongがOBOで交換してAgent Xが渡したT1（Fingerprint ${r.fingerprint}）`);
  }
  add(new Set(cols.map((c) => cl(c).oid)).size === 1, "利用者(oid)が全ての段で同じ");

  // 各トークンのclaim全体（JSON）
  const details = Object.assign(document.createElement("div"), { className: "claims-json" });
  for (const c of cols) {
    const d = document.createElement("details");
    const sm = document.createElement("summary"); sm.textContent = `${c.label} のclaim（JSON、Fingerprint ${c.s.fingerprint}）`;
    const pre = document.createElement("pre"); pre.textContent = JSON.stringify(c.s.claims ?? { opaque: true }, null, 2);
    d.append(sm, pre); details.append(d);
  }

  const wrap = Object.assign(document.createElement("div"), { className: "result" });
  const title = Object.assign(document.createElement("p"), { className: "eyebrow" });
  title.textContent = "TOKEN EXCHANGE（claimは生の値。token本体は表示しません）";
  wrap.append(title, table, checks, details);
  el.messages.append(wrap);
  el.messages.scrollTop = el.messages.scrollHeight;
}

// 遅延の可視化: ブラウザが測った全体の時間と、Agent X・ドメインAgentが測った段階ごとの時間
function renderTimings(payload, browserMs) {
  const ax = payload.timings?.agent_x ?? payload.timings;   // Agent X の応答は、timings.agent_x に内訳がある（旧形式は直下）
  if (!ax || typeof ax.total_ms !== "number") return;
  const rows = []; // [深さ, ラベル, ms, 推定か]
  rows.push([0, "ブラウザが測った全体", browserMs]);
  // OBO (T0→T1、T1→T2) は Kong が行うので、Agent X とドメイン Agent は、OBO の時間を測らない。Kong での OBO の時間は、この「推定」の行に含まれる
  rows.push([1, "ネットワーク・Kong（OBO を含む）・起動待ち（推定: 全体 − Agent X）", Math.max(browserMs - ax.total_ms, 0), true]);
  rows.push([1, "Agent X自身", ax.total_ms]);
  if (ax.discover_ms != null) rows.push([2, "Catalogで発見", ax.discover_ms]);
  if (ax.plan_ms != null) rows.push([2, "計画（LLM）", ax.plan_ms]);
  if (ax.agents_ms != null) {
    rows.push([2, "Agent呼び出し（並列。最も遅いAgentの時間）", ax.agents_ms]);
    for (const a of payload.agents || []) {
      if (a.elapsed_ms == null) continue;
      rows.push([3, `${a.name || a.id}（${a.status}）`, a.elapsed_ms]);
      const t = a.adapter_timing;
      const own = t?.domain_ms ?? t?.run_ms ?? t?.responses_ms;   // Agent 自身の処理（MCP・LLMを含む）
      if (own != null) rows.push([4, "Agentの処理（MCP・LLMを含む）", own]);
    }
  }
  if (ax.final_ms != null) rows.push([2, "統合（LLM）", ax.final_ms]);
  const wrap = Object.assign(document.createElement("div"), { className: "result" });
  const title = Object.assign(document.createElement("p"), { className: "eyebrow" });
  title.textContent = "LATENCY BREAKDOWN";
  const list = Object.assign(document.createElement("div"), { className: "timings" });
  for (const [depth, label, ms, estimated] of rows) {
    if (typeof ms !== "number" || Number.isNaN(ms)) continue;   // 値が無い行は、表示しない (NaN にしない)
    const row = Object.assign(document.createElement("div"), { className: `timing-row${estimated ? " is-estimated" : ""}` });
    row.style.paddingLeft = `${depth * 14}px`;
    const name = Object.assign(document.createElement("span"), { className: "timing-label" }); name.textContent = label;
    const bar = Object.assign(document.createElement("span"), { className: "timing-bar" });
    const fill = document.createElement("i"); fill.style.width = `${Math.min(100, (ms / browserMs) * 100)}%`; bar.append(fill);
    const val = Object.assign(document.createElement("span"), { className: "timing-ms" }); val.textContent = `${(ms / 1000).toFixed(1)}s`;
    row.append(name, bar, val); list.append(row);
  }
  wrap.append(title, list);
  el.messages.append(wrap);
  el.messages.scrollTop = el.messages.scrollHeight;
}

async function ask(question) {
  const started = performance.now();
  addMessage("user", question);
  const pending = addMessage("assistant", "Agent Xへ問い合わせ中…", "typing");
  const pendingText = pending.querySelector("div:last-child p:last-child");
  const tick = setInterval(() => {
    const sec = Math.round((performance.now() - started) / 1000);
    pendingText.textContent = `Agent Xへ問い合わせ中… ${sec}秒`;
  }, 1000);
  el.send.disabled = true;
  el.prompt.disabled = true;
  const version = getVer();
  const cid = crypto.randomUUID();
  try {
    const token = await getToken();
    const sentT0 = await summarize(token);
    const res = await fetch(`${baseUrl()}${cfg.agentXPath}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", Accept: "application/json",
        "A2A-Version": version, "X-Correlation-ID": cid },
      body: JSON.stringify(a2aBody(question, version)),
    });
    const raw = await res.text();
    let j;
    try { j = JSON.parse(raw); } catch { j = { message: raw }; }
    clearInterval(tick);
    pending.remove();
    const meta = { status: res.status, elapsed: Math.round(performance.now() - started), version,
      correlationId: res.headers.get("X-Correlation-ID") || cid };
    if (!res.ok) {
      // Kongのエラーを区別して表示する（401: トークン、403: 権限、それ以外: 依存先）
      const hint = res.status === 401 ? "トークンが無効です（Kongが拒否）" : res.status === 403 ? "権限がありません（Kongが拒否）" : res.status === 429 ? "回数制限に達しました（Kong）" : "依存先でエラーが発生しました";
      addMessage("assistant", `${hint}: HTTP ${res.status} ${j.message || j.error?.message || j.error || ""}`.trim(), "error-message");
      renderResult({ answer: "", agents: [] }, meta);
      return;
    }
    if (j.error) {  // HTTP 200 でも、JSON-RPC のエラーは失敗として扱う
      addMessage("assistant", `A2A エラー: ${j.error.message || JSON.stringify(j.error)}`, "error-message");
      renderResult({ answer: "", agents: [] }, meta);
      return;
    }
    const { text, metadata } = readA2aResult(j.result || {});
    let payload;
    try { payload = JSON.parse(text); } catch { payload = { answer: text, agents: [] }; }
    if (typeof payload !== "object" || payload === null) payload = { answer: String(text), agents: [] };
    if (payload.error) {  // Agent X 自身のエラー (Kong のガードレールの遮断、Catalog の失敗など)
      addMessage("assistant", `Agent Xがエラーを返しました: ${payload.error}`, "error-message");
      renderResult({ answer: "", agents: [] }, meta);
      return;
    }
    payload.agents = (payload.agents || []).map(mapAgent);
    payload.token_trace ??= metadata.token_trace;
    payload.timings ??= metadata.timings;
    meta.correlationId = payload.correlation_id || meta.correlationId;
    renderResult(payload, meta);
    renderTimings(payload, meta.elapsed);
    renderTokenTrace(payload, sentT0);
  } catch (e) {
    clearInterval(tick);
    pending.remove();
    // fetch の例外 (ネットワーク断、経路の504など) は、ブラウザが原因を JS に渡さない。原因を決めつけず、候補を示す
    addMessage("assistant", `${e.message || "リクエストに失敗しました"}（接続できなかった。edge・Kong が起動しているか、ネットワークを確認する。ブラウザの開発者ツールで、HTTP ステータスを確認する）`, "error-message");
  } finally {
    clearInterval(tick);
    el.send.disabled = false;
    el.prompt.disabled = false;
    el.prompt.focus();
  }
}

el.form.addEventListener("submit", (e) => {
  e.preventDefault();
  const q = el.prompt.value.trim();
  if (!q) return;
  el.prompt.value = "";
  ask(q);
});
el.prompt.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); el.form.requestSubmit(); }
});
document.querySelectorAll("[data-prompt]").forEach((b) => b.addEventListener("click", () => { el.prompt.value = b.dataset.prompt; el.prompt.focus(); }));

el.login.addEventListener("click", () => msal.loginRedirect({ scopes, prompt: "select_account" }));
el.switchUser.addEventListener("click", () => msal.loginRedirect({ scopes, prompt: "select_account" }));
el.logout.addEventListener("click", () => msal.logoutRedirect({ account }));
el.ver.addEventListener("click", () => setVer(getVer() === "1.0" ? "0.3" : "1.0"));
el.claimsBtn.addEventListener("click", async () => {
  if (!el.claims.hidden) { el.claims.hidden = true; return; }
  try {
    const c = decode(await getToken());
    // トークン自体は表示せず、検証対象のclaimだけを見せる
    el.claims.textContent = JSON.stringify({ aud: c.aud, scp: c.scp, oid: c.oid, upn: c.preferred_username, iss: c.iss, exp: new Date(c.exp * 1000).toLocaleString() }, null, 2);
    el.claims.hidden = false;
  } catch (e) { el.claims.textContent = e.message; el.claims.hidden = false; }
});

(async () => {
  renderVer();
  await msal.initialize();
  const result = await msal.handleRedirectPromise().catch((e) => { addMessage("assistant", `サインインに失敗しました: ${e.message}`, "error-message"); return null; });
  account = result?.account || msal.getAllAccounts()[0] || null;
  if (account) msal.setActiveAccount(account);
  renderSession();
})();
