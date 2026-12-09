try { document.documentElement.setAttribute("data-sy-boot", String(Date.now())); } catch (e) {}
/* 界面版本戳：扩展更新后，页面里可能残留上一版的控制条（监听器已失效），
   版本号不一致时整块换掉，避免"看着在、点了没反应"。每改一次界面就 +1。 */
const SY_VER = "34";
/* 拾音插件：页面里的控制条（按钮 + 实时字幕 + 设置） */

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function send(msg) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(msg, (r) => resolve(r || {}));
    } catch (e) {
      resolve({});
    }
  });
}

/* ---------------- 点按钮 ---------------- */

function visible(el) {
  const b = el.getBoundingClientRect();
  if (b.width < 2 || b.height < 2) return false;
  const st = getComputedStyle(el);
  return st.visibility !== "hidden" && st.display !== "none" && st.opacity !== "0";
}

const isLiveConsole = location.hostname === "buyin.jinritemai.com" &&
  /^\/dashboard\/live\/control(?:\/|$)/.test(location.pathname);
const trafficLabels = {
  online: ["实时在线人数", "当前在线人数", "在线人数"],
  viewers: ["累计观看人数", "累计观看"],
  entries: ["累计进入人数", "累计进房人数", "累计进入"],
};
/* 直播实时经营数据：成交金额按「分」返回，界面再除以 100 */
const liveStatLabels = {
  gmv: ["累计成交金额", "成交金额"],
  orders: ["累计成交订单数", "成交订单数", "成交件数"],
  online: ["实时在线人数", "当前在线人数", "在线人数"],
  viewers: ["累计观看人数", "累计观看"],
};
function readLiveStats() {
  if (!isLiveConsole) return {};
  // 宽松采集：允许页面多处出现同名数字（商品表格里也有"成交金额"列），
  // 对每个指标取解析出的最大值，保证累计算法稳定拿到数
  const pick = (labels, money) => {
    let best = null;
    const nodes = document.querySelectorAll("span, div, dt, dd, p, strong, label, th, td");
    for (const node of nodes) {
      if (node.children.length > 1) continue;
      if (node.closest("#__syBar")) continue;
      const text = (node.textContent || "").trim().replace(/\s+/g, " ");
      if (!text || text.length > 40) continue;
      const label = labels.find(n => text.startsWith(n));
      if (!label) continue;
      if (typeof isVisibleMetric === "function" && !isVisibleMetric(node)) continue;
      const inline = text.slice(label.length).replace(/^[\s:：]+/, "");
      if (inline) {
        const v = parseMetricNumber(inline, money);
        if (v !== null && (best === null || v > best)) best = v;
        continue;
      }
      const sibs = [node.nextElementSibling, node.previousElementSibling];
      if (node.parentElement && node.parentElement.textContent.trim() === text &&
          !node.parentElement.querySelector("span, div, dt, dd, p, strong, label, th, td")) {
        sibs.push(node.parentElement.nextElementSibling, node.parentElement.previousElementSibling);
      }
      for (const s of sibs) {
        if (!s || (typeof isVisibleMetric === "function" && !isVisibleMetric(s))) continue;
        const v = parseMetricNumber(s.textContent, money);
        if (v !== null && (best === null || v > best)) best = v;
      }
    }
    return best;
  };
  const out = {};
  const gmv = pick(["累计成交金额"], true);
  if (gmv !== null) out.gmv = gmv;
  const orders = pick(["累计成交订单数", "累计成交订单", "成交订单数"], false);
  if (orders !== null) out.orders = orders;
  const online = pick(["当前在线人数", "在线人数"], false);
  if (online !== null) out.online = online;
  const viewers = pick(["累计观看人数", "观看人数"], false);
  if (viewers !== null) out.viewers = viewers;
  return out;
}

// 商品链接实时状态：编号 / 当前价 / 是否已开价 / 是否在架
function readLinkStates() {
  if (!isLiveConsole) return {};
  // 商品行容器：优先 goodsItem-*，高度过滤掉标题/表头等碎片
  let rows = [...document.querySelectorAll('[class*="goodsItem-"]')]
    .filter(el => el.getBoundingClientRect().height > 80);
  if (!rows.length) {
    rows = [...document.querySelectorAll('[class*="productItem-"],[data-product-id]')]
      .filter(el => el.getBoundingClientRect().height > 80);
  }
  const out = {};
  let idx = 0;
  for (const row of rows) {
    idx += 1;
    const raw = (row.textContent || "").replace(/\s+/g, " ").trim();
    if (!raw || raw.length < 6) continue;
    let no = row.getAttribute("data-link-number") || "";
    if (!no) {
      const m = raw.match(/^(\d{1,2})[\s·]/);
      if (m) no = m[1];
    }
    if (!no) no = String(idx);  // 兜底：商品列表顺序就是链接编号
    if (out[no]) continue;
    // 按钮文案判定：有「改价」= 已开价；只有「开价」= 未开价
    const btnTexts = [...row.querySelectorAll("button,[role='button'],a,span")]
      .map(b => (b.textContent || "").trim()).filter(t => t && t.length <= 6);
    const hasReprice = btnTexts.some(t => t === "改价");
    const hasOpen = btnTexts.some(t => t === "开价");
    const opened = hasReprice || (!hasOpen && /开价后/.test(raw));
    // 价格：优先「开价后」，否则第一个 ¥
    let price = null;
    const mp = raw.match(/开价后[^¥]{0,6}¥\s*([\d,]+(?:\.\d+)?)/)
            || raw.match(/¥\s*([\d,]+(?:\.\d+)?)/);
    if (mp) price = Math.round(parseFloat(mp[1].replace(/,/g, "")) * 100);
    // 售出/库存
    let stock = null;
    const ms = raw.match(/(\d+(?:\.\d+)?万?)\s*\/\s*(\d+(?:\.\d+)?万?)/);
    if (ms) stock = ms[2];
    const off = /已下架|下架成功/.test(raw) || btnTexts.some(t => t === "上架");
    out[no] = { no, price, opened, on: !off, stock, text: raw.slice(0, 80) };
  }
  return out;
}

function readTraffic() {
  return isLiveConsole ? readMetricCards(trafficLabels, { ignore: "#__syBar" }) : {};
}

function readLiveIdentity() {
  const header = Array.from(document.querySelectorAll('header,[role="banner"]'))
    .filter(node => !node.closest("#__syBar") && visible(node))
    .map(node => node.innerText).join("\n").slice(0, 4000);
  const roleNames = {达人: "达人", 主播: "达人", 商家: "商家", 店铺: "商家", 机构: "机构", MCN: "机构", 平台: "平台", 其他: "其他"};
  const roleText = header.match(/(?:当前身份|账号类型|主体类型)\s*[:：]\s*(达人|主播|商家|店铺|机构|MCN|平台|其他)/)?.[1];
  const query = new URLSearchParams(location.search);
  const explicit = header.match(/店铺\s*(?:ID|编号)\s*[:：]\s*(\d{1,32})(?!\d)/i)?.[1];
  const shop = explicit || query.get("shop_id") || query.get("shopId") || "";
  return { platform: "抖音", role: roleNames[roleText] || "", shop_id: /^\d{1,32}$/.test(shop) ? shop : "" };
}

async function showLiveIdentity(bind = false) {
  const node = document.getElementById("__syIdentity");
  if (!isLiveConsole || !node) return;
  const identity = readLiveIdentity();
  if (bind && !identity.shop_id) {
    showTip("直播页未显示店铺 ID，请到拾音主界面填写并绑定", 3200);
    return;
  }
  const result = await send({ type: bind ? "bind_live_identity" : "report_live_identity", identity });
  const bound = result.bound || {};
  const sameStore = bound.platform === identity.platform && (!identity.shop_id || identity.shop_id === bound.shop_id);
  const role = identity.role || (sameStore && bound.role) || "身份未识别";
  node.textContent = "抖音 · " + role + " · " +
    (identity.shop_id ? "当前店铺 " + identity.shop_id : "当前店铺未识别") +
    (bound.shop_id ? " · 已绑定 " + bound.shop_id : " · 店铺未绑定");
  if (bind) showTip(result.ok ? "已绑定当前店铺" : (result.error || "绑定失败"), 2400);
}

const BUTTON = 'button,a[href],input[type="button"],input[type="submit"],[role="button"],[role="menuitem"]';
const PRODUCT_ROW = '[data-link-number],[data-product-id],.goodsItem,.goods-item,.liveItem,[class*="goodsItem-"],[class*="goodsItem__"]';
const DIALOG = '[role="dialog"],dialog[open],.auxo-modal-content,.ant-modal-content';
const IGNORE_CLICK = '#__syBar,#__syMini,#__syLyric,[id^="runtimePerf"]';

const compactLabel = value => String(value || "").replace(/\s+/g, "");

function clickLabels(node) {
  return [node.innerText, node.getAttribute("aria-label"), node.getAttribute("title"), node.value]
    .map(compactLabel).filter(Boolean);
}

function targetOf(node, root = document.body) {
  if (!node || !root.contains(node) || node.closest(IGNORE_CLICK)) return null;
  const control = node.closest(BUTTON);
  if (control && root.contains(control)) return control;
  return ["DIV", "SPAN", "LI"].includes(node.tagName) &&
    looksLikeButton(node, getComputedStyle(node)) ? node : null;
}

function isEnabled(node) {
  return visible(node) && !node.closest(':disabled,[aria-disabled="true"],[inert],[aria-hidden="true"]') &&
    getComputedStyle(node).pointerEvents !== "none";
}

function matchesLabel(node, labels) {
  return clickLabels(node).some(label => labels.includes(label));
}

function innermost(nodes) {
  // 一个按钮外面常套着 div 包装层，包装层的文字也是「预热」，
  // 会把同一个按钮算成好几个候选。只留最内层的那个。
  return nodes.filter(node => !nodes.some(other => other !== node && node.contains(other)));
}

function locateButton(candidates, root) {
  const words = candidates.filter(value => !value.startsWith("css:"));
  const labels = words.map(compactLabel);
  let ambiguous = false;
  for (const entry of candidates.filter(value => value.startsWith("css:"))) {
    let nodes;
    try { nodes = Array.from(root.querySelectorAll(entry.slice(4))); } catch { continue; }
    const set = new Set(nodes.map(node => targetOf(node, root)).filter(node =>
      node && visible(node) && (!labels.length || matchesLabel(node, labels))));
    const matches = innermost([...set]);
    if (matches.length === 1) return { node: matches[0], label: entry, selector: true };
    if (matches.length > 1) ambiguous = true;
  }
  if (labels.length) {
    const candidatesByLabel = new Map(labels.map(label => [label, new Set()]));
    for (const node of root.querySelectorAll(BUTTON + ',div,span')) {
      const keys = clickLabels(node).filter(label => candidatesByLabel.has(label));
      if (!keys.length) continue;
      const target = targetOf(node, root);
      if (!target || !visible(target)) continue;
      for (const key of keys) candidatesByLabel.get(key).add(target);
    }
    for (const [index, label] of labels.entries()) {
      const matches = innermost([...candidatesByLabel.get(label)]);
      if (matches.length === 1) return { node: matches[0], label: words[index] };
      if (matches.length > 1) ambiguous = true;
    }
  }
  return { reason: ambiguous ? "找到多个同名按钮，请绑定商品链接或重新取点" : "没找到可用按钮" };
}

function rowOf(node) {
  let row = node?.closest(PRODUCT_ROW);
  while (row?.parentElement?.closest(PRODUCT_ROW)) row = row.parentElement.closest(PRODUCT_ROW);
  return row && !row.closest(IGNORE_CLICK) ? row : null;
}

function rowMatchesNumber(row, number) {
  if (compactLabel(row.getAttribute("data-link-number")) === number) return true;
  const counters = row.querySelectorAll('[class*="goodsIndex"],[class*="goods-index"],[class*="goodsNo"],[class*="productIndex"]');
  if (Array.from(counters).some(node => visible(node) && compactLabel(node.innerText) === number)) return true;
  const explicit = new RegExp("^(?:链接" + number + "|" + number + "号(?:链接|商品))$");
  return Array.from(row.querySelectorAll('span,div,[aria-label]')).some(node =>
    clickLabels(node).some(label => explicit.test(label)) && visible(node));
}

function locateProduct(binding) {
  const number = /^\d+$/.test(binding.number) ? binding.number : "";
  const caption = compactLabel(binding.text);
  const rows = Array.from(document.querySelectorAll(PRODUCT_ROW)).filter(row =>
    visible(row) && !row.closest(IGNORE_CLICK) &&
    !row.parentElement?.closest(PRODUCT_ROW));
  if (binding.selector) {
    try {
      const hits = new Set(Array.from(document.querySelectorAll(binding.selector)).map(rowOf).filter(row =>
        row && visible(row) && (binding.selector.startsWith("[data-product-id=") ||
          (caption && compactLabel(row.innerText).includes(caption)))));
      if (hits.size === 1) return [...hits][0];
    } catch {}
  }
  if (caption) {
    const labeled = rows.filter(row => compactLabel(row.innerText).includes(caption));
    return labeled.length === 1 ? labeled[0] : null;
  }
  if (!number || binding.selector) return null;
  const numbered = rows.filter(row => rowMatchesNumber(row, number));
  return numbered.length === 1 ? numbered[0] : null;
}

