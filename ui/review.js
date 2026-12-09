const byId = (id) => document.getElementById(id);
let active = null;
let selectedId = null;
let selectedReport = null;
let candidate = null;
let aiReady = false;
let savingSession = false;
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "medium", timeStyle: "short",
});
const actionNames = {
  page_click: "点网页按钮", hotkey: "模拟按键", click_point: "点坐标", text: "输入文字", command: "执行命令", beep: "提示音",
};

async function review(cmd, data = {}) {
  const response = await fetch("/api/cmd", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Shiyin-Review": "1" },
    body: JSON.stringify({ ...data, cmd: "review_" + cmd }),
  });
  const result = await response.json();
  if (!result.ok) throw new Error(result.error || "请重启拾音以加载直播复盘。");
  return result;
}

function message(text) {
  byId("message").textContent = text;
}

function reportText(report) {
  return report.report + (report.ai ? "\n## AI 优化话术与执行建议\n\n" + report.ai + "\n" : "");
}

function showReport(report) {
  selectedReport = report;
  byId("report").textContent = reportText(report);
  byId("download").disabled = false;
  byId("optimize").disabled = !aiReady;
  for (const button of byId("history").children) {
    button.setAttribute("aria-current", String(Number(button.dataset.id) === selectedId));
  }
}

async function openSession(id) {
  selectedId = id;
  selectedReport = null;
  byId("report").textContent = "正在读取指导文档…";
  byId("download").disabled = byId("optimize").disabled = true;
  const report = await review("report", { id });
  if (selectedId === id) showReport(report);
}

async function loadStatus() {
  const status = await review("status");
  active = status.active;
  byId("status").textContent = active
    ? "记录中 · " + dateFormat.format(active.started * 1000) + (status.listening ? "" : " · 识别监听已停止")
    : (status.listening ? "语音监听已开启" : "请先在拾音开启语音监听");
  byId("start").disabled = savingSession || Boolean(active) || !status.listening;
  byId("finish").disabled = savingSession || !active;
  byId("manual").hidden = !active;
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

async function loadHistory(preferred) {
  const { sessions, ai_ready } = await review("history");
  aiReady = ai_ready;
  const box = byId("history");
  box.replaceChildren();
  for (const session of sessions) {
    const button = element("button", dateFormat.format(session.started * 1000));
    button.dataset.id = session.id;
    button.type = "button";
    button.onclick = () => openSession(session.id).catch(e => message(e.message));
    box.appendChild(button);
  }
  if (!sessions.length) {
    box.appendChild(element("span", "还没有完成的直播记录。"));
    return;
  }
  const wanted = sessions.find(session => session.id === preferred) || sessions[0];
  await openSession(wanted.id);
}

async function loadPhrases() {
  const { rules, suggestions } = await review("phrases");
  const select = byId("rule");
  const previous = select.value;
  select.replaceChildren(new Option("选择动作", ""));
  for (const rule of rules) {
    select.add(new Option(rule.name + (rule.enabled ? "" : "（已停用）"), rule.id));
  }
  select.value = previous;
  byId("savePhrase").disabled = !rules.length;
  const list = byId("suggestions");
  list.replaceChildren();
  if (!suggestions.length) {
    list.appendChild(element("p", "还没有待确认的话术。你也可以手动录入曾被遗忘或误判的说法。"));
  }
  for (const item of suggestions) {
    const target = rules.find(rule => rule.id === item.rule_id);
    const card = element("div", "");
    card.className = "suggestion";
    card.append(element("strong", item.example),
      element("p", "AI 建议：" + item.corrected + " → " + (target ? target.name : "原规则已移除")));
    const actions = element("div", "");
    actions.className = "row";
    const choices = [["用识别原文", item.example]];
    if (item.corrected && item.corrected !== item.example) choices.push(["用纠正后的话术", item.corrected]);
    for (const [label, phrase] of choices) {
      const button = element("button", label);
      button.type = "button";
      button.onclick = () => {
        candidate = item.id;
        byId("phrase").value = phrase;
        select.value = target ? target.id : "";
        byId("phrase").focus();
      };
      actions.appendChild(button);
    }
    card.appendChild(actions);
    list.appendChild(card);
  }
  byId("rules").replaceChildren(...rules.map(rule => {
    const verb = actionNames[rule.action_type];
    const row = element("div", rule.name + (rule.enabled ? "" : "（已停用）") + (verb ? " · " + verb : "") +
      " · " + (rule.phrases.join("、") || "暂无触发词"));
    row.className = "rule-summary";
    return row;
  }));
}

async function changeSession(cmd) {
  savingSession = true;
  byId("start").disabled = byId("finish").disabled = true;
  try {
    const result = await review(cmd, active ? { id: active.id } : {});
    message(cmd === "start" ? "已开始记录本场直播。" : "指导文档已生成。");
    if (result.id) await loadHistory(result.id);
  } catch (error) {
    message(error.message);
  } finally {
    savingSession = false;
    await loadStatus().catch(e => message(e.message));
  }
}

byId("start").onclick = () => changeSession("start");
byId("finish").onclick = () => changeSession("finish");
byId("metric").onchange = () => {
  byId("reading").step = byId("metric").value === "ad_spend_fen" ? "0.01" : "1";
};
byId("manual").onsubmit = async (event) => {
  event.preventDefault();
  if (!active) return;
  try {
    const metric = byId("metric").value;
    const entered = byId("reading").valueAsNumber;
    const value = metric === "ad_spend_fen" ? Math.round(entered * 100) : entered;
    await review("metrics", { id: active.id, source: "manual",
      metrics: { [metric]: value } });
    byId("reading").value = "";
    message("已保存读数。");
  } catch (error) {
    message(error.message);
  }
};
byId("phraseForm").onsubmit = async (event) => {
  event.preventDefault();
  byId("savePhrase").disabled = true;
  try {
    await review("phrase_save", { phrase: byId("phrase").value, rule_id: byId("rule").value, suggestion: candidate });
    candidate = null;
    byId("phrase").value = "";
    message("已保存到本地动作规则。");
    await loadPhrases();
  } catch (error) {
    message(error.message);
  } finally {
    byId("savePhrase").disabled = false;
  }
};
byId("download").onclick = () => {
  if (!selectedReport) return;
  const url = URL.createObjectURL(new Blob([reportText(selectedReport)], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "拾音-直播指导-" + selectedId + ".md";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
};
byId("optimize").onclick = async () => {
  const id = selectedId;
  byId("optimize").disabled = true;
  message("正在生成优化话术…");
  try {
    const report = await review("optimize", { id });
    if (selectedId === id) showReport(report);
    message("AI 优化已保存，可下载更新后的文档。");
  } catch (error) {
    message(error.message);
  } finally {
    byId("optimize").disabled = !aiReady;
  }
};

Promise.all([
  loadStatus(),
  loadHistory(Number(new URLSearchParams(location.search).get("id"))),
  loadPhrases(),
]).catch(error => message(error.message));
setInterval(() => loadStatus().catch(() => {}), 5000);
