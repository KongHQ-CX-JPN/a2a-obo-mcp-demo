// 長時間タスク（report Agent）の画面。ポーリング・SSE・Push 通知の 3 通りで、同じ Task を追跡する。
// ブラウザは、Kong の /agents/report へ、A2A v1.0 の JSON-RPC で直接つなぐ。
// app.js の getToken / cfg / baseUrl / $ を使う（classic script の最上位の宣言は、スクリプト間で共有される）。
//
// SSE は、ブラウザ標準の EventSource ではなく、fetch でストリームを読む。EventSource は、Authorization ヘッダー（Bearer）も POST も付けられないため。
// 要求のたびに getToken() を呼ぶ（MSAL が、T0 を、必要なときだけ更新する）。Kong は、そのたびに T0 から T1 を作り直すので、長い Task の途中で T1 が切れても続けられる。
//
// Push 通知: ブラウザは Webhook を受けられない。notify-relay（edge の /notify/）に、先に登録して通知先の URL（hookUrl）を得て、
// Task の pushNotificationConfig に載せる。通知は、agent-report → notify-relay に届き、ブラウザは、notify-relay の SSE で受け取って、
// ブラウザの Notification API でポップアップを出す（タブが開いている間だけ動く）。

const tk = {
  form: $("#task-form"), topic: $("#task-topic"), mode: $("#task-mode"), stages: $("#task-stages"), seconds: $("#task-seconds"), fail: $("#task-fail"),
  start: $("#task-start"), cancel: $("#task-cancel"), disconnect: $("#task-disconnect"), resub: $("#task-resub"), refresh: $("#task-refresh"),
  status: $("#task-status"), badge: $("#task-badge"), id: $("#task-id"), fill: $("#task-bar-fill"), message: $("#task-message"), counter: $("#task-counter"),
  cols: $("#task-columns"), log: $("#task-log"), artifact: $("#task-artifact"), notify: $("#task-notify"),
};

const TERMINAL = new Set(["completed", "failed", "canceled", "rejected"]);
const task = { id: null, mode: null, t0: 0, requests: 0, abort: null, poller: null, stages: 0, artifact: "", state: "", reg: null, notifications: [] };

// ---- A2A v1.0 の応答を、画面向けの形にする ----
const shortState = (s) => String(s || "").replace("TASK_STATE_", "").replace(/-/g, "_").toLowerCase();
const partsText = (parts) => (parts || []).map((p) => p.text ?? "").join("");

function summarizeTask(t) {
  const st = t.status || {};
  const state = shortState(st.state);
  return { id: t.id, state, message: partsText(st.message?.parts), timestamp: st.timestamp, progress: t.metadata?.progress,
    artifact_text: (t.artifacts || []).map((a) => partsText(a.parts)).join(""), terminal: TERMINAL.has(state) };
}

// SSE の 1 イベント (A2A の StreamResponse) を、画面向けの形にする
function uiEvent(result) {
  if (result.task) return { kind: "task", ...summarizeTask(result.task) };
  if (result.statusUpdate) {
    const e = result.statusUpdate, state = shortState(e.status?.state);
    return { kind: "status", state, message: partsText(e.status?.message?.parts), progress: e.metadata?.progress, terminal: TERMINAL.has(state) };
  }
  if (result.artifactUpdate) {
    const e = result.artifactUpdate;
    return { kind: "artifact", append: !!e.append, text: partsText(e.artifact?.parts), last_chunk: !!e.lastChunk };
  }
  return null;
}

// SSE の 1 ブロック（空行で区切られる）を、{ event, data, comment } にする。":" で始まる行は、コメント（ping）
function parseSseBlock(block) {
  let event = "message"; const data = []; let comment = null;
  for (const line of block.split("\n")) {
    if (line.startsWith(":")) comment = line.slice(1).trim();
    else if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  return { event, data: data.length ? data.join("\n") : null, comment };
}

async function* readSse(res, signal) {
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) { yield parseSseBlock(buf.slice(0, i)); buf = buf.slice(i + 2); }
    }
  } finally {
    if (signal?.aborted) await reader.cancel().catch(() => {});
  }
}