function parseSteps(action) {
  const seconds = (value, defaultValue) => {
    if (value === undefined || value === null || value === "") return defaultValue;
    const number = Number(value);
    return Number.isFinite(number) ? Math.max(0, Math.min(20, number)) * 1000 : defaultValue;
  };
  const stepOptions = (candidates, options) => ({
    candidates, wait: seconds(options.wait, 8000), after: seconds(options.after, 400),
    optional: options.optional === true || options.optional === "true" || options.optional === "1",
  });
  if (Array.isArray(action.steps) && action.steps.length) {
    return action.steps.map(step => stepOptions([
      ...(step.selector ? ["css:" + step.selector] : []),
      ...(step.candidates || (step.text ? [step.text] : [])),
    ], step)).filter(step => step.candidates.length);
  }
  if (!action.value && action.selector) return [stepOptions(["css:" + action.selector], {})];
  return String(action.value || "").split("\n").map(line => line.trim())
    .filter(line => line && !line.startsWith("//")).map(line => {
      const [text, ...flags] = line.split(/\s+\*(?=wait=|after=|optional(?:[=\s]|$))/);
      const options = Object.fromEntries(flags.map(flag => {
        const [key, value] = flag.split("=");
        return [key.trim(), value === undefined ? true : value.trim()];
      }));
      return stepOptions(text.split("|").map(part => part.trim()).filter(Boolean), options);
    }).filter(step => step.candidates.length);
}

function currentDialog() {
  const dialogs = Array.from(document.querySelectorAll(DIALOG)).filter(node => visible(node) &&
    getComputedStyle(node).pointerEvents !== "none" && !node.closest('[aria-hidden="true"],[inert]'));
  return dialogs.at(-1);
}

function ruleNames(name) {
  const raw = String(name || "").trim();
  if (!raw) return [];
  const out = [raw];
  const stripped = raw.replace(/[（(]?[0-9一二三四五六七八九十]+\s*号?\s*(?:链接|商品)[）)]?/g, "").trim();
  if (stripped && stripped !== raw && !out.includes(stripped)) out.push(stripped);
  const head = stripped.replace(/^(?:把|去|点|打开|关闭)/, "").trim();
  if (head && !out.includes(head)) out.push(head);
  return out.filter(value => value.length >= 2 && value.length <= 8);
}

const OPEN_PRICE_LABELS = ["开价", "打开价格", "展示价格"];
const CLOSE_PRICE_LABELS = ["关价", "关闭价格", "隐藏价格", "预热", "去预热", "收起价格"];
const unconfirmedPriceClicks = new Map();

function priceIntent(item) {
  const name = compactLabel(item.name);
  if (OPEN_PRICE_LABELS.includes(name)) return "open";
  if (name === "关价" || name === "关闭价格" || name === "隐藏价格") return "close";
  if (name === "预热" && [item.phrase, ...(item.phrases || [])].some(
    text => /关价|关掉价格|关闭价格|价格(?:关|隐藏)|下车/.test(String(text || "")),
  )) return "close";
  return null;
}

function readPriceState(row) {
  const hasOpen = OPEN_PRICE_LABELS.some(label => locateButton([label], row).node);
  const hasClose = CLOSE_PRICE_LABELS.some(label => locateButton([label], row).node);
  if (hasOpen === hasClose) return null;
  return hasClose ? "open" : "close";
}

async function doStep(step, ctx) {
  const deadline = performance.now() + Math.max(100, step.wait);
  let reason = "没找到可用按钮";
  let scrolled = null;
  do {
    if (Date.now() >= ctx.executionDeadline) return { ok: false, reason: "动作执行超时，剩余步骤已取消" };
    if (picking) return { ok: false, reason: "页面正在取点，剩余步骤已停止" };
    const visibleDialog = ctx.previous && currentDialog();
    const dialog = visibleDialog !== ctx.initialDialog ? visibleDialog : null;
    const row = ctx.link && !dialog ? locateProduct(ctx.link) : null;
    const root = dialog || row || (!ctx.link ? document.body : null);
    if (row && ctx.price && readPriceState(row) === ctx.price) {
      return { ok: true, atTarget: true };
    }
    if (!root) {
      reason = "未能确认 " + ctx.link.number + " 号商品，请在规则里「录这条链接」";
    } else {
      let found = locateButton(step.candidates, root);
      // 页面改版后，早年取点存下来的 css 路径会整条失效（行内找不到任何节点）。
      // 这时退回按「规则名」和弹窗确认词找按钮，避免规则一夜之间全部点不动。
      if (!ctx.price && found.reason === "没找到可用按钮" && step.candidates.every(value => value.startsWith("css:"))) {
        const fallback = dialog
          ? ["确定", "确认", "确认预热", "确认开价", "确认关闭"]
          : (ctx.names || []);
        if (fallback.length) found = locateButton(fallback, root);
      }
      const node = found.node;
      if (!node) {
        reason = found.reason;
      } else if (!isEnabled(node) || typeof node.click !== "function") {
        reason = "按钮不可用，可能尚未加载或已禁用";
      } else if (ctx.price && !dialog &&
                 !matchesLabel(node, ctx.price === "open" ? OPEN_PRICE_LABELS : CLOSE_PRICE_LABELS)) {
        return { ok: false, reason: "无法确认按钮的开关方向，已停止" };
      } else if ((node === ctx.previous || (ctx.link && !dialog && ctx.previousWasProduct)) &&
                 matchesLabel(node, ctx.previousLabels)) {
        return { ok: true, label: found.label, repeated: true };
      } else if (node !== scrolled) {
        node.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
        scrolled = node;
        // 让页面完成滚动和弹窗动画，再检查点击位置。
        await sleep(80);
        continue;
      } else if (node.isConnected) {
        const rect = node.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        const modal = currentDialog();
        if ((found.selector && (!modal || modal.contains(node))) || (hit && node.contains(hit))) {
          ctx.previous = node;
          ctx.previousLabels = clickLabels(node);
          ctx.previousWasProduct = Boolean(row);
          if (ctx.price) unconfirmedPriceClicks.set(ctx.priceTarget, ctx.price);
          node.click();
          return { ok: true, label: pickText(node) || found.label };
        }
        reason = "按钮被弹窗、悬浮条或其他元素遮挡";
      }
    }
    await sleep(200);
  } while (performance.now() < deadline);
  return { ok: false, reason };
}

let busy = false;

async function runAction(item) {
  const action = item.action || {};
  const steps = parseSteps(action);
  if (!steps.length) return { ok: false, result: "没有设置可执行的点击步骤" };
  const notes = [];
  const ctx = { link: action.bound_link || null, previous: null, previousLabels: [],
    initialDialog: currentDialog(), names: ruleNames(item.name),
    price: item.price_intent || priceIntent(item),
    executionDeadline: item.executionDeadline || Infinity };
  ctx.priceTarget = ctx.link ? ctx.link.number || ctx.link.selector : "当前页面";
  if (ctx.price) {
    const row = ctx.link && locateProduct(ctx.link);
    const state = row && readPriceState(row);
    const pending = unconfirmedPriceClicks.get(ctx.priceTarget);
    if (state === ctx.price && !ctx.initialDialog) {
      unconfirmedPriceClicks.delete(ctx.priceTarget);
      return { ok: true, verified: true, result: "页面已处于目标状态，未重复点击" };
    }
    if (pending && (pending === ctx.price || !state || ctx.initialDialog)) {
      return { ok: false, result: "上一次价格操作尚未确认，未重复点击。请先核对商品和弹窗" };
    }
  }
  for (const [i, step] of steps.entries()) {
    if (Date.now() >= ctx.executionDeadline) {
      return { ok: false, result: "动作执行超时，剩余步骤已取消" };
    }
    const result = await doStep(step, ctx);
    if (result.atTarget) {
      unconfirmedPriceClicks.delete(ctx.priceTarget);
      return { ok: true, verified: true, result: ctx.previous ? "页面状态已确认到位" : "页面已处于目标状态，未重复点击" };
    }
    if (!result.ok && !step.optional) {
      paintBad();
      const detail = notes.length ? "；已处理：" + notes.join(" → ") : "";
      return { ok: false, result: "第 " + (i + 1) + " 步「" + step.candidates[0] + "」：" + result.reason + detail };
    }
    if (result.ok) {
      notes.push(result.repeated ? result.label + "（重复步骤已跳过）" : "已点击「" + result.label + "」");
      await sleep(step.after);
    } else {
      notes.push(step.candidates[0] + "（可选步骤跳过）");
    }
  }
  if (ctx.price && ctx.link) {
    const deadline = Math.min(Date.now() + 1800, ctx.executionDeadline);
    while (Date.now() < deadline) {
      const row = locateProduct(ctx.link);
      if (row && readPriceState(row) === ctx.price) {
        unconfirmedPriceClicks.delete(ctx.priceTarget);
        return { ok: true, verified: true, result: "页面状态已确认到位" };
      }
      await sleep(150);
    }
    return { ok: false, result: "已点击，但未确认价格状态。请核对页面后再试" };
  }
  paintGood();
  return { ok: true, result: notes.join(" → ") + "。最终状态以页面为准。" };
}

/* ---------------- 控制条 ---------------- */

/* 拖动控制条：拖到不挡页面的位置，位置记住。
   注意不要用 setPointerCapture：它会把后续事件从控件上抢走，导致 ⚙ / — 这些 span 点不动。
   这里改成"移动超过 4px 才算拖动"，点击始终能正常落到控件上。 */
function enableDrag(bar) {
  let down = null;
  let dragging = false;
  const MOVE = 4;

  bar.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    if (e.target.closest("button,input,select,textarea,a,[data-nodrag]")) return;
    const r = bar.getBoundingClientRect();
    down = {
      x: e.clientX, y: e.clientY,
      dx: e.clientX - r.left, dy: e.clientY - r.top,
    };
    dragging = false;
  });

  window.addEventListener("pointermove", (e) => {
    if (!down) return;
    if (!dragging) {
      if (Math.abs(e.clientX - down.x) < MOVE && Math.abs(e.clientY - down.y) < MOVE) return;
      dragging = true;
      bar.style.right = "auto";
      bar.style.bottom = "auto";
    }
    const x = Math.max(0, Math.min(window.innerWidth - 80, e.clientX - down.dx));
    const y = Math.max(0, Math.min(window.innerHeight - 40, e.clientY - down.dy));
    bar.style.left = x + "px";
    bar.style.top = y + "px";
  });

  const end = () => {
    if (down && dragging) {
      const r = bar.getBoundingClientRect();
      try {
        chrome.storage.local.set({ sy_pos: { x: Math.round(r.left), y: Math.round(r.top) } });
      } catch (err) {}
    }
    down = null;
    dragging = false;
  };
  window.addEventListener("pointerup", end);
  window.addEventListener("pointercancel", end);
}

function applySavedPos(bar) {
  try {
    chrome.storage.local.get(["sy_pos"], (r) => {
      const p = r && r.sy_pos;
      if (!p || typeof p.x !== "number") return;
      const x = Math.max(0, Math.min(window.innerWidth - 80, p.x));
      const y = Math.max(0, Math.min(window.innerHeight - 40, p.y));
      bar.style.right = "auto";
      bar.style.bottom = "auto";
      bar.style.left = x + "px";
      bar.style.top = y + "px";
    });
  } catch (e) {}
}

let dotEl = null;
let subEl = null, subTxt = null, inlineEl = null;
let ruleData = null;
let ruleLinks = {};
let pickCb = null;
let statusEl = null;
let panelEl = null;
let reviewActive = null;

function renderReviewState(active) {
  reviewActive = active || null;
  const button = document.getElementById("__syReviewToggle");
  if (button) button.textContent = reviewActive ? "结束记录并生成文档" : "开始记录直播";
}
let cur = { text: "", listening: null, rules: 0 };
let speechStats = null;
let lastHitSeq = -1;
let uptimeBase = 0;
const systemTimeFormat = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

function updateSpeechClock() {
  const clock = document.getElementById("__syClock");
  if (!clock) return;
  let uptime = "—";
  if (speechStats) {
    const seconds = Math.floor((performance.now() - uptimeBase) / 1000);
    uptime = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
      .map((n) => String(n).padStart(2, "0")).join(":");
  }
  clock.textContent = "系统时间 " + systemTimeFormat.format(new Date()) + " · 运行 " + uptime;
}

function updateSpeechStats(stats) {
  if (stats && typeof stats.session === "number" &&
      (!speechStats || stats.session > speechStats.session ||
       (stats.session === speechStats.session && stats.segments >= speechStats.segments))) {
    speechStats = stats;
    uptimeBase = performance.now() - stats.uptime * 1000;
  }
  const counts = document.getElementById("__syCounts");
  const triggers = document.getElementById("__syTriggers");
  if (!counts || !triggers) return;
  if (speechStats) {
    const { segments, characters, matched_segments, last_triggered } = speechStats;
    const rate = segments ? (100 * matched_segments / segments).toFixed(1) + "%" : "—";
    counts.textContent = "识别 " + characters.toLocaleString("zh-CN") + " 字 · 命中率 " + rate +
      (segments ? "（" + matched_segments + "/" + segments + "）" : "");
    const action = speechStats.last_action;
    const recent = action?.phrase || last_triggered.join("、");
    const keyword = el("strong", recent ? "font-size:20px;color:#ff7777" : "", recent || "—");
    triggers.replaceChildren("最近触发词 ", keyword);
    const result = document.getElementById("__syActionResult");
    if (result) {
      result.textContent = action
        ? action.result + (action.elapsed == null ? "" : " · 耗时 " + action.elapsed.toFixed(2) + " 秒")
        : "执行结果 —";
      result.style.color = action?.status === "confirmed" ? "#3ee08a"
        : ["queued", "failed"].includes(action?.status) ? "#ff7777" : "";
    }
  }
  updateSpeechClock();
}
let alpha = 0.5;

