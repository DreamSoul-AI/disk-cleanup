"use strict";

// This view only calls the isolated category-demo API; it has no live cleanup path.
const ui = { phase: "home", scan: null, selected: new Set(), expanded: new Set(), result: null, busy: false, cancelled: false };
const $ = id => document.getElementById(id);
const make = (tag, className = "", text) => {
  const el = document.createElement(tag);
  el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
};
const bytes = n => n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} GiB` : n >= 1024 ** 2 ? `${(n / 1024 ** 2).toFixed(1)} MiB` : `${n} B`;
const total = option => option.files.reduce((n, f) => n + f.logical_bytes, 0);
const selectedOptions = () => ui.scan.categories.flatMap(c => c.options).filter(o => ui.selected.has(o.id));
const selectedBytes = () => selectedOptions().reduce((n, o) => n + total(o), 0);
const labels = { removed: "模拟已处理", skipped_changed: "已跳过 · 文件变化", skipped_in_use: "已跳过 · 文件占用", failed: "处理失败 · 已保留", not_selected: "未选择 · 已保留", review_only: "待复核 · 已保留" };
function icon(name, large = false) {
  const img = make("img", large ? "large-icon" : "");
  img.src = `/design-${name}.svg`;
  img.alt = "";
  img.width = large ? 72 : name === "chevron" ? 14 : 24;
  img.height = img.width;
  return img;
}
async function api(action, body) {
  const response = await fetch(`/api/category-demo/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "本地演示服务不可用。");
  return data;
}
async function executeStream(token, onEvent) {
  const response = await fetch("/api/category-demo/execute-stream", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }),
  });
  if (!response.ok || !response.body) throw new Error("无法读取处理事件。");
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = "", result = null;
  function consume(line) {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "error") throw new Error(event.error);
    onEvent(event);
    if (event.type === "result") result = event.result;
  }
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let end;
      while ((end = buffer.indexOf("\n")) >= 0) { consume(buffer.slice(0, end)); buffer = buffer.slice(end + 1); }
    }
    buffer += decoder.decode();
    if (buffer.trim()) throw new Error("逐项事件在完整行之前中断。");
    if (!result) throw new Error("处理流未返回完整回执。");
    return result;
  } finally { reader.releaseLock(); }
}
function heading(title, subtitle, action, disabled = false) {
  $("title").textContent = title;
  $("subtitle").textContent = subtitle;
  $("action").textContent = action;
  $("action").disabled = disabled;
}
function inlineDetail(title, children) {
  const details = make("details", "inline-detail");
  details.append(make("summary", "", title), ...children);
  return details;
}
function coverageNote(coverage) {
  if (!coverage.length) return null;
  const reasons = {
    skipped_access_denied: "部分内容没有读取权限",
    skipped_in_use: "部分文件正在被其他程序使用",
    skipped_missing: "检查时部分文件已不存在",
    skipped_changed: "检查过程中部分文件发生了变化",
    skipped_reparse: "为避免重复检查，跳过了指向其他位置的目录链接",
    skipped_multiple_links: "部分文件有多个链接，需要单独确认",
    skipped_protected: "部分内容属于受保护文件",
    scan_budget_exhausted: "本轮扫描时间已用完，部分内容尚未检查",
    inventory_incomplete: "这个位置尚未检查完整",
    preview_incomplete: "部分文件尚未完成确认",
    volume_unavailable: "暂时无法访问这个磁盘",
    volume_read_error: "读取这个磁盘时出现问题",
    failed: "读取部分内容时出现问题",
  };
  const paths = new Set(coverage.map(row => row.path || row.drive));
  const entries = coverage.map(row => {
    const item = make("div", "file");
    const explanation = [...new Set(Object.keys(row.reason_counts || {}).map(reason => reasons[reason] || "部分内容暂时无法确认"))];
    item.append(make("strong", "", row.path ? `${row.drive} 盘的这个位置` : `${row.drive} 盘`));
    if (row.path) item.append(make("code", "", row.path));
    item.append(make("p", "", `原因：${explanation.join("；") || "暂时无法读取完整内容"}。`), make("p", "muted", "未检查的内容不计入可清理容量，也不会被清理；其他已确认的项目可以继续处理。"));
    return item;
  });
  const details = inlineDetail(`有 ${paths.size} 个位置未能完整检查 · 查看说明`, entries);
  details.classList.add("coverage-note");
  return details;
}
function appDetails(app, options) {
  const children = [make("p", "muted", "本次样本的确切文件与依据；选择和展开互不影响。")];
  for (const option of options) {
    const section = make("section", "option");
    const label = make("label");
      const checkbox = make("input");
      checkbox.type = "checkbox";
      checkbox.checked = ui.selected.has(option.id);
      checkbox.disabled = ui.phase !== "selection";
      checkbox.onchange = () => { selectOption(option, checkbox.checked); renderSelection(); };
      label.append(checkbox);
    label.append(make("strong", "", option.name), make("span", "", bytes(total(option))));
    section.append(label, make("p", "muted", option.reason));
    for (const file of option.files) {
      const row = make("div", "file");
      row.append(make("code", "", file.path), make("strong", "", bytes(file.logical_bytes)), make("p", "", file.evidence.facts.join(" ")), make("p", "muted", `来源：${file.evidence.source}`), make("p", "muted", file.evidence.limit));
      section.append(row);
    }
    children.push(section);
  }
  return children;
}
function selectOption(option, checked) {
  if (ui.busy) return;
  if (checked) ui.selected.add(option.id); else ui.selected.delete(option.id);
}
function renderSelection() {
  ui.phase = "selection";
  const runnable = selectedOptions().filter(o => o.selectable).reduce((n, o) => n + total(o), 0);
  heading(`${bytes(selectedBytes())} 已选择`, `已选 ${ui.selected.size} 项 · 可模拟处理 ${bytes(runnable)} · 待复核和个人资料仍保留`, `模拟清理 ${bytes(runnable)}`, !ui.selected.size);
  const content = $("content");
  content.replaceChildren();
  const coverage = Object.entries(ui.scan.coverage).flatMap(([drive, rows]) => rows.map(row => ({ drive, ...row })));
  const note = coverageNote(coverage);
  if (note) content.append(note);
  for (const group of ui.scan.data_groups) {
    const apps = ui.scan.applications.map(app => ({ app, options: app.options.filter(o => o.data_group === group) })).filter(x => x.options.length);
    if (!apps.length) continue;
    apps.sort((a, b) => b.options.reduce((n,o) => n + total(o), 0) - a.options.reduce((n,o) => n + total(o), 0));
    const section = make("section", "group"), title = make("div", "group-heading");
    const canSelect = apps.some(({ options }) => options.some(o => o.selectable));
    title.append(make("h2", "", group), make("span", "", canSelect ? "可重建缓存默认勾选，可自行取消" : "可选择查看，当前规则仍保留；右侧箭头展开依据")); section.append(title);
    for (const { app, options } of apps) {
      const row = make("div", "app-row"), checkbox = make("input");
      checkbox.type = "checkbox";
      checkbox.setAttribute("aria-label", `选择 ${app.name} · ${group}`);
      const eligible = options;
      checkbox.checked = !!eligible.length && eligible.every(o => ui.selected.has(o.id));
      checkbox.indeterminate = eligible.some(o => ui.selected.has(o.id)) && !checkbox.checked;
      checkbox.onchange = () => { eligible.forEach(o => selectOption(o, checkbox.checked)); renderSelection(); };
      const folder = make("span", "folder"); folder.append(icon("folder"));
      const open = make("button", "app-open"); open.setAttribute("aria-label", `展开 ${app.name} · ${group} 详情`);
      const info = make("span", "app-info"); info.append(make("strong", "", app.name === "pip" ? "Python · pip" : app.name), make("small", "", options[0].reason));
      const amount = options.reduce((n,o) => n + total(o), 0);
      const protectedOnly = options.every(o => o.protected);
      const allowed = options.some(o => o.selectable);
      open.append(info, make("span", "metric", bytes(amount)), make("span", "status", !allowed ? protectedOnly ? "保留 · 不执行" : "待复核 · 不执行" : checkbox.checked ? "已选" : "未选择"), icon("chevron"));
      const key = `${app.id}:${group}`, detail = make("div", "app-details");
      detail.id = `details-${app.id}-${ui.scan.data_groups.indexOf(group)}`;
      detail.hidden = !ui.expanded.has(key);
      open.setAttribute("aria-expanded", String(!detail.hidden));
      open.setAttribute("aria-controls", detail.id);
      detail.append(...appDetails(app, options));
      open.onclick = () => { detail.hidden = !detail.hidden; if (detail.hidden) ui.expanded.delete(key); else ui.expanded.add(key); open.setAttribute("aria-expanded", String(!detail.hidden)); };
      row.append(checkbox, folder, open); section.append(row, detail);
    }
    content.append(section);
  }
}
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
function progressView(title, subtitle) {
  heading(title, subtitle, ui.phase === "scan" ? "正在扫描" : "正在清理", true);
  const runnableBytes = ui.scan ? selectedOptions().filter(o => o.selectable).reduce((n, o) => n + total(o), 0) : 0;
  const panel = make("section", "panel"); panel.append(icon("storage", true), make("h2", "", ui.phase === "scan" ? "检查应用缓存与保留资料" : `正在处理 ${bytes(runnableBytes)} 的可执行样本`));
  const track = make("div", "progress-track"); track.setAttribute("role", "progressbar"); track.setAttribute("aria-label", "演示处理进度"); track.setAttribute("aria-valuemin", "0"); track.setAttribute("aria-valuemax", "100"); track.setAttribute("aria-valuenow", "0");
  const fill = make("div", "progress-fill"); track.append(fill);
  const caption = make("p", "progress-caption", "准备中"); caption.setAttribute("aria-live", "polite");
  panel.append(track, caption, make("p", "muted", "仅处理隔离样本；逐项状态来自服务实际事件，样本容量不等于本机释放空间。"));
  if (ui.phase === "clean") {
    const cancel = make("button", "", "取消本次模拟清理"); cancel.onclick = () => { ui.cancelled = true; cancel.disabled = true; caption.textContent = "正在取消，尚未执行样本删除"; }; panel.append(cancel);
  }
  $("content").replaceChildren(panel);
  return (pct, text) => { fill.style.width = `${pct}%`; track.setAttribute("aria-valuenow", String(pct)); caption.textContent = `${pct}% · ${text}`; };
}
function processingList() {
  const panel = make("section", "panel processing-list"), list = make("div", "event-list"), rows = new Map();
  panel.append(make("h2", "", "逐项处理记录"), list);
  for (const option of selectedOptions()) {
    for (const file of option.files) {
      const row = make("div", "file processing-file"), state = make("strong", "", option.selectable ? "等待处理" : "已保留 · 当前规则不执行");
      row.append(state, make("code", "", file.path), make("span", "badge", `${option.name} · ${bytes(file.logical_bytes)}`));
      row.dataset.status = option.selectable ? "pending" : "review_only";
      list.append(row); rows.set(file.path, { row, state, option });
    }
  }
  $("content").append(panel);
  return event => {
    const item = rows.get(event.path);
    if (!item) return;
    item.state.textContent = event.type === "working" ? `正在复核 · ${item.option.name}` : labels[event.status] || event.status;
    item.row.dataset.status = event.type === "working" ? "working" : event.status;
    if (event.type === "working") list.scrollTop = item.row.offsetTop - list.offsetTop;
  };
}
function resultFiles() { return Object.values(ui.result.volumes).flatMap(row => row.files); }
function renderResult() {
  ui.phase = "result";
  const files = resultFiles(), skipped = files.filter(f => !["removed", "not_selected", "review_only"].includes(f.status));
  heading(`模拟已处理 ${bytes(ui.result.released_logical_bytes)}`, `处理完成 · ${skipped.length} 个文件跳过或失败 · 已保存逐项回执`, "重新扫描");
  const content = $("content"); content.replaceChildren();
  const volumes = make("section", "volumes");
  for (const [drive, row] of Object.entries(ui.result.volumes)) { const card = make("div", "volume", `${drive} 盘 · 演示`); card.append(make("strong", "", bytes(row.released_logical_bytes))); volumes.append(card); }
  const panel = make("section", "panel"); panel.append(make("h2", "", "本次结果"), make("p", "", `预估 ${bytes(ui.result.estimated.logical_bytes)} · 模拟已处理逻辑大小 ${bytes(ui.result.released_logical_bytes)}`), make("p", "muted", "本机卷空闲变化：未测量。上面的容量是合成样本的标称容量，不是实际腾出的本机空间。"));
  const actions = make("div", "receipt-actions"), receipt = make("button", "", "查看逐项回执"), download = make("button", "", "下载回执 JSON");
  const receiptDetails = inlineDetail("逐项处理回执", files.map(file => { const row = make("div", "file"); row.append(make("strong", "", `${labels[file.status] || file.status} · ${bytes(file.logical_bytes)}`), make("code", "", file.path)); return row; }));
  receiptDetails.open = true;
  receipt.onclick = () => { receiptDetails.open = !receiptDetails.open; };
  download.onclick = () => { const url = URL.createObjectURL(new Blob([JSON.stringify(ui.result, null, 2)], { type: "application/json" })); const a = make("a"); a.href = url; a.download = "disk-cleanup-demo-receipt.json"; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); };
  actions.append(receipt, download); panel.append(actions, receiptDetails); content.append(volumes, panel);
}
async function run() {
  if (ui.busy || $("action").disabled) return;
  ui.busy = true; ui.cancelled = false; $("notice").hidden = true;
  let executing = false;
  try {
    if (ui.phase !== "selection") {
      ui.scan = null;
      ui.phase = "scan";
      const update = progressView("正在扫描", "仅检查合成的应用样本，不遍历真实磁盘"); update(15, "正在读取演示范围");
      const scan = await api("scan", {}); await pause(500); update(75, "正在核对缓存依据与保护项"); await pause(500);
      ui.scan = scan; ui.result = null; ui.expanded.clear(); ui.selected = new Set(scan.categories.flatMap(c => c.options).filter(o => o.selectable && o.selected_by_default).map(o => o.id)); renderSelection();
    } else {
      const runnable = selectedOptions().filter(o => o.selectable);
      if (!runnable.length) {
        $("notice").textContent = "所选项均为待复核或保留资料，当前规则不执行。这些项没有被删除；可展开查看依据。";
        $("notice").hidden = false;
        return;
      }
      ui.phase = "clean";
      const update = progressView("正在复核并清理", "按本次选择处理，文件变化、占用和失败项保留");
      update(15, "正在生成精确样本清单");
      const showEvent = processingList();
      const plan = await api("prepare", { scan_id: ui.scan.scan_id, options: runnable.map(o => o.id) });
      await pause(900);
      if (ui.cancelled) { await api("cancel", { token: plan.token }); renderSelection(); return; }
      executing = true;
      const cancel = $("content").querySelector("button");
      if (cancel) cancel.disabled = true;
      // No retry: a lost response can mean the one-use plan was already consumed.
      ui.result = await executeStream(plan.token, event => {
        showEvent(event);
        if (event.type === "started") update(0, `0 / ${event.total} 个文件已处理`);
        if (event.type === "working") $("subtitle").textContent = `当前文件：${event.path}`;
        if (event.type === "file") update(Math.round(event.completed / event.total * 100), `${event.completed} / ${event.total} 个文件已处理 · ${labels[event.status] || event.status}`);
      });
      update(100, "处理完成，正在汇总回执"); await pause(700); renderResult();
    }
  } catch (error) {
    $("notice").textContent = executing ? `执行结果未确认：${error.message}。不会自动重复执行；请保留本页并核对服务记录。` : error.message;
    $("notice").hidden = false;
    if (executing) { ui.phase = "unknown"; heading("处理结果待核对", "本次请求可能已执行，禁止自动重试", "结果待核对", true); }
    else if (ui.scan) renderSelection(); else { ui.phase = "home"; heading("暂时无法扫描", "可以重试演示扫描", "重新扫描"); }
  } finally { ui.busy = false; }
}
$("action").onclick = run;
const intro = make("section", "panel"); intro.append(icon("storage", true), make("h2", "", "先看清，再清理"), make("p", "", "扫描结果按用途归类、按应用展开。确认可重建的缓存默认勾选，个人资料和用途不明确的项目保留。"), make("p", "muted", "处理前可以查看每个文件及判断依据。完成后查看逐项回执，清楚知道处理了什么、保留了什么。")); $("content").append(intro);