const secs = () => ((performance.now() - task.t0) / 1000).toFixed(1).padStart(5);

function logLine(text, cls = "") {
  const li = document.createElement("li");
  li.textContent = `+${secs()}s  ${text}`;
  if (cls) li.className = cls;
  tk.log.append(li);
  tk.log.scrollTop = tk.log.scrollHeight;
}

function setBusy(running) {
  tk.cancel.disabled = !task.id || !running;
  tk.refresh.disabled = !task.id;
  tk.resub.disabled = !task.id || !running || task.mode !== "stream";
  tk.disconnect.disabled = !task.abort;
  tk.start.disabled = running && !!task.abort;
}

function render(t) {
  if (!t) return;
  if (t.state) {
    task.state = t.state;
    tk.badge.textContent = t.state;
    tk.badge.className = `status ${t.state}`;
  }
  if (t.message) tk.message.textContent = t.message;
  if (t.progress?.stages) {
    task.stages = t.progress.stages;
    tk.fill.style.width = `${Math.round(((t.progress.stage - (TERMINAL.has(t.state) ? 0 : 1)) / t.progress.stages) * 100)}%`;
  }
  if (t.state === "completed") tk.fill.style.width = "100%";
  if (typeof t.artifact_text === "string") { task.artifact = t.artifact_text; tk.artifact.textContent = task.artifact; }
  tk.counter.textContent = `HTTP リクエスト: ${task.requests} 回（開始・照会・購読・取消の合計。Kong の回数制限の対象）`;
}

// ---- A2A の JSON-RPC 呼び出し（Kong の /agents/report へ、ドメイン Agent API 宛の token (report.read) を Bearer で送る） ----
// report は、Agent X を通らないため、Kong は OBO をせず、ドメイン Agent API 宛の token を検証するだけにしている。
async function rpc(method, params, { stream = false } = {}) {
  const token = await getToken([cfg.reportScope]);
  task.requests += 1;
  return fetch(`${baseUrl()}${cfg.reportPath}`, {
    method: "POST", signal: task.abort?.signal,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", Accept: stream ? "text/event-stream" : "application/json",
      "A2A-Version": "1.0", "X-Correlation-ID": crypto.randomUUID() },
    body: JSON.stringify({ jsonrpc: "2.0", id: crypto.randomUUID(), method, params }),
  });
}

const RPC_HINTS = { "-32001": "（Task がない、または、他の利用者の Task）", "-32002": "（取り消せない状態）", "-32602": "（パラメーターが不正）" };

// 応答の本文が JSON-RPC のエラーなら、例外にする。HTTP エラー（Kong の拒否など）も同様
async function result(res) {
  const raw = await res.text();
  let j; try { j = JSON.parse(raw); } catch { j = { message: raw }; }
  if (!res.ok) {
    const hint = res.status === 401 ? "（トークンが無効）" : res.status === 403 ? "（権限がない）" : res.status === 429 ? "（回数制限。ポーリング間隔を延ばす）" : res.status === 503 ? "（Agent が停止されている）" : "";
    throw Object.assign(new Error(`HTTP ${res.status} ${j.message || j.error?.message || (typeof j.error === "string" ? j.error : "")} ${hint}`.trim()), { status: res.status });
  }
  if (j.error) {
    const msg = String(j.error.message || "");
    throw Object.assign(new Error(`A2A エラー ${j.error.code ?? ""} ${msg.slice(0, 200)} ${RPC_HINTS[String(j.error.code)] || ""}`.trim()), { status: msg.includes("LIMIT_EXCEEDED") ? 429 : 502 });
  }
  return j.result || {};
}

function stopPolling() { clearInterval(task.poller); task.poller = null; }