function adaptColors(a) {
  const bar = document.getElementById("__syBar");
  if (!bar) return;
  // t: 0 最透 → 1 最实
  const t = Math.min(1, Math.max(0, (a - 0.35) / 0.5));
  const m = (x, y) => Math.round(x + (y - x) * t);
  const r = m(10, 232), g = m(13, 237), b = m(20, 246);
  bar.style.setProperty("--syText", `rgb(${r},${g},${b})`);
  bar.style.setProperty("--syText2", `rgba(${r},${g},${b},.74)`);
  // 底色越浅，按钮面和描边就越偏深，免得看不见
  bar.style.setProperty("--sySurf", t > 0.45 ? "rgba(255,255,255,.09)" : "rgba(0,0,0,.07)");
  bar.style.setProperty("--syLine", t > 0.45 ? "rgba(255,255,255,.16)" : "rgba(0,0,0,.15)");
}

function setAlpha(a) {
  alpha = Math.min(1, Math.max(0.35, a));
  const bar = document.getElementById("__syBar");
  if (bar) {
    bar.style.setProperty("--syAlpha", String(alpha));
    adaptColors(alpha);
  }
  try { chrome.storage.local.set({ sy_alpha: alpha }); } catch (e) {}
}
let showSub = true;

function paintGood() {
  if (!dotEl) return;
  dotEl.style.background = "#3ee08a";
  dotEl.style.boxShadow = "0 0 10px #3ee08a";
}

function paintBad() {
  if (!dotEl) return;
  dotEl.style.background = "#fe2c55";
  dotEl.style.boxShadow = "0 0 10px #fe2c55";
  setTimeout(paintGood, 1500);
}

let btnRetry = 0;
// 页面刚刷新时后台可能还没就绪，按钮区会空着；这里补一次拉取，避免"没有可点的规则"
function ensureButtons() {
  const w = document.getElementById("__syBtns");
  if (!w || w.children.length || btnRetry > 4) return;
  btnRetry++;
  setTimeout(async () => {
    const r = await send({ type: "rules" });
    const box = document.getElementById("__syBtns");
    if (r && r.rules && r.rules.length && box && !box.children.length) {
      box.innerHTML = "";
      paintButtons(box, r.rules);
      cur.rules = r.rules.length;
      const se = document.getElementById("__syStatus");
      if (se) se.textContent = (cur.listening ? "监听中" : "已停止") + " · " + cur.rules + " 条规则";
    }
  }, 1400);
}

function applyStatus() {
  if (dotEl) {
    const on = cur.listening !== false;
    dotEl.style.background = on ? "#3ee08a" : "#ff5a52";
    dotEl.style.boxShadow = on ? "0 0 10px #3ee08a" : "0 0 10px rgba(255,90,82,.65)";
  }
  if (subEl && subTxt) {
    const has = !!cur.text && showSub;
    subEl.style.display = has ? "flex" : "none";
    if (has && cur.text !== lyricText) {
      lyricText = cur.text;
      setLyricText(cur.text);
      subEl.title = cur.text;
    }
  }
  if (inlineEl) {
    const has = !showSub && !!cur.text;
    inlineEl.style.display = has ? "block" : "none";
    if (has) {
      inlineEl.textContent = cur.text;
      inlineEl.title = cur.text;
    }
  }
  if (statusEl) {
    statusEl.textContent = (cur.listening ? "监听中" : "已停止") + " · " + (cur.rules || 0) + " 条规则";
  }
  ensureButtons();
  const lb = document.getElementById("__syListen");
  if (lb) {
    const on = cur.listening !== false;
    lb.textContent = on ? "停止监听" : "开始监听";
    lb.style.background = on
      ? "linear-gradient(180deg,#ff6a60,#cf2b27)"
      : "linear-gradient(180deg,#4bea95,#1da360)";
    lb.style.color = on ? "#fff" : "#04160c";
    lb.style.borderColor = on ? "#e2413a" : "#17c273";
    lb.style.boxShadow = on
      ? "inset 0 1px 0 rgba(255,255,255,.32),0 4px 14px rgba(255,80,70,.32)"
      : "inset 0 1px 0 rgba(255,255,255,.4),0 4px 14px rgba(62,224,138,.3)";
  }
}

function el(tag, css, text) {
  const n = document.createElement(tag);
  if (css) n.style.cssText = css;
  if (text != null) n.textContent = text;
  return n;
}

