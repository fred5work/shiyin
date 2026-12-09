function isVisibleMetric(node) {
  const box = node.getBoundingClientRect();
  const style = getComputedStyle(node);
  return box.width >= 2 && box.height >= 2 &&
    style.visibility !== "hidden" && style.display !== "none" && style.opacity !== "0";
}

function parseMetricNumber(text, money = false) {
  const cleaned = money ? text.trim().replace(/^[¥￥]\s*/, "").replace(/\s*元$/, "") : text.trim();
  const unit = money ? "" : "(?:人|次)?";
  const match = cleaned.match(new RegExp("^(\\d+(?:[,，]\\d{3})*(?:\\.\\d+)?)\\s*([万亿]?)\\s*" + unit + "$"));
  if (!match) return null;
  const number = Number(match[1].replace(/[,，]/g, "")) *
    ({ "": 1, "万": 10_000, "亿": 100_000_000 }[match[2]]);
  if (!Number.isFinite(number) || number > 1_000_000_000) return null;
  return Math.round(money ? number * 100 : number);
}

function readMetricCards(labelsByMetric, { parse = text => parseMetricNumber(text), ignore = "", root = document } = {}) {
  const found = Object.fromEntries(Object.keys(labelsByMetric).map(key => [key, new Set()]));
  for (const node of root.querySelectorAll("span, div, dt, dd, p, strong, label, th, td")) {
    if (node.children.length > 1 || (ignore && node.closest(ignore))) continue;
    const text = node.textContent.trim().replace(/\s+/g, " ");
    if (!text || text.length > 40) continue;
    for (const [metric, labels] of Object.entries(labelsByMetric)) {
      const label = labels.find(name => text.startsWith(name));
      if (!label || !isVisibleMetric(node)) continue;
      const inline = text.slice(label.length).replace(/^[\s:：]+/, "");
      if (inline) {
        const value = parse(inline, metric);
        if (value !== null) found[metric].add(value);
        continue;
      }
      const neighbors = [node.nextElementSibling, node.previousElementSibling];
      if (node.parentElement && node.parentElement.textContent.trim() === text) {
        neighbors.push(node.parentElement.nextElementSibling, node.parentElement.previousElementSibling);
      }
      for (const sibling of neighbors) {
        if (!sibling || !isVisibleMetric(sibling)) continue;
        const value = parse(sibling.textContent, metric);
        if (value !== null) found[metric].add(value);
      }
    }
  }
  return Object.fromEntries(Object.entries(found).filter(([, values]) => values.size === 1)
    .map(([key, values]) => [key, [...values][0]]));
}