// ---- ポーリング: 状態を、数秒おきに照会する（照会のたびに 1 リクエスト） ----
function startPolling(everyMs = 2000) {
  stopPolling();
  task.poller = setInterval(async () => {
    try {
      const t = summarizeTask(await result(await rpc("GetTask", { id: task.id })));
      logLine(`GetTask → ${t.state}${t.progress ? ` (段階 ${t.progress.stage}/${t.progress.stages})` : ""}`);
      render(t);
      if (t.terminal) { stopPolling(); setBusy(false); logLine(`完了: ${t.state}`, t.state === "completed" ? "" : "is-bad"); }
    } catch (e) { logLine(`照会に失敗: ${e.message}`, "is-bad"); stopPolling(); setBusy(false); }
  }, everyMs);
}

// ---- SSE（A2A）: 進捗と部分成果物を、逐次受信する ----
async function consume(res) {
  let terminal = false;
  const ctrl = task.abort;
  try {
    for await (const b of readSse(res, ctrl.signal)) {
      if (b.comment !== null && b.data === null) { logLine(`ping (${b.comment})`, "is-ping"); continue; }   // 15 秒ごとの ping。無通信タイムアウトを防ぐ
      if (b.data === null) continue;
      let j; try { j = JSON.parse(b.data); } catch { continue; }
      if (j.error) { logLine(`SSE のエラー: ${String(j.error.message || "").slice(0, 200)}`, "is-bad"); continue; }
      const d = uiEvent(j.result || {});
      if (!d) continue;
      if (d.kind === "task") { task.id = d.id; tk.id.textContent = `Task ${d.id}`; logLine(`Task 受付 (${d.state})`); render(d); }
      else if (d.kind === "status") {
        logLine(`状態 ${d.state}${d.message ? ` — ${d.message}` : ""}`);   // 到着の時刻は、行頭の +秒（開始からの経過）
        render({ state: d.state, message: d.message, progress: d.progress });
      } else if (d.kind === "artifact") {
        task.artifact = d.append ? task.artifact + d.text : d.text;
        tk.artifact.textContent = task.artifact;
        logLine(`成果物 ${d.append ? "追記" : "開始"} (${d.text.length} 文字)`);
      }
      terminal = terminal || !!d.terminal;
      setBusy(true);
    }
    // ストリームが閉じた。終端状態が来ていなければ、完了前の切断
    logLine(terminal ? "SSE の終了（終端状態に到達）" : "SSE が、完了前に終了した（予期しない切断）。照会・再購読で、最新の状態を取る", terminal ? "" : "is-warn");
  } catch (e) {
    if (e.name === "AbortError") logLine("接続を切った（Task は、止まらない）", "is-warn");
    else logLine(`SSE が切れた: ${e.message}。照会・再購読で、最新の状態を取る`, "is-warn");
  } finally {
    task.abort = null;
    setBusy(!(terminal || TERMINAL.has(task.state)));
  }
}

async function openStream(method, params) {
  task.abort = new AbortController();
  setBusy(true);
  const res = await rpc(method, params, { stream: true });
  if (!(res.headers.get("content-type") || "").startsWith("text/event-stream")) {   // SSE の開始前のエラー（JSON）
    task.abort = null;
    await result(res);
    throw new Error("SSE ではない応答");
  }
  return consume(res);
}

// ---- Push 通知: notify-relay の登録・SSE・ポップアップ ----
async function notifyApi(method, path, signal) {
  const token = await getToken();
  return fetch(`${baseUrl()}${cfg.notifyPath}${path}`, {
    method, signal, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", Accept: path.endsWith("/events") ? "text/event-stream" : "application/json" },
    body: method === "POST" ? "{}" : undefined,
  });
}

function renderNotifications() {
  tk.notify.replaceChildren();
  for (const i of task.notifications) {
    const li = document.createElement("li");
    li.textContent = `#${i.seq ?? "-"}  ${i.kind || "通知"}${i.state ? ` → ${i.state}` : ""}${i.late ? "（順序が逆転。状態は更新しない）" : ""}`;
    if (i.late) li.className = "is-warn";
    tk.notify.append(li);
  }
}