function mountBar(rules) {
  const oldBar = document.getElementById("__syBar");
  if (oldBar && oldBar.dataset.ver !== SY_VER) {
    oldBar.remove();
    const oldLy = document.getElementById("__syLyric");
    if (oldLy) oldLy.remove();
    subEl = null;
    subTxt = null;
  }
  if (document.getElementById("__syBar")) {
    const wrap = document.getElementById("__syBtns");
    if (wrap) { wrap.innerHTML = ""; paintButtons(wrap, rules); }
    return;
  }

  const bar = el("div", [
    "position:fixed", "right:min(20px,3vw)", "bottom:min(24px,3vh)", "z-index:2147483647",
    "display:flex", "flex-direction:column",
    "padding:16px 18px", "border-radius:20px",
    "font:500 14.5px -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif",
    "color:var(--syText,#e8edf6)", "user-select:none", "max-width:min(760px,94vw)",
    "width:380px", "box-sizing:border-box",
    "pointer-events:none", "cursor:move",
  ].join(";"));
  bar.id = "__syBar";
  bar.dataset.ver = SY_VER;
  bar.style.setProperty("--syAlpha", String(alpha));

  /* 背景层：深色底 + 模糊都在这一层，透明度只作用在这里 */
  const bg = el("div", [
    "position:absolute", "inset:0", "border-radius:20px", "z-index:0",
    "pointer-events:none",
    "background:rgba(16,19,26,var(--syAlpha,.92))",
    "backdrop-filter:blur(22px)",
    "-webkit-backdrop-filter:blur(22px)",
    "border:1px solid rgba(255,255,255,.12)",
    "box-shadow:0 14px 40px rgba(0,0,0,.5),inset 0 1px 0 rgba(255,255,255,.09)",
  ].join(";"));
  bar.appendChild(bg);

  /* 右下角缩放柄：宽度可以拖，但不会再因为字幕长短自己变 */
  const rs = el("div",
    "position:absolute;right:3px;bottom:3px;width:14px;height:14px;z-index:3;" +
    "cursor:nwse-resize;pointer-events:auto;border-radius:3px;opacity:.5;" +
    "background:repeating-linear-gradient(135deg,rgba(255,255,255,.75) 0 1.5px,transparent 1.5px 4px)", "");
  rs.dataset.nodrag = "1";
  rs.title = "拖动调整插件宽度";
  rs.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const startW = bar.getBoundingClientRect().width;
    const startX = e.clientX;
    const move = (ev) => {
      const w = Math.min(760, Math.max(300, startW + (ev.clientX - startX)));
      bar.style.width = w + "px";
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      try {
        chrome.storage.local.set({ sy_bar_w: Math.round(bar.getBoundingClientRect().width) });
      } catch (err) {}
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  });
  bar.appendChild(rs);

  /* 内容层：文字、按钮、字幕都在上面，无论背景多透都清晰 */
  const inner = el("div", "position:relative;z-index:1;pointer-events:auto;display:flex;flex-direction:column;gap:10px;" +
    "min-height:0;max-height:calc(100dvh - 64px);overflow-y:auto;overscroll-behavior:contain");
  bar.appendChild(inner);

  /* 第一行：状态灯 + 拾音 + 按钮 + 设置 + 折叠 */
  const row1 = el("div", "display:flex;align-items:center;gap:8px;flex-wrap:wrap");

  dotEl = el("span", "width:8px;height:8px;border-radius:50%;background:#25f4ee;box-shadow:0 0 10px #25f4ee;flex:none");
  row1.appendChild(dotEl);

  row1.appendChild(el("span", "font-size:15px;font-weight:700;color:var(--syText,#fff);letter-spacing:.6px", "拾音"));

  /* 规则按钮独立成块：规则多了自动左右两列，不再和标题挤在一行 */
  const wrap = el("div",
    "display:grid;grid-template-columns:repeat(auto-fit,minmax(min(135px,100%),1fr));gap:8px;" +
    "width:100%;box-sizing:border-box");
  wrap.id = "__syBtns";
  paintButtons(wrap, rules);

  /* 复制字幕：单击复制最近一句，Shift/右键复制本次全部 */
  const cpBtn = el("span",
    "padding:8px 10px;border-radius:10px;cursor:pointer;font-size:12px;font-weight:600;" +
    "color:var(--syText2,#8b97ab);background:var(--sySurf,rgba(255,255,255,.06));line-height:1",
    "复制");
  cpBtn.dataset.nodrag = "1";
  cpBtn.title = "点一下复制最近一句 · Shift 点或右键复制本次全部";
  cpBtn.onclick = (e) => copyLyric(e && e.shiftKey ? "all" : "last");
  cpBtn.oncontextmenu = (e) => { e.preventDefault(); copyLyric("all"); };
  row1.appendChild(cpBtn);

  const gear = el("span",
    "padding:8px 10px;border-radius:10px;cursor:pointer;font-size:14px;color:var(--syText2,#8b97ab);background:var(--sySurf,rgba(255,255,255,.06));line-height:1",
    "⚙");
  gear.onclick = async () => {
    const on = panelEl.style.display === "none";
    panelEl.style.display = on ? "flex" : "none";
    if (on) {
      await refreshRuleData();
      renderRuleEditor();
    }
  };
  gear.dataset.nodrag = "1";
  row1.appendChild(gear);

  const fold = el("span",
    "padding:8px 10px;border-radius:10px;cursor:pointer;font-size:14px;color:var(--syText2,#8b97ab);background:var(--sySurf,rgba(255,255,255,.06));line-height:1",
    "—");
  fold.onclick = () => {
    bar.style.display = "none";
    const mini = el("div",
      "position:fixed;right:0;top:200px;z-index:2147483647;padding:12px 7px;" +
      "border-radius:12px 0 0 12px;background:rgba(16,19,26,.9);color:#25f4ee;" +
      "font:700 12px -apple-system,sans-serif;cursor:pointer;box-shadow:0 8px 20px rgba(0,0,0,.4)",
      "拾音");
    mini.id = "__syMini";
    mini.onclick = () => { mini.remove(); bar.style.display = "flex"; };
    document.body.appendChild(mini);
  };
  fold.dataset.nodrag = "1";
  row1.appendChild(fold);
  inner.appendChild(row1);
  const metrics = el("div", "display:grid;gap:3px;font-size:12px;font-variant-numeric:tabular-nums;" +
    "line-height:1.5;overflow-wrap:anywhere;color:var(--syText,#e8edf6)");
  const clock = el("div", "", "");
  clock.id = "__syClock";
  const counts = el("div", "", "识别 — 字 · 命中率 —");
  counts.id = "__syCounts";
  counts.title = "有关键词匹配的识别段数 ÷ 总识别段数";
  const triggers = el("div", "", "最近触发词 —");
  triggers.id = "__syTriggers";
  const actionResult = el("div", "font-weight:600", "执行结果 —");
  actionResult.id = "__syActionResult";
  actionResult.setAttribute("aria-live", "polite");
  const resultRow = el("div", "display:flex;gap:6px;align-items:baseline;white-space:nowrap;overflow-x:auto");
  resultRow.append(triggers, actionResult);
  metrics.append(clock, counts, resultRow);
  if (isLiveConsole) {
    const identityRow = el("div", "display:flex;align-items:center;gap:8px;flex-wrap:wrap");
    const identity = el("span", "", "抖音 · 身份未识别 · 店铺未绑定");
    identity.id = "__syIdentity";
    const bind = el("button", "font:inherit;cursor:pointer", "绑定当前店铺");
    bind.type = "button";
    bind.onclick = () => showLiveIdentity(true);
    identityRow.append(identity, bind);
    metrics.append(identityRow);
  }
  inner.appendChild(metrics);
  inner.appendChild(wrap);

  // 字幕关掉时，实时文字回落成控制条里的一行，不让它彻底消失
  inlineEl = el("div",
    "display:none;max-width:100%;font-size:13.5px;line-height:1.5;" +
    "color:var(--syText,#e8edf6);opacity:.92;white-space:nowrap;" +
    "overflow:hidden;text-overflow:ellipsis;min-width:0;width:100%;box-sizing:border-box", "");
  inlineEl.id = "__syInline";
  inner.appendChild(inlineEl);

  /* 实时字幕：不再是控制条里的一行，而是独立悬浮歌词层（不接收点击，绝不挡页面按钮） */
  subEl = el("div",
    "display:none;flex-direction:column;align-items:center;" +
    "position:fixed;left:50%;top:78%;transform:translate(-50%,-50%);" +
    "width:min(94vw,1400px);box-sizing:border-box;" +
    "z-index:2147483646;pointer-events:none;text-align:center;user-select:none;" +
    "background:transparent;border:none;box-shadow:none", "");
  subEl.id = "__syLyric";
  subEl.dataset.ver = SY_VER;
  subTxt = el("div", "position:relative;width:100%;overflow:hidden;display:flex;background:transparent", "");
  subTxt.id = "__syLyView";
  const lyRoll = el("div", "position:relative;flex:none;width:max-content;will-change:transform", "");
  lyRoll.id = "__syLyRoll";
  subTxt.appendChild(lyRoll);
  new ResizeObserver(() => { if (subTxt?.contains(lyRoll)) lyLayout(); }).observe(subTxt);
  subEl.appendChild(subTxt);

  /* 设置面板：所有分组统一 12px 节奏，不再东一块 margin 西一块 margin */
  panelEl = el("div",
    "display:none;flex-direction:column;gap:12px;padding:12px 4px 4px;" +
    "border-top:1px solid rgba(255,255,255,.08);margin-top:4px;" +
    "max-height:min(66vh,720px);overflow-y:auto;overscroll-behavior:contain",
    "");
  statusEl = el("div", "font-size:12px;color:var(--syText2,#8b97ab)", "");
  panelEl.appendChild(statusEl);

  const mkBtn = (text, onClick) => {
    const b = el("button",
      "padding:5px 10px;margin-right:0;border-radius:8px;border:1px solid var(--syLine,rgba(255,255,255,.14));" +
      "background:var(--sySurf,rgba(255,255,255,.07));color:var(--syText,#e8edf6);font-size:12px;cursor:pointer",
      text);
    b.onclick = onClick;
    return b;
  };

  const listenBtn = mkBtn("开始监听", async () => {
    listenBtn.disabled = true;
    await send({ type: "setlisten", on: !(cur.listening !== false) });
    await sleep(700);
    listenBtn.disabled = false;
  });
  listenBtn.id = "__syListen";
  listenBtn.style.fontWeight = "700";
  const topRow = el("div", "display:flex;align-items:center;gap:8px;flex-wrap:wrap");
  topRow.appendChild(listenBtn);
  panelEl.appendChild(topRow);
  topRow.appendChild(mkBtn("字幕 开/关", () => {
    showSub = !showSub;
    applyStatus();
  }));
  if (isLiveConsole) {
    const reviewRow = el("div", "display:flex;flex-wrap:wrap;gap:8px;align-items:center");
    const reviewToggle = mkBtn("开始记录直播", async (event) => {
      if (!event.isTrusted) return;
      reviewToggle.disabled = true;
      try {
        const result = reviewActive
          ? await send({ type: "review_finish", id: reviewActive.id, metrics: readTraffic() })
          : await send({ type: "review_start", metrics: readTraffic() });
        if (!result.ok) {
          showTip(result.error || "无法连接拾音。", 4200);
          return;
        }
        renderReviewState(result.active);
        if (result.id) {
          reviewLink.href = "http://127.0.0.1:53388/ui/review.html?id=" + result.id;
          showTip("指导文档已生成，点击「直播复盘与话术库」查看。", 4500);
        }
      } finally {
        reviewToggle.disabled = false;
      }
    });
    reviewToggle.id = "__syReviewToggle";
    const reviewLink = el("a", "font-size:12px;color:var(--syText,#e8edf6)", "直播复盘与话术库");
    reviewLink.href = "http://127.0.0.1:53388/ui/review.html";
    reviewLink.target = "_blank";
    reviewLink.rel = "noopener";
    reviewRow.append(reviewToggle, reviewLink);
    panelEl.appendChild(reviewRow);
  }
  // 字幕样式整组折叠：调好就收起来，面板平时只留监听和规则
  const lyricHead = el("div",
    "display:flex;align-items:center;gap:8px;cursor:pointer;padding:2px 0;user-select:none", "");
  const lyricTitle = el("span",
    "font-size:12.5px;font-weight:700;color:var(--syText,#e8edf6)", "字幕样式");
  const lyricBrief = el("span",
    "flex:1;min-width:0;text-align:right;font-size:11.5px;color:var(--syText2,#8b97ab);" +
    "white-space:nowrap;overflow:hidden;text-overflow:ellipsis", "");
  lyricBrief.id = "__syLyricBrief";
  const lyricArrow = el("span", "font-size:11px;color:var(--syText2,#8b97ab)", "▸");
  lyricHead.appendChild(lyricTitle);
  lyricHead.appendChild(lyricBrief);
  lyricHead.appendChild(lyricArrow);

  const lyricGroup = el("div", "display:none;flex-direction:column;gap:10px", "");

  const refreshLyricBrief = () => {
    const f = (LYRIC_FONTS.find((it) => it[0] === lyricStyle.font) || ["", "系统默认"])[1];
    lyricBrief.textContent = f + " · " + lyricStyle.size + "px · " + lyricStyle.color;
  };
  let lyricHideTimer = null;
  const openLyricGroup = (on) => {
    lyricGroup.style.display = on ? "flex" : "none";
    lyricArrow.textContent = on ? "▾" : "▸";
    if (lyricHideTimer) { clearTimeout(lyricHideTimer); lyricHideTimer = null; }
  };
  const lyricTouched = () => {
    refreshLyricBrief();
    if (lyricHideTimer) clearTimeout(lyricHideTimer);
    lyricHideTimer = setTimeout(() => openLyricGroup(false), 2600);
  };
  lyricHead.onclick = () => openLyricGroup(lyricGroup.style.display === "none");
  refreshLyricBrief();
  panelEl.appendChild(lyricHead);
  panelEl.appendChild(lyricGroup);

  // 歌词位置：三档快捷 + 自由拖动（拖动模式平时关着，避免挡页面点击）
  const posRow = el("div", "display:flex;align-items:center;gap:8px;flex-wrap:wrap");
  posRow.appendChild(el("span", "font-size:12.5px;color:var(--syText2,#8b97ab);white-space:nowrap;margin-right:2px", "字幕位置"));
  [["上", { x: 0.5, y: 0.3 }], ["中", { x: 0.5, y: 0.58 }], ["下", { x: 0.5, y: 0.82 }]].forEach(([txt, p]) => {
    const b = mkBtn(txt, () => { setLyricPos(p); lyricTouched(); });
    b.style.marginRight = "4px";
    posRow.appendChild(b);
  });
  const mvBtn = mkBtn("移动字幕", () => setLyricEdit(!lyricEdit));
  mvBtn.style.marginRight = "0";
  mvBtn.style.fontWeight = "700";
  posRow.appendChild(mvBtn);
  lyricGroup.appendChild(posRow);

  /* 字幕样式：字体 / 字号 / 颜色，改完立刻生效并写盘 */
  const fontRow = el("div", "display:flex;align-items:center;gap:8px;flex-wrap:wrap");
  fontRow.appendChild(el("span", "font-size:12.5px;color:var(--syText2,#8b97ab);white-space:nowrap", "字幕字体"));
  const fontSel = document.createElement("select");
  fontSel.style.cssText = "flex:1;min-width:96px;background:var(--sySurf,rgba(255,255,255,.07));" +
    "color:var(--syText,#e8edf6);border:1px solid var(--syLine,rgba(255,255,255,.14));border-radius:8px;" +
    "padding:4px 6px;font-size:12px";
  LYRIC_FONTS.forEach(([v, t]) => {
    const o = document.createElement("option");
    o.value = v;
    o.textContent = t;
    if (v === lyricStyle.font) o.selected = true;
    fontSel.appendChild(o);
  });
  fontSel.onchange = () => {
    lyricStyle.font = fontSel.value;
    applyLyricStyle();
    saveLyricStyle();
    lyricTouched();
  };
  fontRow.appendChild(fontSel);

  const sizeRng = document.createElement("input");
  sizeRng.type = "range";
  sizeRng.min = "20";
  sizeRng.max = "56";
  sizeRng.value = String(lyricStyle.size);
  sizeRng.style.cssText = "width:96px;accent-color:#25f4ee;height:4px;cursor:pointer";
  sizeRng.oninput = () => {
    lyricStyle.size = Number(sizeRng.value);
    applyLyricStyle();
    saveLyricStyle();
    lyricTouched();
  };
  fontRow.appendChild(sizeRng);
  lyricGroup.appendChild(fontRow);

  const colorRow = el("div", "display:flex;align-items:center;gap:8px;flex-wrap:wrap");
  colorRow.appendChild(el("span",
    "font-size:12.5px;color:var(--syText2,#8b97ab);white-space:nowrap;margin-right:2px", "字幕颜色"));
  LYRIC_COLORS.forEach((c) => {
    const sw = document.createElement("span");
    sw.dataset.c = c;
    sw.style.cssText = "width:18px;height:18px;border-radius:50%;cursor:pointer;background:" + c +
      ";border:2px solid " + (c === lyricStyle.color ? "#25f4ee" : "rgba(255,255,255,.25)");
    sw.onclick = () => {
      lyricStyle.color = c;
      Array.from(colorRow.querySelectorAll("span[data-c]")).forEach((x) => {
        x.style.border = "2px solid " + (x.dataset.c === c ? "#25f4ee" : "rgba(255,255,255,.25)");
      });
      applyLyricStyle();
      saveLyricStyle();
      lyricTouched();
    };
    colorRow.appendChild(sw);
  });
  const colorPick = document.createElement("input");
  colorPick.type = "color";
  colorPick.value = /^#[0-9a-f]{6}$/i.test(lyricStyle.color) ? lyricStyle.color : "#ffffff";
  colorPick.style.cssText = "width:26px;height:20px;padding:0;border:none;background:none;cursor:pointer";
  colorPick.oninput = () => {
    lyricStyle.color = colorPick.value;
    applyLyricStyle();
    saveLyricStyle();
    lyricTouched();
  };
  colorRow.appendChild(colorPick);
  lyricGroup.appendChild(colorRow);
  panelEl.appendChild(mkBtn("刷新规则", async () => {
    const r = await send({ type: "rules" });
    const w = document.getElementById("__syBtns");
    if (w) { w.innerHTML = ""; paintButtons(w, r.rules || []); }
  }));

  // 透明度：整条控制条的深浅，写盘保留
  const alphaRow = el("div", "display:flex;align-items:center;gap:10px");
  alphaRow.appendChild(el("span", "font-size:12.5px;color:var(--syText2,#8b97ab);white-space:nowrap", "透明度"));
  const rng = document.createElement("input");
  rng.type = "range";
  rng.min = "35";
  rng.max = "100";
  rng.value = String(Math.round(alpha * 100));
  rng.style.cssText = "flex:1;accent-color:#25f4ee;height:4px;cursor:pointer";
  const pct = el("span", "font-size:12px;color:var(--syText2,#8b97ab);width:38px;text-align:right",
    Math.round(alpha * 100) + "%");
  rng.oninput = () => {
    const a = Number(rng.value) / 100;
    setAlpha(a);
    pct.textContent = rng.value + "%";
  };
  alphaRow.appendChild(rng);
  alphaRow.appendChild(pct);
  panelEl.appendChild(alphaRow);

  /* ---------- 规则：直接在页面上编辑 ---------- */
  injectRuleCss();

  const ruleTitle = el("div",
    "padding-top:12px;border-top:1px solid rgba(127,127,127,.22);display:flex;align-items:center;gap:6px", "");
  ruleTitle.appendChild(el("span",
    "font-size:11.5px;letter-spacing:.6px;color:var(--syText2)", "口令规则"));
  const miniBtnCss = "margin-left:0;padding:0 9px;height:22px;border-radius:7px;" +
    "border:1px solid var(--syLine,rgba(255,255,255,.16));background:transparent;" +
    "color:var(--syText2,#9aa6b8);font-size:11.5px;cursor:pointer;line-height:20px";
  const expBtn = el("button", miniBtnCss, "导出");
  expBtn.style.marginLeft = "auto";
  expBtn.title = "把当前规则存成 JSON 文件，发给别人";
  expBtn.onclick = exportRules;
  const impBtn = el("button", miniBtnCss, "导入");
  impBtn.title = "读取别人给的 JSON 规则文件";
  impBtn.onclick = importRules;
  ruleTitle.appendChild(expBtn);
  ruleTitle.appendChild(impBtn);
  panelEl.appendChild(ruleTitle);

  const ruleBox = el("div", "margin-top:8px");
  ruleBox.id = "__syRules";
  panelEl.appendChild(ruleBox);

  const addBtn = mkBtn("＋ 新增规则", async () => {
    await refreshRuleData();
    ruleData = ruleData || [];
    ruleData.push({
      id: "r" + Date.now(),
      name: "新规则",
      phrases: [],
      keys: [],
      cooldown: 2,
      link: "",
      action: { type: "page_click", value: "" },
    });
    renderRuleEditor(true);
  });
  addBtn.style.marginTop = "4px";
  panelEl.appendChild(addBtn);

  /* 工作流：读取页面 → 给按钮录按键 → 一键生成规则 */
  const scanBtn = mkBtn("📋 读取页面", () => {
    const list = scanPage();
    renderScan(list);
    showTip("扫到 " + list.length + " 个可点按钮", 2400);
  });
  scanBtn.style.marginTop = "4px";
  panelEl.appendChild(scanBtn);

  const scanBox = el("div", "margin-top:8px");
  scanBox.id = "__syScan";
  panelEl.appendChild(scanBox);

  /* 遥控器对接：状态 + 键位绑定，照 SayAll 的映射表来 */
  const remoteBox = el("div", "");
  remoteBox.id = "__syRemote";
  const remoteHead = cel("div", "syRH");
  remoteHead.appendChild(cel("span", "", "遥控器对接"));
  const learnBtn = el("button", miniBtnCss, "学习按键");
  learnBtn.style.marginLeft = "auto";
  learnBtn.title = "点一下，再按遥控器上任意一个键，定位是哪个键";
  learnBtn.onclick = () => learnRemoteKey(learnBtn);
  remoteHead.appendChild(learnBtn);
  remoteBox.appendChild(remoteHead);
  const remoteBody = el("div", "");
  remoteBody.id = "__syRemoteBody";
  remoteBox.appendChild(remoteBody);
  panelEl.appendChild(remoteBox);
  loadRemote();

  inner.appendChild(panelEl);

  const mount = () => {
    if (!document.body) return setTimeout(mount, 300);
    document.body.appendChild(bar);
    if (subEl) document.body.appendChild(subEl);
  };
  mount();
  enableDrag(bar);
  applySavedPos(bar);
  applySavedSize(bar);
  applyLyricPos();
  applyLyricStyle();
  loadLyricStyle();
  bindLyricDrag();
  adaptColors(alpha);
  applyStatus();
  updateSpeechStats();
  const clockTimer = setInterval(() => {
    if (bar.isConnected) updateSpeechClock();
    else clearInterval(clockTimer);
  }, 1000);
}

