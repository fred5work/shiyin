const paidLabels = {
  ad_spend_fen: ["直播广告消耗", "广告消耗", "实际消耗", "总消耗", "消耗金额", "消耗(元)", "消耗（元）", "消耗"],
  ad_impressions: ["广告展示次数", "广告展现次数", "展示次数", "展现次数", "曝光次数", "展示量", "曝光量"],
  ad_clicks: ["广告点击次数", "点击次数", "点击量"],
};

async function readQianchuanReport() {
  const metrics = readMetricCards(paidLabels, {
    ignore: "table,[role=grid],#__syQianchuan",
    parse: (text, key) => parseMetricNumber(text, key === "ad_spend_fen"),
  });
  if (!Object.keys(metrics).length) return { metrics };
  const filters = Array.from(document.querySelectorAll(
    'input[type=date], .ant-picker-input input, [role=tab][aria-selected=true], [aria-pressed=true]',
  )).filter(isVisibleMetric).map(node => node.value || node.textContent.trim()).filter(text =>
    /日期|今日|昨天|昨日|近\d+天|当前|累计|自定义|\d{4}[-/.]\d{1,2}/.test(text),
  );
  const scopeText = JSON.stringify([location.pathname, location.search, location.hash, [...new Set(filters)].sort()]);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(scopeText));
  const scope = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join("");
  return { metrics, scope };
}

chrome.runtime.onMessage.addListener((message, _sender, respond) => {
  if (message.type !== "qianchuan_read") return false;
  readQianchuanReport().then(respond).catch(() => respond({ metrics: {} }));
  return true;
});

function addQianchuanControl() {
  if (/\/(?:login|sso|passport)(?:[/?#]|$)/i.test(location.pathname)) return;
  const host = document.createElement("div");
  host.id = "__syQianchuan";
  host.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:2147483646";
  const shadow = host.attachShadow({ mode: "closed" });
  const panel = document.createElement("div");
  panel.style.cssText = "max-width:275px;padding:10px 12px;border-radius:8px;background:#171b20;" +
    "color:#eef2f5;box-shadow:0 4px 20px #12141755;font:13px/1.5 system-ui,sans-serif";
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "关联千川报表到本场直播";
  button.style.cssText = "cursor:pointer;border:1px solid #72dab7;border-radius:5px;padding:5px 8px;" +
    "background:#cdf6e8;color:#10271d;font:inherit";
  const notice = document.createElement("div");
  notice.setAttribute("role", "status");
  notice.style.marginTop = "4px";
  notice.textContent = "先选好相应直播计划和时间范围。";
  button.onclick = async event => {
    if (!event.isTrusted) return;
    button.disabled = true;
    try {
      const result = await chrome.runtime.sendMessage({ type: "qianchuan_bind" });
      notice.textContent = result?.ok
        ? "已关联。拾音会采集本页展示的读数。"
        : (result?.error || "无法连接拾音。");
    } catch {
      notice.textContent = "无法连接拾音，请检查应用和扩展。";
    } finally {
      button.disabled = false;
    }
  };
  chrome.runtime.onMessage.addListener(message => {
    if (message.type === "qianchuan_notice") notice.textContent = message.text;
  });
  panel.append(button, notice);
  shadow.appendChild(panel);
  document.body.appendChild(host);
}

addQianchuanControl();