// notify-relay の 1 イベントを、通知の履歴に加える。{seq, kind, state, late} の形（relay が保存した項目）と、
// A2A の StreamResponse そのもの（statusUpdate / task / artifactUpdate）のどちらでも読む
function acceptNotification(d) {
  if (!d || typeof d !== "object") return;
  let item = d.item || d;
  if (!item.kind && (item.statusUpdate || item.task || item.artifactUpdate)) {
    const ev = uiEvent(item);
    item = { kind: ev?.kind || "通知", state: ev?.state || "" };
  }
  if (item.seq != null && task.notifications.some((n) => n.seq === item.seq && n.kind === item.kind)) return;   // 重複
  task.notifications.push({ seq: item.seq, kind: item.kind, state: item.state, late: !!item.late });
  renderNotifications();
  const state = d.state || item.state;
  if (state && !item.late) {
    tk.badge.textContent = `${state}（通知）`; tk.badge.className = `status ${state}`; task.state = state;
    if (TERMINAL.has(state)) onPushTerminal(state);
  }
}

function onPushTerminal(state) {
  logLine(`Webhook で、完了の通知を受信: ${state}（通知 ${task.notifications.length} 件）`, state === "completed" ? "" : "is-bad");
  popup(state);
  task.abort?.abort();
  stopPolling(); setBusy(false);
}

function popup(state) {
  if (!("Notification" in window) || Notification.permission !== "granted") {
    logLine("ブラウザの通知が許可されていないため、ポップアップは出さない", "is-warn");
    return;
  }
  const ok = state === "completed";
  new Notification(ok ? "Task が完了しました" : `Task が ${state} で終了しました`, {
    body: `${tk.topic.value.trim().slice(0, 80)}（${task.id ?? ""}）`, tag: `a2a-task-${task.id ?? ""}`,
  });
}

async function ensureNotifyPermission() {
  if (!("Notification" in window)) { logLine("このブラウザは、通知（Notification API）に対応していない", "is-warn"); return; }
  if (Notification.permission === "default") {
    const p = await Notification.requestPermission();   // 開始ボタンの操作の中で呼ぶ（許可の要求は、利用者の操作が必要）
    logLine(`ブラウザの通知の許可: ${p}`, p === "granted" ? "" : "is-warn");
  } else if (Notification.permission === "denied") {
    logLine("ブラウザの通知が拒否されている。ポップアップは出ない（ブラウザの設定で、このサイトの通知を許可する）", "is-warn");
  }
}

async function watchNotifications() {
  task.abort = new AbortController();
  setBusy(true);
  try {
    const res = await notifyApi("GET", `/registrations/${task.reg.registrationId}/events`, task.abort.signal);
    if (!res.ok || !(res.headers.get("content-type") || "").startsWith("text/event-stream")) throw new Error(`HTTP ${res.status}`);
    logLine("notify-relay の SSE に接続した。Webhook の通知を待つ");
    for await (const b of readSse(res, task.abort.signal)) {
      if (b.data === null) continue;
      let d; try { d = JSON.parse(b.data); } catch { continue; }
      acceptNotification(d);
    }
    if (!TERMINAL.has(task.state)) logLine("notify-relay の SSE が、完了前に閉じた。照会で、通知の履歴を取る", "is-warn");
  } catch (e) {
    if (e.name === "AbortError") { if (!TERMINAL.has(task.state)) logLine("接続を切った（通知は、notify-relay が保存している。Task は止まらない）", "is-warn"); }
    else { logLine(`notify-relay の SSE に失敗: ${e.message}。通知の履歴を、定期的に取得する`, "is-warn"); startNotificationPolling(); }
  } finally {
    task.abort = null;
    setBusy(!TERMINAL.has(task.state));
  }
}

// SSE に失敗したときの代わり: notify-relay の通知の履歴を、数秒おきに取得する（Task は照会しない）
function startNotificationPolling(everyMs = 2000) {
  stopPolling();
  task.poller = setInterval(async () => {
    try {
      const v = await (await notifyApi("GET", `/registrations/${task.reg.registrationId}`)).json();
      for (const i of v.items || []) acceptNotification({ item: i });
      if (v.state && TERMINAL.has(v.state) && !TERMINAL.has(task.state)) acceptNotification({ state: v.state, item: { kind: "status", state: v.state } });
    } catch (e) { logLine(`通知の取得に失敗: ${e.message}`, "is-bad"); }
  }, everyMs);
}