/* 歌词位置：存成 0~1 的比例，窗口大小变了也不会跑偏；平时点不到，只有"移动字幕"模式才能拖 */
let lyricEdit = false;
let lyricDragging = false;

/* ---------- 字幕样式 + 每行 10 字、最多 2 行的滚动播放 ---------- */
const LYRIC_FONTS = [
  ["", "系统默认"],
  ["'PingFang SC'", "苹方"],
  ["'Heiti SC'", "黑体"],
  ["'Songti SC'", "宋体"],
  ["'Yuanti SC'", "圆体"],
  ["'Kaiti SC'", "楷体"],
  ["'Helvetica Neue'", "Helvetica"],
];
const LYRIC_COLORS = ["#ffffff", "#ffe14d", "#25f4ee", "#ff7ad9", "#ff5a5a", "#7dff9b"];
let lyricStyle = { font: "", color: "#ffffff", size: 34 };
let lyricText = "";
let lyricAnimation = null;

function lyricFontStack() {
  const f = lyricStyle.font;
  return (f ? f + "," : "") + "-apple-system,BlinkMacSystemFont,'PingFang SC','Heiti SC',sans-serif";
}

// 不要投影，只用一圈细描边保证可读：浅色字描黑边、深色字描白边
function lyricStroke(color) {
  let r = 255, g = 255, b = 255;
  const str = String(color || "#ffffff").trim();
  const rgbMatch = str.match(/rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i);
  if (rgbMatch) {
    r = Number(rgbMatch[1]);
    g = Number(rgbMatch[2]);
    b = Number(rgbMatch[3]);
  } else {
    let hex = str.replace(/^#/, "");
    if (hex.length === 3) hex = hex.split("").map((x) => x + x).join("");
    if (/^[0-9a-f]{6}$/i.test(hex)) {
      r = parseInt(hex.slice(0, 2), 16);
      g = parseInt(hex.slice(2, 4), 16);
      b = parseInt(hex.slice(4, 6), 16);
    }
  }
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return lum > 0.55 ? "rgba(0,0,0,.62)" : "rgba(255,255,255,.8)";
}

function lyricLineH() {
  return Math.round(lyricStyle.size * 1.36);
}

function lyStyleLine(d) {
  const H = lyricLineH();
  const color = lyricStyle.color;
  const stroke = lyricStroke(color);
  d.style.cssText =
    "height:" + H + "px;line-height:" + H + "px;white-space:nowrap;text-align:center;" +
    "font-size:" + lyricStyle.size + "px;font-weight:800;letter-spacing:.5px;" +
    "font-family:" + lyricFontStack() + ";" +
    "color:" + color + ";text-shadow:none;" +
    "-webkit-text-stroke:3px " + stroke + ";paint-order:stroke fill;" +
    "background:transparent;will-change:transform,opacity";
  return H;
}

// 字幕窗口固定 15 个汉字宽：短句居中不动，超过就持续往左滚
function lyricWinWidth() {
  const c = lyricWinWidth._ctx || (lyricWinWidth._ctx = document.createElement("canvas").getContext("2d"));
  c.font = "800 " + lyricStyle.size + "px " + lyricFontStack();
  return Math.ceil(c.measureText("拾".repeat(15)).width + 15 * 0.5);
}

function lyLayout() {
  const roll = document.getElementById("__syLyRoll");
  if (!roll || !subTxt || lyLayout.lock) return;
  lyricAnimation?.cancel();
  lyricAnimation = null;
  const win = lyricWinWidth();
  lyLayout.lock = true;
  if (subTxt.style.width !== win + "px") subTxt.style.width = win + "px";
  subTxt.style.justifyContent = "center";
  lyLayout.lock = false;
  const box = subTxt.clientWidth || win;
  const overflow = roll.scrollWidth - box;
  if (overflow <= 0) {
    roll.style.transform = "translateX(0)";
    return;
  }
  // 文字比窗口长：匀速左移，到尾巴停一下，再从头来，一直循环
  const dist = overflow + Math.round(lyricStyle.size * 0.5);
  const moveMs = Math.max(1200, Math.round(dist / 55 * 1000));
  const holdMs = 700;
  const total = holdMs * 2 + moveMs;
  const a = holdMs / total;
  const b = (holdMs + moveMs) / total;
  lyricAnimation = roll.animate(
    [
      { transform: "translateX(0)", offset: 0 },
      { transform: "translateX(0)", offset: a },
      { transform: "translateX(-" + dist + "px)", offset: b },
      { transform: "translateX(-" + dist + "px)", offset: 1 },
    ],
    { duration: total, iterations: Infinity, easing: "linear" },
  );
}

// 折叠标题上的摘要，随字体/字号/颜色实时更新（面板没打开时也不报错）
function updateLyricBrief() {
  const b = document.getElementById("__syLyricBrief");
  if (!b) return;
  const f = (LYRIC_FONTS.find((it) => it[0] === lyricStyle.font) || ["", "系统默认"])[1];
  b.textContent = f + " · " + lyricStyle.size + "px · " + lyricStyle.color;
}

function applyLyricStyle() {
  updateLyricBrief();
  if (!subTxt) return;
  subTxt.style.height = lyricLineH() + "px";
  const roll = document.getElementById("__syLyRoll");
  if (roll) {
    // 用 querySelectorAll 而不是 children，保证滚动中途残留的行也一起上色
    Array.from(document.querySelectorAll("#__syLyRoll .syLyLine")).forEach((d) => lyStyleLine(d));
    lyLayout();
  }
}

function saveLyricStyle() {
  try { chrome.storage.local.set({ sy_lyric_style: lyricStyle }); } catch (e) {}
}

function loadLyricStyle() {
  try {
    chrome.storage.local.get(["sy_lyric_style"], (r) => {
      const s = r && r.sy_lyric_style;
      if (s) {
        lyricStyle = {
          font: typeof s.font === "string" ? s.font : "",
          color: s.color || "#ffffff",
          size: Number(s.size) >= 20 && Number(s.size) <= 64 ? Number(s.size) : 34,
        };
        applyLyricStyle();
      }
    });
  } catch (e) {}
}

const lyHistory = [];

/* 把字幕写进剪贴板：优先 navigator.clipboard，失败退回隐藏 textarea（页面没焦点时也能成） */
function copyLyric(scope) {
  let txt = "";
  if (scope === "all") {
    txt = lyHistory.join("\n").trim();
    if (!txt) txt = (inlineEl && inlineEl.textContent) || "";
  } else {
    txt = (lyHistory[lyHistory.length - 1] || (inlineEl && inlineEl.textContent) || "").trim();
  }
  if (!txt) { showTip("还没有字幕可复制"); return; }
  const done = () => showTip(scope === "all"
    ? "已复制全部 " + lyHistory.length + " 句"
    : "已复制：" + (txt.length > 18 ? txt.slice(0, 18) + "…" : txt));
  const put = (t, ok, fail) => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(t).then(ok).catch(fail);
        return;
      }
    } catch (e) {}
    fail();
  };
  put(txt, done, () => {
    const ta = document.createElement("textarea");
    ta.value = txt;
    ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) {}
    ta.remove();
    if (ok) done(); else showTip("复制失败，请手动选中");
  });
}

function setLyricText(text) {
  const roll = document.getElementById("__syLyRoll");
  if (!roll) return;
  const line = document.createElement("div");
  line.className = "syLyLine";
  line.textContent = String(text || "").replace(/\s+/g, " ").trim();
  if (line.textContent) {
    lyHistory.push(line.textContent);
    while (lyHistory.length > 300) lyHistory.shift();
  }
  lyStyleLine(line);
  roll.replaceChildren(line);
  lyLayout();
}

function setLyricPos(p) {
  if (!subEl || !p) return;
  const x = Math.min(0.97, Math.max(0.03, p.x));
  const y = Math.min(0.97, Math.max(0.05, p.y));
  subEl.style.left = x * 100 + "%";
  subEl.style.top = y * 100 + "%";
  subEl.style.bottom = "auto";
  try { chrome.storage.local.set({ sy_lyric_xy: { x, y } }); } catch (e) {}
}

function applySavedSize(bar) {
  if (!bar) return;
  try {
    chrome.storage.local.get(["sy_bar_w"], (r) => {
      const w = Number(r && r.sy_bar_w);
      if (w >= 300 && w <= 760) bar.style.width = w + "px";
    });
  } catch (e) {}
}

function applyLyricPos() {
  try {
    chrome.storage.local.get(["sy_lyric_xy"], (r) => {
      if (subEl && r && r.sy_lyric_xy) setLyricPos(r.sy_lyric_xy);
    });
  } catch (e) {}
}

function setLyricEdit(on) {
  if (!subEl) return;
  lyricEdit = !!on;
  subEl.style.pointerEvents = on ? "auto" : "none";
  subEl.style.cursor = on ? "move" : "default";
  subEl.style.outline = on ? "2px dashed rgba(37,244,238,.9)" : "none";
  subEl.style.outlineOffset = on ? "9px" : "0";
  subEl.style.background = "transparent";
  subEl.style.borderRadius = "0";
  subEl.style.padding = on ? "10px 18px" : "0";
  if (on) showTip("把字幕拖到想要的位置，松手就记住；再点一次「移动字幕」退出", 5200);
}

