const API = "http://127.0.0.1:53388/api/cmd";

async function post(body) {
  const headers = { "Content-Type": "application/json" };
  if (body.cmd.startsWith("review_")) headers["X-Shiyin-Review"] = "1";
  const r = await fetch(API, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(5000),
  });
  return await r.json();
}

/* ---------- 后台常驻轮询 ----------
   放在这里而不是页面里：页面被切到后台会被 Chrome 降频，轮询就停了。
   空闲时等待拾音的任务，一入队就收到，同时定期更新字幕。 */
let started = false;
let lastText = "";
let lastSeq = -1;
let lastListening = null;
let lastPicking = "";
let lastRules = "";
let lastStatsKey = "";
let nextReviewSample = 0;
let nextLiveStats = 0;
let nextLinkStates = 0;
const isControlTab = (tab) => /^https:\/\/buyin\.jinritemai\.com\/dashboard\/live\/control(?:[/?#]|$)/.test(tab.url || "");
const isQianchuanTab = (tab) => (tab.url || "").startsWith("https://qianchuan.jinritemai.com/");
const paidBindingKey = "shiyinQianchuanReport";
const pageTabUrls = ["*://*.jinritemai.com/*", "*://*.douyin.com/*", "file:///*"];
const isMockTab = tab => /^file:.*\/douyin_mock\.html(?:[?#]|$)/.test(tab.url || "");
const isActionTab = tab => !isQianchuanTab(tab) &&
  !/permission-management|\/login|signin|chrome:\/\//i.test(tab.url || "");
const pendingActions = [];
let dispatching = false;

async function withTimeout(promise, milliseconds) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("页面响应超时")), milliseconds);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function actionTab(item) {
  let tabs = (await chrome.tabs.query({ url: pageTabUrls })).filter(isActionTab);
  if (Number.isInteger(item.tab_id)) return tabs.find(tab => tab.id === item.tab_id);
  if (item.action?.url_contains) {
    tabs = tabs.filter(tab => (tab.url || "").includes(item.action.url_contains));
  } else {
    const controls = tabs.filter(isControlTab);
    if (controls.length) tabs = controls;
    else if (item.action?.bound_link || tabs.some(isMockTab)) tabs = tabs.filter(isMockTab);
  }
  if (tabs.length <= 1) return tabs[0];
  const [focused] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return focused && tabs.find(tab => tab.id === focused.id);
}

async function dispatchAction(item) {
  const expires = item.expires_at ? item.expires_at * 1000 : Date.now() + 15000;
  const deadline = Math.min(expires, Date.now() + 5200);
  let reason = "找不到明确的抖音中控台，请打开目标页面";
  while (Date.now() < deadline) {
    const tab = await withTimeout(actionTab(item), 1500).catch(() => null);
    if (tab) {
      const ready = await withTimeout(chrome.tabs.sendMessage(tab.id, { type: "exec_ready" }), 1200).catch(() => null);
      if (ready?.ok) {
        try {
          if (Date.now() >= expires) break;
          const executionDeadline = Date.now() + 45000;
          const result = await withTimeout(
            chrome.tabs.sendMessage(tab.id, { type: "exec", item: { ...item, executionDeadline } }),
            46000,
          );
          if (result?.retry) {
            reason = result.result;
          } else if (result && typeof result.result === "string") {
            return result;
          } else {
            return { ok: false, result: "点击状态未知，请核对页面后再重试" };
          }
        } catch {
          return { ok: false, result: "页面未返回执行结果，队列已恢复。请核对页面后再重试" };
        }
      } else {
        reason = ready?.result || "中控台插件未就绪，请重新加载扩展并刷新页面";
      }
    }
    await new Promise(resolve => setTimeout(resolve, 350));
  }
  return { ok: false, result: Date.now() >= expires ? "动作排队超时，已取消：" + reason : reason };
}

async function drainActions() {
  if (dispatching) return;
  dispatching = true;
  try {
    while (pendingActions.length) {
      const item = pendingActions.shift();
      const result = await dispatchAction(item).catch(() => ({ ok: false, result: "无法连接目标标签页" }));
      await post({ cmd: "action_result", name: item.name, phrase: item.phrase,
        started_at: item.started_at, ...result }).catch(() => {});
    }
  } finally {
    dispatching = false;
  }
}

async function recordQianchuan(id, reading) {
  if (!reading?.scope || !Object.keys(reading.metrics || {}).length) {
    return { ok: false, error: "没有识别到千川指标，请打开对应直播计划的报表详情。" };
  }
  return await post({ cmd: "review_qianchuan", id, scope: reading.scope, metrics: reading.metrics });
}

async function sampleQianchuan(sessionId) {
  const stored = await chrome.storage.session.get(paidBindingKey);
  const binding = stored[paidBindingKey];
  if (!binding || (sessionId && binding.id !== sessionId)) return;
  if (!sessionId) {
    const status = await post({ cmd: "review_status" });
    if (status.active?.id !== binding.id) return;
  }
  const tab = await chrome.tabs.get(binding.tabId).catch(() => null);
  if (!tab || !isQianchuanTab(tab)) return;
  const reading = await chrome.tabs.sendMessage(tab.id, { type: "qianchuan_read" }).catch(() => null);
  let result;
  if (reading?.scope && reading.scope !== binding.scope) {
    result = { ok: false, error: "千川报表或筛选范围已变化，采集暂停。请回到原报表。" };
  } else {
    result = await recordQianchuan(binding.id, reading);
  }
  const text = result.ok ? "已关联。最近采样 " + new Date().toLocaleTimeString("zh-CN") : result.error;
  await chrome.tabs.sendMessage(tab.id, { type: "qianchuan_notice", text }).catch(() => {});
}

async function sampleReview(tabs) {
  const controls = tabs.filter(isControlTab);
  if (!controls.length) return;
  const status = await post({ cmd: "review_status" });
  if (!status.ok) return;
  for (const tab of controls) {
    chrome.tabs.sendMessage(tab.id, { type: "review_state", active: status.active }).catch(() => {});
  }
  if (status.active) {
    const tab = controls.find(t => t.active) || controls[0];
    const metrics = await chrome.tabs.sendMessage(tab.id, { type: "review_sample" });
    if (metrics && Object.keys(metrics).length) {
      await post({ cmd: "review_metrics", id: status.active.id, metrics, source: "page" });
    }
  }
}

async function loop() {
  for (;;) {
    let delay = 800;
    try {
      const d = await post({ cmd: "next_action", dequeue: !dispatching, wait_for_action: !dispatching });
      if (d) {
        delay = d.waited ? 0 : 240;
        if (d.action) {
          pendingActions.push(d.action);
          drainActions();
        }
        const tabs = (await chrome.tabs.query({
          url: pageTabUrls,
        })).filter(tab => !isQianchuanTab(tab));
        if (Date.now() >= nextReviewSample) {
          nextReviewSample = Date.now() + 15000;
          sampleReview(tabs).catch(() => {});
          sampleQianchuan().catch(() => {});
        }
        // 实时经营数据：成交金额 / 订单数 / 在线 / 观看，10 秒推一次给拾音
        if (Date.now() >= nextLiveStats) {
          nextLiveStats = Date.now() + 10000;
          const controls = tabs.filter(isControlTab);
          if (controls.length) {
            const tab = controls.find(t => t.active) || controls[0];
            chrome.tabs.sendMessage(tab.id, { type: "live_stats" })
              .then(stats => {
                if (stats && Object.keys(stats).length) return post({ cmd: "live_stats", stats });
              })
              .catch(() => {});
          }
        }
        // 商品链接状态：编号 / 价格 / 是否已开价 / 是否在架
        if (Date.now() >= nextLinkStates) {
          nextLinkStates = Date.now() + 10000;
          const controls2 = tabs.filter(isControlTab);
          if (controls2.length) {
            const tab2 = controls2.find(t => t.active) || controls2[0];
            chrome.tabs.sendMessage(tab2.id, { type: "link_states" })
              .then(states => {
                if (states && Object.keys(states).length) return post({ cmd: "link_states", states });
              })
              .catch(() => {});
          }
        }
        // 字幕、状态、规则有变化才推，避免刷屏；首次一定推（lastRules 初始为空串）
        const rulesArr = Array.isArray(d.rules) ? d.rules : [];
        const rulesJson = JSON.stringify(rulesArr);
        const stats = d.speech_stats;
        const statsKey = stats ? JSON.stringify([stats.session, stats.segments, stats.last_action]) : "";
        // 文本可能连续两句完全相同（主播重复口令），只比字符串会漏推，
        // 所以改成比后端给的识别序号 text_seq。
        const seq = d.text_seq != null ? d.text_seq : -1;
        if (seq !== lastSeq || d.text !== lastText || d.listening !== lastListening || rulesJson !== lastRules || statsKey !== lastStatsKey) {
          lastSeq = seq;
          lastText = d.text || "";
          lastListening = d.listening;
          lastRules = rulesJson;
          lastStatsKey = statsKey;
          for (const t of tabs) {
            chrome.tabs.sendMessage(t.id, {
              type: "status",
              text: d.text || "",
              textTs: d.text_ts || "",
              textSeq: seq,
              hit: d.hit || null,
              listening: !!d.listening,
              speechStats: stats,
              rules: rulesArr,
              ruleCount: d.rule_count != null ? d.rule_count : rulesArr.length,
            }).catch(() => {});
          }
        }
        // 拾音里点了「页面上选」，就通知页面进入取点模式
        const picking = d.picking ? (d.pick_kind || "step") : "";
        if (picking !== lastPicking) {
          lastPicking = picking;
          const controls = tabs.filter(isControlTab);
          for (const t of controls.length ? controls : tabs.filter(isActionTab)) {
            chrome.tabs.sendMessage(t.id, {
              type: picking ? "enter_pick" : "exit_pick", kind: picking,
            }).catch(() => {});
          }
        }
      }
    } catch (e) {
      // 拾音没开就静静等
    }
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
  }
}

if (!started) {
  started = true;
  loop();
}
// MV3 的 service worker 会被 Chrome 回收杀掉；页面每 20 秒发一次心跳，顺手把轮询拉起来
chrome.runtime.onStartup.addListener(() => {
  if (!started) {
    started = true;
    loop();
  }
});
chrome.runtime.onInstalled.addListener(() => {
  if (!started) {
    started = true;
    loop();
  }
});

/* ---------- 消息 ---------- */
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "report_live_identity" || msg.type === "bind_live_identity") {
    if (sender.frameId !== 0 || !sender.tab?.active || !isControlTab(sender.tab)) return false;
    post({ cmd: msg.type, identity: msg.identity })
      .then(sendResponse).catch(() => sendResponse({ ok: false, error: "无法连接拾音" }));
    return true;
  }
  if (msg.type === "qianchuan_bind") {
    const tab = sender.tab;
    if (!tab || sender.frameId !== 0 || !isQianchuanTab(tab)) return false;
    const bind = async () => {
      const status = await post({ cmd: "review_status" });
      if (!status.active) return { ok: false, error: "请先在拾音点「开始记录直播」。" };
      const reading = await chrome.tabs.sendMessage(tab.id, { type: "qianchuan_read" });
      const result = await recordQianchuan(status.active.id, reading);
      if (result.ok) {
        await chrome.storage.session.set({
          [paidBindingKey]: { id: status.active.id, tabId: tab.id, scope: reading.scope },
        });
      }
      return result;
    };
    bind().then(sendResponse).catch(() => sendResponse({ ok: false, error: "无法连接拾音或读取当前报表。" }));
    return true;
  }
  if (["review_status", "review_start", "review_finish"].includes(msg.type)) {
    if (!isControlTab(sender.tab || {})) return false;
    const transition = async () => {
      const submitMetrics = async (id) => {
        if (msg.metrics && Object.keys(msg.metrics).length) {
          await post({ cmd: "review_metrics", id, metrics: msg.metrics, source: "page" }).catch(() => {});
        }
      };
      if (msg.type === "review_finish") {
        await Promise.all([submitMetrics(msg.id), sampleQianchuan(msg.id).catch(() => {})]);
      }
      const result = await post({ cmd: msg.type, id: msg.id });
      if (msg.type === "review_start" && result.active) await submitMetrics(result.active.id);
      return result;
    };
    transition().then(sendResponse).catch(() => sendResponse({ ok: false, error: "无法连接拾音。" }));
    return true;
  }
  if (msg.type === "rules") {
    // 返回完整规则（触发词、按键、步骤、绑定链接），页面里要能直接编辑
    post({ cmd: "state" })
      .then((d) => sendResponse({ rules: d.rules || [], links: d.links || {}, speechStats: d.speech_stats }))
      .catch((e) => sendResponse({ rules: [], links: {}, err: String(e) }));
    return true;
  }
  if (msg.type === "save_rules") {
    const cfg = { rules: msg.rules || [] };
    if (msg.links) cfg.links = msg.links;
    post({ cmd: "save", config: cfg })
      .then(() => sendResponse({ ok: true }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "capture_key") {
    post({ cmd: "capture_key", timeout: msg.timeout || 8 })
      .then((d) => sendResponse(d))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "export_rules") {
    post({ cmd: "export_rules", save: msg.save !== false })
      .then((d) => sendResponse(d))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "import_rules") {
    post({ cmd: "import_rules", rules: msg.rules || [], links: msg.links || {}, mode: msg.mode || "merge" })
      .then((d) => sendResponse(d))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "remote_panel") {
    post({ cmd: "remote_panel" })
      .then((d) => sendResponse(d))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "bind_key") {
    post({ cmd: "bind_key", key: msg.key, rule_id: msg.rule_id || "" })
      .then((d) => sendResponse(d))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }
  if (msg.type === "click") {
    if (!sender.tab || !isActionTab(sender.tab)) return false;
    post({ cmd: "run_rule", id: msg.id, tab_id: sender.tab.id })
      .then((d) => sendResponse(d))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "picked") {
    post({
      cmd: "record_pick",
      text: msg.text,
      selector: msg.selector,
    });
    sendResponse({ ok: true });
    return true;
  }
  if (msg.type === "picked_cancel") {
    post({ cmd: "stop_pick" }).then(sendResponse).catch(() => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "ping") {
    if (!started) { started = true; loop(); }
    sendResponse({ ok: true });
    return true;
  }
  if (msg.type === "setlisten") {
    post({ cmd: "set_listening", on: !!msg.on })
      .then((d) => sendResponse(d))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "done") {
    post({
      cmd: "action_result",
      name: msg.name,
      phrase: msg.phrase,
      result: msg.result,
    });
    sendResponse({ ok: true });
    return true;
  }
  return false;
});