// ---- 操作 ----
function reset(mode) {
  stopPolling(); task.abort?.abort();
  Object.assign(task, { id: null, mode, t0: performance.now(), requests: 0, abort: null, artifact: "", state: "", reg: null, notifications: [] });
  tk.status.hidden = false; tk.cols.hidden = false;
  tk.log.replaceChildren(); tk.notify.replaceChildren(); tk.artifact.textContent = ""; tk.message.textContent = ""; tk.id.textContent = "";
  tk.badge.textContent = "-"; tk.badge.className = "status"; tk.fill.style.width = "0%";
}

tk.form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const mode = tk.mode.value;
  reset(mode);
  const demo = { stages: Number(tk.stages.value || 6), stage_seconds: Number(tk.seconds.value || 5) };
  if (tk.fail.value) demo.fail_at = Number(tk.fail.value);
  // messageId: 再試行しても、同じ Task になる（ドメイン Agent が、同じ messageId に同じ Task を返す）
  const message = { messageId: crypto.randomUUID(), role: "ROLE_USER", parts: [{ text: tk.topic.value.trim() }], metadata: { demo } };
  logLine(`開始 (${mode})`);
  try {
    if (mode === "stream") { await openStream("SendStreamingMessage", { message, configuration: {} }); return; }
    const configuration = { returnImmediately: true };
    if (mode === "push") {
      await ensureNotifyPermission();
      // Task を開始する前に、通知先を登録する（通知が、登録より先に届かないように）。秘密は載せない。認証は、送信元のサービス token
      task.reg = await (async () => {
        const res = await notifyApi("POST", "/registrations");
        if (!res.ok) throw new Error(`通知先の登録に失敗: HTTP ${res.status}`);
        return res.json();
      })();
      logLine("notify-relay に、通知先を登録した");
      configuration.taskPushNotificationConfig = { url: task.reg.hookUrl };
    }
    const res = await result(await rpc("SendMessage", { message, configuration }));
    if (!res.task) throw new Error("Task が返らなかった");
    const t = summarizeTask(res.task);
    task.id = t.id; tk.id.textContent = `Task ${task.id}`;
    logLine(`Task ID を受け取った (${t.state})。処理の完了を、待たずに返った`);
    render(t); setBusy(true);
    if (mode === "poll") startPolling();
    else { logLine("画面は、Task を照会しない。Webhook の通知が、notify-relay に届くのを待つ"); watchNotifications(); }
  } catch (err) { logLine(`開始に失敗: ${err.message}`, "is-bad"); setBusy(false); }
});

tk.cancel.addEventListener("click", async () => {
  try {
    const t = summarizeTask(await result(await rpc("CancelTask", { id: task.id })));
    logLine(`取消 → ${t.state}`, "is-warn"); render(t); stopPolling(); setBusy(false);
  } catch (e) { logLine(`取消に失敗: ${e.message}`, "is-bad"); }
});

tk.disconnect.addEventListener("click", () => { task.abort?.abort(); });

tk.refresh.addEventListener("click", async () => {
  try {
    const t = summarizeTask(await result(await rpc("GetTask", { id: task.id })));
    logLine(`GetTask → ${t.state}`); render(t);
    setBusy(!t.terminal);
  } catch (e) { logLine(`照会に失敗: ${e.message}`, "is-bad"); }
});

tk.resub.addEventListener("click", async () => {
  try {
    const t = summarizeTask(await result(await rpc("GetTask", { id: task.id })));   // 再購読の前に、最新の状態を取る（欠落したイベントが、すべて再送されるとは限らない）
    logLine(`GetTask → ${t.state}（再購読の前に、最新の状態を取得）`); render(t);
    if (t.terminal) { setBusy(false); return; }
    logLine("SubscribeToTask で再購読");
    await openStream("SubscribeToTask", { id: task.id });
  } catch (e) { logLine(`再購読に失敗: ${e.message}`, "is-bad"); }
});