function bindLyricDrag() {
  if (!subEl) return;
  subEl.addEventListener("pointerdown", (e) => {
    if (!lyricEdit) return;
    lyricDragging = true;
    try { subEl.setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
    e.stopPropagation();
  });
  subEl.addEventListener("pointermove", (e) => {
    if (!lyricDragging) return;
    const x = Math.min(0.97, Math.max(0.03, e.clientX / window.innerWidth));
    const y = Math.min(0.97, Math.max(0.05, e.clientY / window.innerHeight));
    subEl.style.left = x * 100 + "%";
    subEl.style.top = y * 100 + "%";
    subEl.style.bottom = "auto";
  });
  const end = (e) => {
    if (!lyricDragging) return;
    lyricDragging = false;
    try { subEl.releasePointerCapture(e.pointerId); } catch (err) {}
    setLyricPos({ x: e.clientX / window.innerWidth, y: e.clientY / window.innerHeight });
    // 松手后自动退出拖动模式，免得字幕一直挡着页面点击
    setTimeout(() => { if (lyricEdit) setLyricEdit(false); }, 1500);
  };
  subEl.addEventListener("pointerup", end);
  subEl.addEventListener("pointercancel", end);
}

function flashHit(name, ruleId, link) {
  // 命中口令：对应按钮标红 2 秒，鼠标悬停能看到「命中：xxx」
  const wrap = document.getElementById("__syBtns");
  if (!wrap) return;
  const key = String(name || "");
  const btn = [...wrap.querySelectorAll("button")].find(node =>
    ruleId ? node.dataset.ruleId === String(ruleId) :
      node.dataset.ruleName === key && node.dataset.link === String(link || ""));
  if (!btn) return;
  btn.dataset.hit = "1";
  btn.style.borderColor = "#ff4d4f";
  btn.style.background = "rgba(255,77,79,.20)";
  btn.style.boxShadow = "0 0 0 2px rgba(255,77,79,.45),0 0 16px rgba(255,77,79,.5)";
  btn.title = "命中：" + key;
  clearTimeout(btn.__syHitTimer);
  btn.__syHitTimer = setTimeout(() => {
    delete btn.dataset.hit;
    btn.style.borderColor = "var(--syLine,rgba(255,255,255,.15))";
    btn.style.background = "var(--sySurf,rgba(255,255,255,.08))";
    btn.style.boxShadow = "none";
  }, 2000);
}

async function exportRules() {
  const r = await send({ type: "export_rules", save: true });
  if (!r || !r.ok) {
    showTip((r && r.error) || "导出失败", 2800);
    return;
  }
  if (r.path) {
    // 内容脚本里造 blob 下载会被拦，所以让后端直接写进下载文件夹
    showTip("已导出 " + ((r.data && r.data.rules) || []).length + " 条规则到 下载/" + r.name, 3600);
    return;
  }
  const data = r.data || {};
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "拾音规则.json";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
  showTip("已导出 " + ((data.rules || []).length) + " 条规则", 2600);
}

function importRules() {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = ".json,application/json";
  input.style.display = "none";
  document.body.appendChild(input);
  input.onchange = async () => {
    const file = input.files && input.files[0];
    if (!file) { input.remove(); return; }
    try {
      const data = JSON.parse(await file.text());
      const rules = Array.isArray(data) ? data : data.rules;
      if (!Array.isArray(rules) || !rules.length) throw new Error("文件里没有规则");
      // 覆盖还是合并，让用户当场定：确定=整体替换，取消=合并
      const replace = confirm("导入 " + rules.length + " 条规则。\n\n确定：整体替换现有规则\n取消：合并（同名同链接的覆盖，其余新增）");
      const r = await send({
        type: "import_rules", rules,
        links: (data && data.links) || {}, mode: replace ? "replace" : "merge",
      });
      if (!r || !r.ok) throw new Error((r && r.error) || "导入失败");
      showTip("导入完成：新增 " + r.added + "、更新 " + r.updated + "，共 " + r.total + " 条", 3600);
      await refreshRuleData();
      renderRuleEditor(false);
      const box = document.getElementById("__syBtns");
      if (box) box.dataset.signature = "";
      const rr = await send({ type: "rules" });
      const bar = document.getElementById("__syBtns");
      if (rr && rr.rules && bar) { bar.replaceChildren(); paintButtons(bar, rr.rules); }
    } catch (e) {
      showTip("导入失败：" + (e.message || e), 3600);
    } finally {
      input.remove();
    }
  };
  input.click();
}

/* ---------- 遥控器对接：照 SayAll 的键位表，给每个物理键绑一条规则 ---------- */
let remoteData = null;

const REMOTE_FALLBACK = [
  ["up", "上", "arrowUp", "up"],
  ["down", "下", "arrowDown", "down"],
  ["left", "左", "arrowLeft", "left"],
  ["right", "右", "arrowRight", "right"],
  ["ok", "OK", "returnKey", "enter"],
  ["back", "返回", "deleteBackward", "backspace"],
  ["menu", "菜单", "contextMenu", ""],
  ["home", "首页", "showDesktop", ""],
  ["tv", "TV", "appSwitcher", ""],
  ["volume_up", "音量＋", "volumeUp", "volup"],
  ["volume_down", "音量－", "volumeDown", "voldown"],
  ["power", "电源", "escape", "esc"],
];

function cel(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

async function loadRemote() {
  if (!ruleData) { try { await refreshRuleData(); } catch (e) { /* 规则没读到就先画空列表 */ } }
  const d = await send({ type: "remote_panel" });
  remoteData = d && d.ok ? d : null;
  renderRemote();
}

function renderRemote(hitPhysical) {
  const body = document.getElementById("__syRemoteBody");
  if (!body) return;
  const d = remoteData;
  const keys = d && (d.keys || []).length ? d.keys
    : REMOTE_FALLBACK.map(([id, label, mac, key]) => ({ id, label, mac, key, supported: !!key, rule: null }));
  const rules = ruleData || [];

  const st = cel("div", "sySt");
  const dot = cel("i", "syDot" + (d && d.connected ? " on" : ""));
  st.appendChild(dot);
  let stateText;
  if (!d) stateText = "状态未知（后端没响应）";
  else if (d.native && d.error) stateText = d.error;
  else if (!d.installed) stateText = "蓝牙按键接收器未就绪";
  else if (d.connected) stateText = "已连接 · 小米遥控器" + (d.device ? "（" + d.device + "）" : "");
  else if (d.native && d.input_permission === false) stateText = "请在 macOS 的「输入监控」中允许拾音";
  else stateText = "尚未读到遥控器按键";
  if (d && d.last_key) stateText += " · 最近 " + d.last_key + " " + (d.last_key_ts || "");
  st.appendChild(cel("span", "", stateText));
  body.appendChild(st);

  if (d && d.installed && !d.configured) {
    body.appendChild(cel("div", "syHint", "尚未识别到可用的遥控器按键。"));
  }

  const list = cel("div", "syList");
  keys.forEach((k) => {
    const row = cel("div", "syK" + (k.rule ? " syOn" : "") + (hitPhysical === k.id ? " syHit" : ""));
    row.dataset.physical = k.id;
    row.appendChild(cel("b", "syKC", k.label || k.id));
    row.appendChild(cel("em", "syKN", k.key ? k.key + " · " + (k.mac || "") : "无对应键"));
    const sel = document.createElement("select");
    const opts = [{ v: "", t: "不绑定" }].concat(rules.map((r) => ({
      v: String(r.id || r.name),
      t: (r.link ? "链接" + r.link + "-" : "") + (r.name || "?"),
    })));
    opts.forEach((o) => {
      const op = document.createElement("option");
      op.value = o.v;
      op.textContent = o.t;
      if (k.rule && String(k.rule.id) === o.v) op.selected = true;
      if (!k.rule && o.v === "") op.selected = true;
      sel.appendChild(op);
    });
    sel.disabled = !k.supported;
    if (!k.supported) sel.title = "拾音尚未识别这个按钮";
    sel.onchange = async () => {
      const r = await send({ type: "bind_key", key: k.key, rule_id: sel.value });
      if (!r || !r.ok) { showTip((r && r.error) || "绑定失败", 2600); return; }
      showTip(sel.value ? "已把「" + (k.label || k.id) + "」绑到 " + sel.options[sel.selectedIndex].text : "已解绑「" + (k.label || k.id) + "」", 2200);
      await refreshRuleData();
      await loadRemote();
    };
    row.appendChild(sel);
    list.appendChild(row);
  });
  body.appendChild(list);

  const foot = cel("div", "syHint", "绑好后按遥控器这个键，等于说一遍这条规则的口令。");
  body.appendChild(foot);
}

async function learnRemoteKey(btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "请按遥控器…";
  try {
    const r = await send({ type: "capture_key", timeout: 10 });
    if (!r || !r.ok) { showTip("没收到按键，再试一次", 2600); return; }
    const key = String(r.key || "").toLowerCase();
    const d = remoteData;
    const keys = (d && d.keys && d.keys.length) ? d.keys : REMOTE_FALLBACK.map(([id, label, mac, k]) => ({ id, label, mac, key: k }));
    const hit = keys.find((k) => k.key === key);
    renderRemote(hit ? hit.id : undefined);
    showTip("收到按键「" + (r.label || key) + "」" + (hit ? " → " + hit.label : ""), 2800);
    const row = hit && document.querySelector('#__syRemoteBody .syK[data-physical="' + hit.id + '"]');
    if (row) {
      row.scrollIntoView({ block: "nearest" });
      setTimeout(() => row.classList.remove("syHit"), 2200);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

function paintButtons(wrap, rules) {
  const list = (rules || []).filter((r) => {
    const t = r.type || ((r.action || {}).type);
    return !t || ["page_click", "click", "web_click"].includes(t);
  });
  const signature = JSON.stringify(list.map(r => [r.id, r.name, r.link]));
  if (wrap.dataset.signature === signature && wrap.children.length) return;
  wrap.dataset.signature = signature;
  wrap.replaceChildren();
  if (!list.length) {
    wrap.appendChild(el("span", "font-size:12.5px;color:var(--syText2,#7b8698)", "没有可点的规则"));
    return;
  }
  wrap.style.gridTemplateColumns = list.length > 1
    ? "repeat(2,minmax(0,1fr))"
    : "1fr";
  const even = list.length % 2 === 1;
  list.forEach((r, ri) => {
    const label = (r.link ? "链接" + r.link + "-" : "") + (r.name || "?");
    const b = el("button",
      "padding:9px 10px;border-radius:10px;border:1px solid var(--syLine,rgba(255,255,255,.15));" +
      "background:var(--sySurf,rgba(255,255,255,.08));color:var(--syText,#e8edf6);font-size:14px;font-weight:600;" +
      "line-height:1.3;cursor:pointer;transition:all .15s;width:100%;box-sizing:border-box;" +
      "text-align:center;overflow:hidden;text-overflow:ellipsis;white-space:nowrap",
      label.slice(0, 9));
    /* 规则为奇数时，最后一条横跨两列，避免右下角留空洞 */
    if (even && ri === list.length - 1) b.style.gridColumn = "span 2";
    b.dataset.ruleName = String(r.name || "");
    b.dataset.ruleId = String(r.id || "");
    b.dataset.link = String(r.link || "");
    b.title = label;
    b.onmouseenter = () => {
      if (b.dataset.hit) return;
      b.style.background = "rgba(37,244,238,.18)"; b.style.borderColor = "rgba(37,244,238,.5)";
    };
    b.onmouseleave = () => {
      if (b.dataset.hit) return;
      b.style.background = "var(--sySurf,rgba(255,255,255,.07))"; b.style.borderColor = "var(--syLine,rgba(255,255,255,.14))";
    };
    b.onclick = async () => {
      const old = b.textContent;
      b.disabled = true;
      const response = await send({ type: "click", id: r.id });
      b.textContent = response.ok ? "已排队" : "发送失败";
      if (!response.ok) showTip(response.error || "无法连接拾音", 2500);
      setTimeout(() => { b.textContent = old; b.disabled = false; }, 900);
    };
    wrap.appendChild(b);
  });
}

async function boot() {
  // 先把上次调好的透明度读回来，再画控制条
  alpha = await new Promise((res) => {
    try {
      chrome.storage.local.get(["sy_alpha"], (r) => {
        res(r && typeof r.sy_alpha === "number" ? r.sy_alpha : 0.5);
      });
    } catch (e) { res(0.92); }
  });
  // 每 20 秒给后台发一次心跳：MV3 的 service worker 被杀后靠它复活轮询
  setInterval(() => {
    try { chrome.runtime.sendMessage({ type: "ping" }, () => void chrome.runtime.lastError); } catch (e) {}
  }, 20000);

  // 插件后台刚唤醒时可能还没连上拾音，空结果重试几次
  let r = await send({ type: "rules" });
  for (let i = 0; i < 6 && !(r && r.rules && r.rules.length); i++) {
    await new Promise((res) => setTimeout(res, 1200));
    r = await send({ type: "rules" });
  }
  mountBar((r && r.rules) || []);
  updateSpeechStats(r && r.speechStats);
  if (isLiveConsole) {
    if (!document.hidden) showLiveIdentity();
    document.addEventListener("visibilitychange", () => { if (!document.hidden) showLiveIdentity(); });
    setInterval(() => { if (!document.hidden) showLiveIdentity(); }, 15000);
    send({ type: "review_status" }).then((status) => {
      if (status.ok) renderReviewState(status.active);
    });
  }

  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg.type === "review_state" && isLiveConsole) {
      renderReviewState(msg.active);
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "review_sample" && isLiveConsole) {
      sendResponse(readTraffic());
      return;
    }
    if (msg.type === "live_stats") {
      sendResponse(readLiveStats());
      return;
    }
    if (msg.type === "link_states") {
      sendResponse(readLinkStates());
      return;
    }
    if (msg.type === "status") {
      cur.text = msg.text || "";
      cur.textTs = msg.textTs || "";
      cur.listening = msg.listening;
      updateSpeechStats(msg.speechStats);
      const hit = msg.hit;
      if (hit && hit.seq && hit.seq !== lastHitSeq) {
        lastHitSeq = hit.seq;
        flashHit(hit.rule, hit.rule_id, hit.link);
      }
      if (Array.isArray(msg.rules)) {
        cur.rules = msg.ruleCount != null ? msg.ruleCount : msg.rules.length;
        const w = document.getElementById("__syBtns");
        if (w) paintButtons(w, msg.rules);
      } else {
        cur.rules = msg.rules || 0;
      }
      applyStatus();
      sendResponse({ ok: true });
      return true;
    }
    if (msg.type === "enter_pick") {
      enterPick(msg.kind);
      sendResponse({ ok: true });
      return true;
    }
    if (msg.type === "exit_pick") {
      pickCb = null;
      exitPick();
      sendResponse({ ok: true });
      return true;
    }
    if (msg.type === "exec_ready" || (msg.type === "exec" && msg.item)) {
      if (busy || picking || document.readyState === "loading") {
        sendResponse({ ok: false, retry: true, result: picking ? "页面正在取点" : "页面正在处理其他操作" });
        return true;
      }
      if (msg.type === "exec_ready") {
        sendResponse({ ok: true });
        return true;
      }
      busy = true;
      flashHit(msg.item.name);
      runAction(msg.item).catch(() => {
        paintBad();
        return { ok: false, result: "执行中断，请核对页面状态后再试" };
      }).then(result => {
        busy = false;
        sendResponse(result);
        if (!result.ok) showTip(result.result, 3600);
      });
      return true;
    }
    return false;
  });
}

/* ---------------- 页面取点 ---------------- */

let picking = false;
let pickKind = "step";
let hoverEl = null;
let tipEl = null;
let tipTimer = null;

function showTip(text, ms) {
  if (!tipEl) {
    tipEl = el("div", [
      "position:fixed", "left:50%", "top:18px", "transform:translateX(-50%)",
      "z-index:2147483647", "padding:9px 16px", "border-radius:12px",
      "background:rgba(16,19,26,.94)", "color:#e8edf6",
      "font:600 13px -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif",
      "box-shadow:0 10px 28px rgba(0,0,0,.45)", "border:1px solid rgba(37,244,238,.45)",
      "pointer-events:none", "max-width:min(650px,84vw)", "overflow-wrap:anywhere",
    ].join(";"), "");
    (document.body || document.documentElement).appendChild(tipEl);
  }
  tipEl.textContent = text;
  tipEl.style.display = "block";
  clearTimeout(tipTimer);
  if (ms) tipTimer = setTimeout(() => { tipEl.style.display = "none"; }, ms);
}

function clearHover() {
  if (hoverEl) {
    hoverEl.style.outline = "";
    hoverEl.style.outlineOffset = "";
    hoverEl = null;
  }
}

// 取点时优先落到"真正能点的元素"上：点文字往往点到 span，往上找到 button / a / role=button
function pickTargetOf(node) {
  const target = pickKind === "link" ? rowOf(node) : targetOf(node);
  return target && isEnabled(target) ? target : null;
}

// 生成"唯一且尽量短"的选择器：同一页面重复的元素必须靠 nth-of-type 区分，
// 否则录第二行商品时会永远命中第一行。
function cssPath(node) {
  if (!node || node.nodeType !== 1) return "";
  if (node.id && !/^__sy/.test(node.id)) return "#" + CSS.escape(node.id);

  const seg = (el) => {
    let s = el.tagName.toLowerCase();
    const cls = (el.getAttribute("class") || "").trim().split(/\s+/)
      .filter((c) => c && !/^__sy/.test(c)).slice(0, 2);
    if (cls.length) s += "." + cls.map((c) => CSS.escape(c)).join(".");
    const p = el.parentElement;
    if (!p) return s;
    let same = 0;
    try { same = p.querySelectorAll(":scope > " + s).length; } catch (e) { return s; }
    if (same > 1) {
      const sibs = Array.from(p.children).filter((c) => c.tagName === el.tagName);
      s += ":nth-of-type(" + (sibs.indexOf(el) + 1) + ")";
    }
    return s;
  };

  const parts = [];
  let cur = node, depth = 0;
  while (cur && cur.nodeType === 1 && depth < 7) {
    if (cur.id && !/^__sy/.test(cur.id) && cur !== node) {
      parts.unshift("#" + CSS.escape(cur.id));
      break;
    }
    parts.unshift(seg(cur));
    const path = parts.join(" > ");
    try {
      if (document.querySelectorAll(path).length === 1) return path;
    } catch (e) {}
    cur = cur.parentElement;
    depth++;
  }
  return parts.join(" > ");
}

function pickText(node) {
  const t = (node.innerText || node.value || node.getAttribute("aria-label") ||
    node.getAttribute("title") || "").trim();
  return t.replace(/\s+/g, " ").slice(0, 20);
}

function pickProduct(node) {
  const title = node.querySelector(".goodsTitle,.goodsName,.productTitle,[data-product-title]");
  const text = String(title?.textContent || node.innerText || "").split("\n").map(line => line.trim())
    .find(line => line && !/^(?:\d+|\d+号(?:链接|商品))$/.test(line)) || "";
  const productId = node.getAttribute("data-product-id");
  const selector = productId ? '[data-product-id="' + CSS.escape(productId) + '"]' : cssPath(node);
  return { text: text.slice(0, 80), selector };
}

function onMove(e) {
  const raw = e.target;
  if (!raw || raw.nodeType !== 1) return;
  if (raw.closest("#__syBar") || raw === tipEl) return;
  const t = pickTargetOf(raw);
  if (t === hoverEl) return;
  clearHover();
  if (!t) return;
  hoverEl = t;
  t.style.outline = "2px solid #25f4ee";
  t.style.outlineOffset = "1px";
}

function onClick(e) {
  if (!e.isTrusted) return;
  const raw = e.target;
  if (!raw || raw.nodeType !== 1) return;
  if (raw.closest("#__syBar") || raw === tipEl) return;
  e.preventDefault();
  e.stopPropagation();
  const t = pickTargetOf(raw);
  if (!t) {
    showTip(pickKind === "link" ? "请选有商品信息的商品行" : "请选一个可用的页面按钮", 2400);
    return;
  }
  const { text, selector } = pickKind === "link"
    ? pickProduct(t) : { text: pickText(t), selector: cssPath(t) };
  const cb = pickCb;
  pickCb = null;
  clearHover();
  exitPick();
  if (cb) {
    cb(text, selector);
    showTip("已选中：" + (text || selector), 2200);
    return;
  }
  chrome.runtime.sendMessage({ type: "picked", text, selector });
  showTip("已录入：" + (text || selector), 2600);
}

function onKey(e) {
  if (e.key === "Escape") {
    pickCb = null;
    exitPick();
    chrome.runtime.sendMessage({ type: "picked_cancel" });
    showTip("已取消", 1600);
  }
}

function enterPick(kind = "step") {
  if (picking) exitPick();
  pickKind = kind === "link" ? "link" : "step";
  picking = true;
  document.body.style.cursor = "crosshair";
  document.addEventListener("mousemove", onMove, true);
  document.addEventListener("click", onClick, true);
  document.addEventListener("keydown", onKey, true);
  showTip("点一下你想让拾音操作的那个按钮（Esc 取消）");
}

function exitPick() {
  if (!picking) return;
  picking = false;
  document.body.style.cursor = "";
  document.removeEventListener("mousemove", onMove, true);
  document.removeEventListener("click", onClick, true);
  document.removeEventListener("keydown", onKey, true);
  clearHover();
  if (tipEl) tipEl.style.display = "none";
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}

/* ================= 页面内的规则编辑 ================= */
function esc(v) {
  return String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function splitList(v) {
  return String(v || "").split(/[,，、\s]+/).map((x) => x.trim()).filter(Boolean);
}

function injectRuleCss() {
  if (document.getElementById("__syRuleCss")) return;
  const st = document.createElement("style");
  st.id = "__syRuleCss";
  st.textContent = `
#__syRules .syRule{border:1px solid var(--syLine);border-radius:10px;margin-bottom:7px;background:rgba(127,127,127,.08);overflow:hidden}
#__syRules .syRHead{display:flex;align-items:center;gap:8px;padding:8px 10px;cursor:pointer}
#__syRules .syRKey{font-style:normal;font-size:11px;padding:1px 6px;border-radius:5px;flex:none;
  background:rgba(37,244,238,.12);color:#25f4ee;border:1px solid rgba(37,244,238,.28)}
#__syRules .syKeyRow{display:flex;align-items:center;gap:6px}
#__syRules .syKeyRow input{flex:1;min-width:0}
#__syRules .syKeySrc{flex:none;font-size:11px;padding:2px 7px;border-radius:6px;cursor:pointer;
  border:1px solid var(--syLine);color:var(--syText2)}
#__syRules .syRHead b{font-size:13.5px;font-weight:700;color:var(--syText);flex:none}
#__syRules .syRHead span{flex:1;min-width:0;font-size:11.5px;color:var(--syText2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:right}
#__syRules .syRHead i{font-style:normal;font-size:10.5px;color:var(--syText2);flex:none}
#__syRules .syRBody{display:none;padding:0 10px 10px;flex-direction:column;gap:8px}
#__syRules .syRBody.on{display:flex}
#__syRules label{display:flex;flex-direction:column;gap:4px;font-size:11px;color:var(--syText2)}
#__syRules .syIn{box-sizing:border-box;width:100%;background:rgba(127,127,127,.12);border:1px solid var(--syLine);border-radius:8px;padding:6px 8px;font-size:12.5px;color:var(--syText);outline:none;font-family:inherit;resize:vertical}
#__syRules .syRow{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
#__syRules .syPhrase{display:inline-flex;align-items:center;gap:5px;padding:3px 7px;
  border:1px solid rgba(37,244,238,.45);border-radius:6px;color:var(--syText);overflow-wrap:anywhere}
#__syRules .syPhrase button{border:0;background:transparent;color:var(--syText);cursor:pointer;font-size:16px}
#__syRules .syB{padding:6px 10px;border-radius:8px;border:1px solid var(--syLine);background:var(--sySurf);color:var(--syText);font-size:12px;font-weight:600;cursor:pointer}
#__syRules .syB.syPrimary{background:linear-gradient(180deg,#4bea95,#1da360);color:#04160c;border-color:#17c273}
#__syRules .syB.syDanger{color:#ff8f88;border-color:rgba(255,90,82,.35)}
/* 遥控器对接：状态点 + 键位列表，风格跟规则卡同一套 */
#__syRemote{margin-top:12px;padding-top:12px;border-top:1px solid rgba(127,127,127,.22)}
#__syRemote .syRH{display:flex;align-items:center;gap:6px;margin-bottom:7px}
#__syRemote .syRH span{font-size:11.5px;letter-spacing:.6px;color:var(--syText2)}
#__syRemote .sySt{display:flex;align-items:center;gap:6px;font-size:11.5px;color:var(--syText2);line-height:16px;margin-bottom:8px}
#__syRemote .syDot{flex:none;width:7px;height:7px;border-radius:50%;background:#8b93a1}
#__syRemote .syDot.on{background:#3ddc84;box-shadow:0 0 6px rgba(61,220,132,.75)}
#__syRemote .syHint{font-size:10.5px;color:var(--syText2);opacity:.8;line-height:15px;margin-top:6px}
#__syRemote .syList{display:flex;flex-direction:column;gap:6px}
#__syRemote .syK{display:flex;align-items:center;gap:8px;padding:5px 8px;border-radius:9px;border:1px solid var(--syLine);background:rgba(127,127,127,.07);transition:border-color .16s,box-shadow .16s,background .16s}
#__syRemote .syK.syOn{border-color:rgba(61,220,132,.5);background:rgba(61,220,132,.09)}
#__syRemote .syK.syHit{border-color:#ff5a52;box-shadow:0 0 0 1px rgba(255,90,82,.45),inset 0 0 10px rgba(255,90,82,.3)}
#__syRemote .syKC{flex:none;min-width:44px;height:22px;padding:0 6px;box-sizing:border-box;border-radius:7px;display:flex;align-items:center;justify-content:center;font-size:11.5px;font-weight:700;color:var(--syText);background:rgba(127,127,127,.16);border:1px solid var(--syLine)}
#__syRemote .syKN{flex:1;min-width:0;font-style:normal;font-size:10.5px;color:var(--syText2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#__syRemote select{flex:none;max-width:104px;background:rgba(127,127,127,.14);color:var(--syText);border:1px solid var(--syLine);border-radius:7px;padding:3px 4px;font-size:11px;font-family:inherit;outline:none}
#__syRemote select:disabled{opacity:.45}
#__syRemote select option{background:#1b1f27;color:#e8edf5}
/* 扫描区的按钮不在 #__syRules 里，必须单给一套；否则落到抖音页面的默认按钮样式=白底白字 */
#__syBar .syB{padding:6px 10px;border-radius:8px;border:1px solid var(--syLine,rgba(255,255,255,.16));background:var(--sySurf,rgba(255,255,255,.09));color:var(--syText,#e8edf6);font-size:12px;font-weight:600;cursor:pointer;line-height:1.4}
#__syBar .syB:hover{border-color:rgba(37,244,238,.55)}
#__syBar .syB.syPrimary{background:linear-gradient(180deg,#4bea95,#1da360);color:#04160c;border-color:#17c273}
#__syBar .syB.syDanger{color:#ff8f88;border-color:rgba(255,90,82,.35)}
#__syScan .syScanRow{display:flex;align-items:center;gap:8px;padding:5px 2px;border-bottom:1px solid rgba(127,127,127,.12)}
#__syScan .syScanName{flex:1;min-width:0;font-size:12.5px;color:var(--syText);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#__syScan .syKey{width:86px;flex:none;text-align:center;background:rgba(127,127,127,.12);border:1px solid var(--syLine);border-radius:7px;padding:4px 6px;font-size:12px;color:var(--syText);outline:none;font-family:inherit}
#__syScan .syKey:focus{border-color:#25f4ee;box-shadow:0 0 0 2px rgba(37,244,238,.18)}
#__syScan .syB{margin-top:0}
`;
  (document.head || document.documentElement).appendChild(st);
}

async function refreshRuleData() {
  const r = await send({ type: "rules" });
  ruleData = (r && r.rules) || [];
  ruleLinks = (r && r.links) || {};
  return ruleData;
}

function renderRuleEditor(openAt) {
  const box = document.getElementById("__syRules");
  if (!box) return;
  box.innerHTML = "";
  const empty = (t) => {
    const d = document.createElement("div");
    d.textContent = t;
    d.style.cssText = "font-size:12px;color:var(--syText2);padding:2px 0";
    box.appendChild(d);
  };
  if (!ruleData) return empty("读取中…");
  if (!ruleData.length) return empty("还没有规则，点下面「＋ 新增规则」");
  const openIdx = typeof openAt === "number"
    ? openAt
    : (openAt ? ruleData.length - 1 : -1);
  ruleData.forEach((r, i) => box.appendChild(ruleCard(r, i, i === openIdx)));
}

async function saveRules(openIdx) {
  const before = JSON.stringify(ruleData);
  let r = null;
  try {
    r = await send({ type: "save_rules", rules: ruleData, links: ruleLinks });
  } catch (e) {}
  if (!r || !r.ok) {
    showTip("保存失败：拾音没响应（检查拾音是否在运行）", 3400);
    return false;
  }
  await refreshRuleData();
  renderRuleEditor(typeof openIdx === "number" ? openIdx : undefined);
  const w = document.getElementById("__syBtns");
  if (w) { w.innerHTML = ""; paintButtons(w, ruleData); }
  applyStatus();
  if (JSON.stringify(ruleData) !== before) {
    showTip("服务器没完全接受这次改动，已刷新成服务器版本", 3400);
    return false;
  }
  showTip("已保存", 1500);
  return true;
}

function ruleCard(r, idx, open) {
  const card = document.createElement("div");
  card.className = "syRule";
  const a = r.action || {};
  const isClick = !a.type || a.type === "page_click";
  const phrases = (r.phrases || []).join(",");
  const keys = (r.keys || []).join(",");
  const link = String(r.link || "");
  const steps = isClick ? (a.value || "") : "";
  const linkOpts = ["1", "2", "3", "4", "5"]
    .map((n) => `<option value="${n}"${link === n ? " selected" : ""}>${n} 号链接${ruleLinks[n] ? "（已录）" : ""}</option>`)
    .join("");

  card.innerHTML =
    '<div class="syRHead"><b>' + esc((r.link ? "链接" + r.link + "-" : "") + (r.name || "未命名")) + '</b>' +
    (keys ? '<em class="syRKey">' + esc(keys) +
      (r.key_source === "remote" ? " · 遥控" : r.key_source === "keyboard" ? " · 键盘" : "") + '</em>' : '') +
    '<span>' + esc(phrases || "未设触发词") + '</span>' +
    '<i>' + (open ? "▴" : "▾") + '</i></div>' +
    '<div class="syRBody' + (open ? " on" : "") + '">' +
    '<label>名称<input class="syIn" data-k="name" value="' + esc(r.name || "") + '"></label>' +
    '<label>触发词<input class="syIn" data-k="phrases" placeholder="输入一个词后按回车"></label>' +
    '<div class="syRow syPhraseTags"></div><button type="button" class="syB syAddPhrase">添加触发词</button>' +
    '<label>按键<div class="syKeyRow">' +
    '<input class="syIn" data-k="keys" value="' + esc(keys) + '" placeholder="点「录键」按一下遥控器或键盘">' +
    '<button type="button" class="syB syRecKey">录键</button>' +
    '<span class="syKeySrc"></span></div></label>' +
    '<label>绑定链接<select class="syIn" data-k="link"><option value=""' + (link ? "" : " selected") + '>不绑定</option>' + linkOpts + '</select></label>' +
    '<label>点击步骤<textarea class="syIn" data-k="steps" rows="3" placeholder="开价">' + esc(steps) + '</textarea></label>' +
    '<div class="syRow"><button class="syB syPick">🎯 页面取点</button>' +
    '<button class="syB syLinkPick">🎯 录这条链接</button>' +
    '<span style="flex:1"></span><button class="syB syDanger syDel">删除</button>' +
    '<button class="syB syPrimary sySave">保存</button></div></div>';

  const head = card.querySelector(".syRHead");
  const body = card.querySelector(".syRBody");
  head.onclick = () => {
    const on = body.classList.toggle("on");
    head.querySelector("i").textContent = on ? "▴" : "▾";
  };

  const q = (k) => card.querySelector('[data-k="' + k + '"]');
  // 按键来源：遥控器 / 本地键盘。按一下就录、顺手标好来源，不用跳到 SayAll 去配。
  const keyInput = q("keys");
  const srcTag = card.querySelector(".syKeySrc");
  const paintSrc = () => {
    const on = (keyInput.value || "").trim();
    const src = on ? (r.key_source === "remote" ? "遥控器" : r.key_source === "keyboard" ? "键盘" : "") : "";
    srcTag.textContent = src || (on ? "未标" : "");
    srcTag.style.borderColor = src === "遥控器" ? "rgba(37,244,238,.5)" : "var(--syLine)";
    srcTag.style.color = src === "遥控器" ? "#25f4ee" : "var(--syText2)";
    srcTag.title = "点一下切换：遥控器 → 键盘 → 未标";
  };
  srcTag.onclick = () => {
    r.key_source = r.key_source === "remote" ? "keyboard" : r.key_source === "keyboard" ? "" : "remote";
    paintSrc();
  };
  card.querySelector(".syRecKey").onclick = async () => {
    const btn = card.querySelector(".syRecKey");
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = "按键…";
    const res = await send({ type: "capture_key", timeout: 10 });
    btn.disabled = false;
    btn.textContent = old;
    if (!res || !res.ok) {
      showTip((res && res.error) || "没收到按键，再试一次", 3200);
      return;
    }
    keyInput.value = res.key || "";
    r.key_source = res.remote ? "remote" : "keyboard";
    paintSrc();
    const name = res.label || res.key;
    if (res.owner) showTip("录到「" + name + "」，但这键已被规则「" + res.owner + "」占用", 4200);
    else showTip("录到「" + name + "」· " + (res.remote ? "遥控器" : "键盘"), 2600);
  };
  paintSrc();
  let phraseTags = [...(r.phrases || [])];
  const phraseInput = q("phrases");
  const tagList = card.querySelector(".syPhraseTags");
  const renderTags = () => {
    tagList.replaceChildren(...phraseTags.map((phrase, index) => {
      const tag = el("span", "", phrase);
      tag.className = "syPhrase";
      const remove = el("button", "", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", "移除触发词 " + phrase);
      remove.onclick = () => { phraseTags.splice(index, 1); renderTags(); };
      tag.appendChild(remove);
      return tag;
    }));
  };
  const addPhrases = () => {
    const pending = phraseInput.value.split(/[,，、\n]+/).map(value => value.trim()).filter(Boolean);
    phraseTags = [...new Set([...phraseTags, ...pending])];
    phraseInput.value = "";
    renderTags();
  };
  card.querySelector(".syAddPhrase").onclick = () => { addPhrases(); phraseInput.focus(); };
  phraseInput.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    addPhrases();
  });
  renderTags();

  card.querySelector(".syPick").onclick = () => {
    pickCb = async (text, sel) => {
      // 路径优先：css:选择器 能精确命中最内层按钮；文字只作兜底
      const seg = sel ? ("css:" + sel + (text ? "|" + text : "")) : text;
      if (!seg) return;
      if (!r.action || !r.action.type) r.action = { type: "page_click", value: "" };
      const cur = String(r.action.value || "").trim();
      r.action.value = cur ? cur + "\n" + seg : seg;
      await saveRules(idx);
      showTip("已录入并保存：" + (text || sel), 3000);
    };
    enterPick();
    showTip("点一下页面上的按钮，会自动写进这一步", 4500);
  };

  card.querySelector(".syLinkPick").onclick = () => {
    const no = q("link").value;
    if (!no) { showTip("先在上面选「1 号链接」，再点这里录", 2800); return; }
    pickCb = (text, sel) => {
      ruleLinks[no] = { text: text, selector: sel };
      saveRules();
      showTip(no + " 号链接已录：" + text, 2800);
    };
    enterPick("link");
    showTip("点一下页面上的那张商品卡", 4500);
  };

  card.querySelector(".syDel").onclick = () => {
    ruleData.splice(idx, 1);
    saveRules();
  };

  card.querySelector(".sySave").onclick = () => {
    r.name = q("name").value.trim() || r.name;
    addPhrases();
    r.phrases = phraseTags;
    r.keys = splitList(q("keys").value).map((s) => s.toLowerCase());
    r.key_source = r.key_source || "";
    r.link = q("link").value;
    if (!r.action || !r.action.type) r.action = { type: "page_click", value: "" };
    if (r.action.type === "page_click") r.action.value = q("steps").value;
    saveRules();
  };

  return card;
}

/* ================= 读取页面 → 录按键 → 自动生成规则 ================= */
const KEYMAP = {
  F1: "f1", F2: "f2", F3: "f3", F4: "f4", F5: "f5", F6: "f6",
  F7: "f7", F8: "f8", F9: "f9", F10: "f10", F11: "f11", F12: "f12",
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  Enter: "enter", NumpadEnter: "enter", Escape: "esc", Space: "space",
  Backspace: "backspace", Delete: "delete", Tab: "tab",
  Home: "home", End: "end", PageUp: "pageup", PageDown: "pagedown",
  MediaPlayPause: "mediaplaypause", MediaTrackNext: "medianext",
  MediaTrackPrevious: "mediaprev", AudioVolumeUp: "volup",
  AudioVolumeDown: "voldown", AudioVolumeMute: "mute",
};

function keyName(e) {
  return KEYMAP[e.code] || KEYMAP[e.key] || "";
}

// MacBook 没有实体 F1–F12：把数字行和字母也放进来，直接按 1/2/3 就能绑
for (let i = 0; i <= 9; i++) KEYMAP["Digit" + i] = String(i);
for (const c of "abcdefghijklmnopqrstuvwxyz") KEYMAP["Key" + c.toUpperCase()] = c;
KEYMAP.Numpad0 = "0"; KEYMAP.Numpad1 = "1"; KEYMAP.Numpad2 = "2"; KEYMAP.Numpad3 = "3";
KEYMAP.Numpad4 = "4"; KEYMAP.Numpad5 = "5"; KEYMAP.Numpad6 = "6"; KEYMAP.Numpad7 = "7";
KEYMAP.Numpad8 = "8"; KEYMAP.Numpad9 = "9";

/* 只收"真按钮"：原生控件，或长得像按钮（有底色/边框 + 圆角）的可点块；
   表头、指标切换、纯文字 tab 这类一律不收 */
function looksLikeButton(el, cs) {
  const tag = el.tagName;
  if (tag === "BUTTON" || tag === "INPUT") return true;
  if (tag === "A" && (el.getAttribute("href") || "").trim()) return true;
  if (el.getAttribute("role") === "button") return true;
  if (cs.cursor !== "pointer") return false;
  const r = el.getBoundingClientRect();
  if (r.height < 20 || r.height > 64 || r.width < 36) return false;
  const bg = cs.backgroundColor || "";
  const solidBg = bg && bg !== "transparent" && bg !== "rgba(0, 0, 0, 0)";
  const border = parseFloat(cs.borderTopWidth) > 0 && cs.borderTopStyle !== "none";
  const radius = parseFloat(cs.borderTopLeftRadius) > 2;
  return (solidBg || border) && radius;
}

function scanPage() {
  const out = [];
  const seen = new Set();
  const nodes = document.querySelectorAll(
    'button, a, [role="button"], input[type="button"], input[type="submit"], div, span, li');
  for (const el of nodes) {
    if (out.length >= 80) break;
    if (el.closest("#__syBar")) continue;
    if (el.closest("th, thead")) continue;
    if (!visible(el)) continue;
    const raw = (el.innerText || el.value || "").trim();
    if (!raw || /\n/.test(raw)) continue;
    const t = raw.replace(/\s+/g, " ");
    if (t.length > 16) continue;
    if (/^(每)?\d+\s*(分钟|秒|小时|天)$/.test(t)) continue;
    if (/^\d+(\.\d+)?%?$/.test(t)) continue;
    if (/[¥￥]\s*\d/.test(t)) continue;   // 价格标签不是按钮
    const cs = getComputedStyle(el);
    if (!looksLikeButton(el, cs)) continue;
    // 父容器和子元素文字一样时，只留最内层
    const sameChild = Array.from(el.children).some(
      (c) => (c.innerText || "").trim() === raw);
    if (sameChild) continue;
    if (seen.has(t)) continue;
    seen.add(t);
    out.push({ text: t, selector: cssPath(el) });
  }
  return out;
}

function renderScan(list) {
  const box = document.getElementById("__syScan");
  if (!box) return;
  box.innerHTML = "";
  if (!list.length) {
    const d = document.createElement("div");
    d.textContent = "没扫到可点的按钮（可能是页面还没渲染完）";
    d.style.cssText = "font-size:12px;color:var(--syText2);padding:4px 0";
    box.appendChild(d);
    return;
  }
  list.forEach((it, i) => {
    const row = document.createElement("div");
    row.className = "syScanRow";
    row.dataset.text = it.text;
    row.dataset.sel = it.selector;
    row.innerHTML =
      '<input type="checkbox" checked>' +
      '<span class="syScanName">' + esc(it.text) + '</span>' +
      '<input class="syKey" placeholder="按键" data-key="">';
    const cb = row.querySelector('input[type="checkbox"]');
    const ki = row.querySelector(".syKey");
    ki.onkeydown = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const n = keyName(e);
      if (!n) { showTip("这个键暂不支持：" + (e.key || e.code), 2200); return; }
      ki.value = n.toUpperCase();
      ki.dataset.key = n;
      if (!cb.checked) cb.checked = true;
    };
    ki.onclick = () => ki.focus();
    box.appendChild(row);
  });
  box.appendChild(buildScanActions());
}

function buildScanActions() {
  const bar = document.createElement("div");
  bar.style.cssText = "display:flex;align-items:center;gap:8px;flex-wrap:wrap";
  const gen = document.createElement("button");
  gen.className = "syB syPrimary";
  gen.textContent = "生成规则";
  gen.onclick = generateRules;
  const all = document.createElement("button");
  all.className = "syB";
  all.textContent = "全不选";
  all.onclick = () => {
    const rows = document.querySelectorAll("#__syScan .syScanRow input[type=checkbox]");
    const anyOn = Array.from(rows).some((r) => r.checked);
    rows.forEach((r) => (r.checked = !anyOn));
    all.textContent = anyOn ? "全选" : "全不选";
  };
  bar.appendChild(gen);
  bar.appendChild(all);
  const clr = document.createElement("button");
  clr.className = "syB";
  clr.textContent = "清空列表";
  clr.onclick = () => {
    const box = document.getElementById("__syScan");
    if (box) box.innerHTML = "";
  };
  bar.appendChild(clr);
  return bar;
}

async function generateRules() {
  await refreshRuleData();
  const rows = document.querySelectorAll("#__syScan .syScanRow");
  let added = 0;
  rows.forEach((row) => {
    const cb = row.querySelector('input[type="checkbox"]');
    if (!cb.checked) return;
    const text = row.dataset.text;
    const sel = row.dataset.sel;
    const key = row.querySelector(".syKey").dataset.key || "";
    if (ruleData.some((r) => (r.name || "") === text)) return;
    ruleData.push({
      id: "r" + Date.now() + Math.random().toString(36).slice(2, 6),
      name: text,
      phrases: [text],
      keys: key ? [key] : [],
      cooldown: 2,
      link: "",
      action: { type: "page_click", value: "css:" + sel + "|" + text },
    });
    added++;
  });
  if (!added) { showTip("没有新增：没勾选，或这些按钮已经有同名规则", 2800); return; }
  await saveRules();
  const box = document.getElementById("__syScan");
  if (box) box.innerHTML = "";
  showTip("已生成 " + added + " 条规则，列表已清空", 3000);
}
