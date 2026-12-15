"use strict";

const byId = id => document.getElementById(id);
const state = { volumes: {}, report: null, result: null, plan: null, scanned: [], mode: "live",
  selected: new Set(), active: "", tab: "usage", fileSort: { preview: "largest", receipt: "largest" },
  loading: true, scanning: false, cleaning: false, pipView: false, previewingPip: false };
const ruleNames = { http: "pip HTTP 缓存", "http-v2": "pip HTTP 缓存", wheels: "pip wheel 缓存", temp: "用户临时文件", squirrel: "Squirrel 安装残留", pip: "pip 缓存", local_temp: "用户临时目录" };
const reasonNames = {
  skipped_access_denied: "拒绝访问", skipped_in_use: "文件占用", skipped_missing: "扫描时消失",
  skipped_changed: "文件已变化", skipped_reparse: "跳过重解析点", skipped_protected: "受保护或身份未确认",
  protected_unverified_updater: "更新器状态未核验", unverified: "复核未完成", failed: "检查失败",
  volume_read_error: "卷信息读取失败", volume_unavailable: "卷无法访问", inventory_incomplete: "目录盘点部分完成",
  preview_incomplete: "规则预览部分完成", discovery_unavailable: "规则路径未找到",
  scan_budget_exhausted: "达到扫描时间上限",
  skipped_not_revalidated: "候选已变化或无法再次核验", skipped_multiple_links: "存在多条硬链接",
  pending_or_recreated: "删除结果未确认",
  protected_checksum_mismatch: "内容校验不一致",
};

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function size(bytes) {
  if (!Number.isFinite(bytes)) return "—";
  for (const [power, unit] of [[4, "TiB"], [3, "GiB"], [2, "MiB"], [1, "KiB"]]) {
    const divisor = 1024 ** power;
    if (bytes >= divisor) return `${(bytes / divisor).toFixed(unit === "TiB" ? 2 : 1)} ${unit}`;
  }
  return `${bytes} B`;
}

function count(value) {
  return Number.isFinite(value) ? value.toLocaleString("zh-CN") : "—";
}

function signedSize(bytes) {
  if (!Number.isFinite(bytes)) return "未测得";
  return bytes === 0 ? size(bytes) : (bytes > 0 ? "+" : "−") + size(Math.abs(bytes));
}

function fillMeter(element, value, total) {
  const percent = total > 0 && Number.isFinite(value) ? Math.max(0, Math.min(100, value / total * 100)) : 0;
  element.firstElementChild.style.width = `${percent}%`;
  if (element.getAttribute("role") === "meter") element.setAttribute("aria-valuenow", Math.round(percent));
}

function createMeter(kind, value, total) {
  const meter = node("div", kind);
  meter.setAttribute("aria-hidden", "true");
  meter.append(node("span"));
  fillMeter(meter, value, total);
  return meter;
}

function notice(message = "", kind = "info") {
  const banner = byId("notice");
  banner.hidden = !message;
  banner.dataset.kind = kind;
  banner.textContent = message;
}

async function request(path, options) {
  const response = await fetch(path, { cache: "no-store", ...options });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "本地服务暂时不可用。");
  return data;
}

function setControls() {
  const busy = state.loading || state.scanning || state.cleaning || state.previewingPip;
  const total = Object.keys(state.volumes).length;
  const selection = state.selected.size;
  byId("selection").textContent = total ? `已选 ${selection} / ${total} 个磁盘` : state.loading ? "等待发现磁盘" : "未发现固定盘";
  byId("refresh").disabled = busy;
  byId("refresh").hidden = state.pipView;
  byId("category-demo-link").hidden = state.mode !== "demo";
  byId("pip-preview").hidden = state.mode === "demo";
  byId("pip-preview").disabled = busy;
  byId("pip-preview").textContent = state.previewingPip ? "正在预览 pip 缓存" : "只读预览 pip 缓存";
  byId("back-to-disks").hidden = !state.pipView;
  byId("back-to-disks").disabled = busy;
  byId("pip-preview-panel").hidden = !state.pipView;
  for (const panel of document.querySelectorAll(".overview, .disks-section, .details-grid")) panel.hidden = state.pipView;
  byId("scan").hidden = state.pipView;
  byId("scan").disabled = busy || selection === 0;
  byId("scan").dataset.busy = String(state.scanning);
  byId("scan-label").textContent = state.scanning ? "正在盘点" : "开始盘点";
  const cleanup = byId("cleanup");
  const sameSelection = selection === state.scanned.length && state.scanned.every(drive => state.selected.has(drive));
  const canClean = Boolean(state.plan && Date.now() < state.plan.expires && sameSelection);
  cleanup.hidden = state.pipView || !state.scanned.length;
  cleanup.disabled = busy || !canClean;
  cleanup.title = canClean ? "清理本轮识别的 pip 缓存，按盘回报实测空间变化" : "请先盘点当前选中的磁盘";
  byId("cleanup-label").textContent = state.cleaning ? "正在清理" : state.mode === "demo" ? "模拟一键清理" : "一键清理";
  byId("scan").className = canClean || state.cleaning ? "secondary" : "primary";
  byId("select-all").disabled = busy || !total;
  byId("select-all").textContent = total && selection === total ? "取消全选" : "全选";
  for (const input of byId("drives").querySelectorAll("input")) {
    input.checked = state.selected.has(input.value);
    input.disabled = busy;
  }
}

function renderTotals() {
  const volumes = Object.values(state.volumes).filter(row => Number.isFinite(row.free_bytes) && Number.isFinite(row.capacity_bytes));
  const total = volumes.reduce((sum, row) => sum + row.capacity_bytes, 0);
  const free = volumes.reduce((sum, row) => sum + row.free_bytes, 0);
  byId("free-total").textContent = volumes.length ? size(free) : "—";
  byId("used-total").textContent = volumes.length ? `已使用 ${size(total - free)}` : state.loading ? "等待读取" : "容量未测得";
  byId("capacity-total").textContent = volumes.length ? `已读到的总容量 ${size(total)}` : "";
  fillMeter(byId("total-meter"), total - free, total);

  const observed = Object.values(state.report?.volumes || {});
  const sized = observed.map(row => row.cleanup_summary?.observed_candidate_logical_bytes).filter(Number.isFinite);
  const limited = observed.some(row => row.status !== "complete" || row.cleanup_summary?.unverified_locations.length);
  const label = limited ? "部分覆盖 · 候选逻辑大小" : "盘点结果 · 候选逻辑大小";
  byId("candidate-total").textContent = sized.length ? size(sized.reduce((sum, bytes) => sum + bytes, 0)) : "—";
  byId("candidate-caption").textContent = observed.length ? sized.length ? label : "候选体积未测得" : "等待盘点";

  const released = Object.values(state.result?.volumes || {});
  const change = released.map(row => row.free_change_bytes).filter(Number.isFinite);
  byId("release-heading").textContent = released.length ? "可用空间净变化" : "实际释放";
  byId("release-total").textContent = change.length ? signedSize(change.reduce((sum, bytes) => sum + bytes, 0)) : "—";
  byId("release-caption").textContent = released.length
    ? state.mode === "demo" ? "演示回执 · 模拟净变化"
      : change.length === released.length ? "清理前后实测" : "部分磁盘的净变化未测得"
    : "本次未执行清理";
}

function setActive(drive) {
  state.active = drive;
  for (const card of byId("drives").children) {
    const active = card.dataset.drive === drive;
    card.dataset.active = String(active);
    card.querySelector("button").setAttribute("aria-pressed", String(active));
  }
  renderDetails();
}

function renderDrives() {
  const list = byId("drives");
  list.replaceChildren();
  for (const [drive, row] of Object.entries(state.volumes)) {
    const card = node("div", "drive");
    card.dataset.drive = drive;
    const top = node("div", "drive-top");
    const title = node("button", "drive-open");
    title.type = "button";
    title.setAttribute("aria-label", `查看 ${drive} 盘详情`);
    const icon = node("span", "drive-icon");
    icon.setAttribute("aria-hidden", "true");
    const text = node("span");
    text.append(node("strong", "", `${drive}:`), node("small", "", "固定磁盘"));
    title.append(icon, text);
    title.addEventListener("click", () => setActive(drive));
    const input = node("input");
    input.type = "checkbox";
    input.value = drive;
    input.setAttribute("aria-label", `盘点 ${drive} 盘`);
    input.addEventListener("change", () => {
      if (input.checked) state.selected.add(drive);
      else state.selected.delete(drive);
      setControls();
    });
    top.append(title, input);

    const space = node("div", "drive-space");
    space.append(node("strong", "", Number.isFinite(row.free_bytes) ? `${size(row.free_bytes)} 可用` : "空间未知"), node("span", "", size(row.capacity_bytes)));
    card.append(top, space, createMeter("usage", Number.isFinite(row.free_bytes) ? row.capacity_bytes - row.free_bytes : undefined, row.capacity_bytes));
    list.append(card);
  }
  setActive(state.active);
}

function renderUsage(entries) {
  const list = byId("detail-rows");
  const maximum = Math.max(0, ...entries.map(entry => entry.logical_bytes));
  if (!entries.length) list.append(node("p", "empty", "本次没有读到可排行的目录或文件。"));
  for (const entry of entries) {
    const row = node("div", "usage-row");
    row.append(node("strong", "", entry.name), node("span", "number", size(entry.logical_bytes)),
      createMeter("row-meter", entry.logical_bytes, maximum));
    list.append(row);
  }
}

function renderEvidence(evidence, receipt) {
  const names = { manifest: "读取了安装清单", cache_layout: "匹配缓存结构", metadata: "仅核对元数据" };
  const panel = node("details", "file-evidence");
  panel.append(node("summary", "", `${receipt ? "盘点时依据" : "判断依据"} · ${names[evidence.kind] || evidence.kind}`));
  const source = node("p", "evidence-source");
  source.append(node("strong", "", "来源 "), node("code", "", evidence.source));
  if (Number.isInteger(evidence.line)) source.append(node("span", "", ` 第 ${evidence.line} 行`));
  const facts = node("ul");
  for (const fact of evidence.facts) facts.append(node("li", "", fact));
  panel.append(source);
  if (evidence.excerpt) panel.append(node("blockquote", "evidence-excerpt", evidence.excerpt));
  panel.append(facts, node("p", "evidence-limit", evidence.limit));
  return panel;
}

function renderFileList(files, sectionType) {
  const receipt = sectionType === "receipt";
  const manual = sectionType === "manual";
  const readOnly = sectionType === "readonly";
  const title = receipt ? "逐文件回执" : manual ? "待复核" : readOnly ? "识别到的缓存文件" : "清理前清单";
  const section = node("section", "file-list");
  const heading = node("div", "file-list-heading");
  heading.append(node("h3", "", title),
    node("span", "", `${count(files.length)} 个文件`));
  section.append(heading, node("p", "", receipt
    ? state.mode === "demo" ? "以下都是示例文件，模拟结果不会动到本机数据。" : "按路径记录删除、跳过和未确认的文件。"
    : manual ? "这些文件留待单独复核，不纳入一键清理。"
      : readOnly ? "展开「判断依据」可查看来源、证据和限制。"
        : "一键清理只复核下面的 pip 缓存。展开「判断依据」可以查看来源和限制。"));
  if (!files.length) return section;

  const search = node("input", "file-search");
  search.type = "search";
  search.placeholder = "搜索文件名或路径";
  search.setAttribute("aria-label", "搜索文件名或路径");
  const toolbar = node("div", "file-toolbar");
  const sortLabel = node("label", "file-sort");
  const sort = node("select");
  sortLabel.append(node("span", "", "排序"), sort);
  const options = [["largest", "大小：从大到小"], ["smallest", "大小：从小到大"], ["path", "完整路径"]];
  if (receipt) options.push(["retained", "未删除优先"]);
  for (const [value, label] of options) {
    const option = node("option", "", label);
    option.value = value;
    sort.append(option);
  }
  const sortContext = sectionType;
  sort.value = state.fileSort[sortContext] || "largest";
  toolbar.append(search, sortLabel);
  const rows = node("ul", "file-rows");
  rows.setAttribute("aria-label", receipt ? "逐文件清理结果" : readOnly ? "缓存文件完整路径" : "清理前完整文件路径");
  const pager = node("div", "file-pager");
  const position = node("span", "", "");
  position.setAttribute("aria-live", "polite");
  const previous = node("button", "quiet", "上一页");
  previous.type = "button";
  const next = node("button", "quiet", "下一页");
  next.type = "button";
  pager.append(position, previous, next);
  section.append(toolbar, rows, pager);

  const pageSize = 10;
  const byPath = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" }).compare;
  let page = 0;
  let ordered = [];
  function resort() {
    state.fileSort[sortContext] = sort.value;
    ordered = [...files].sort((a, b) => {
      if (sort.value === "path") return byPath(a.path, b.path);
      if (sort.value === "retained") {
        const removedLast = Number(a.status === "removed") - Number(b.status === "removed");
        if (removedLast) return removedLast;
      }
      const sizes = sort.value === "smallest" ? a.logical_bytes - b.logical_bytes : b.logical_bytes - a.logical_bytes;
      return sizes || byPath(a.path, b.path);
    });
    page = 0;
    paint();
  }
  function paint() {
    const term = search.value.trim().toLowerCase();
    const matched = term ? ordered.filter(file => file.path.toLowerCase().includes(term)) : ordered;
    const start = page * pageSize;
    const visible = matched.slice(start, start + pageSize);
    rows.replaceChildren();
    for (const file of visible) {
      const row = node("li", "file-entry");
      const filename = file.path.split(/[\\/]/).pop();
      const info = node("div", "file-info");
      info.append(node("strong", "", filename), node("span", "file-path", file.path));
      const results = node("div", "file-result");
      results.append(node("span", "file-size", size(file.logical_bytes)));
      if (receipt) {
        const removed = file.status === "removed";
        const unknown = ["unverified", "pending_or_recreated"].includes(file.status);
        const result = removed ? "已删除" : unknown ? "未确认" : "已保留";
        const badge = node("span", "file-badge", state.mode === "demo"
          ? removed ? "模拟删除" : unknown ? "模拟未确认" : "模拟保留"
          : result);
        badge.dataset.result = removed ? "removed" : unknown ? "unknown" : "retained";
        results.append(badge);
        if (!removed) results.append(node("small", "", reasonNames[file.status] || file.status));
      } else {
        results.append(node("small", "", ruleNames[file.rule] || file.rule));
      }
      row.append(info, results);
      if (file.evidence) row.append(renderEvidence(file.evidence, receipt));
      rows.append(row);
    }
    position.textContent = matched.length
      ? `显示 ${count(start + 1)}–${count(start + visible.length)} / ${count(matched.length)} 个文件`
      : "没有匹配的文件";
    previous.disabled = page === 0;
    next.disabled = start + pageSize >= matched.length;
  }
  search.addEventListener("input", () => { page = 0; paint(); });
  sort.addEventListener("change", resort);
  previous.addEventListener("click", () => { page -= 1; paint(); });
  next.addEventListener("click", () => { page += 1; paint(); });
  resort();
  return section;
}

function renderCandidates(row) {
  const list = byId("detail-rows");
  if (row.automatic_files) {
    list.append(renderFileList(row.automatic_files, "preview"));
  } else {
    list.append(node("p", "empty", "开始盘点后可查看一键清理的逐文件清单。"));
  }
  if (row.review_files?.length) {
    list.append(renderFileList(row.review_files, "manual"));
    return;
  }
  const manual = (row.cleanup_preview?.rule_locations || []).filter(
    rule => ["temp", "squirrel"].includes(rule.rule) && rule.candidate_logical_bytes > 0,
  );
  if (manual.length) list.append(node("h3", "manual-heading", "待复核"));
  for (const match of manual) {
    const item = node("div", "candidate-row");
    item.append(node("strong", "", ruleNames[match.rule] || match.rule),
      node("span", "number", size(match.candidate_logical_bytes)), node("small", "", match.path));
    list.append(item);
  }
}

function renderResult(drive) {
  const pane = byId("detail-rows");
  const row = state.result?.volumes[drive];
  if (!row) {
    pane.append(node("p", "empty", "该磁盘本轮没有执行项。"));
    return;
  }
  const simulated = state.mode === "demo";
  const candidates = state.report?.volumes[drive]?.automatic_files || [];
  const evidence = new Map(candidates.map(file => [file.path, file.evidence]));
  const files = (row.file_results || []).map(file => ({
    ...file, evidence: evidence.get(file.path) || file.evidence,
  }));
  pane.append(renderFileList(files, "receipt"));
  pane.append(node("h3", "manual-heading", "本盘统计"));
  const readings = [
    ["本轮待处理", `${count(row.planned_files)} 项`],
    [simulated ? "模拟删除文件" : "已删除文件", `${count(row.counts.removed || 0)} 项`],
    [simulated ? "模拟删除的逻辑大小" : "已删除文件逻辑大小", size(row.removed_logical_bytes)],
    ["跳过或未确认", `${count(row.skipped_files)} 项`],
    ["可用空间净变化", signedSize(row.free_change_bytes)],
  ];
  for (const [name, value] of readings) {
    const line = node("div", "reading");
    line.append(node("span", "", name), node("strong", "", value));
    pane.append(line);
  }
}

function renderCoverage(row) {
  const pane = byId("coverage-data");
  pane.replaceChildren();
  if (!row) {
    pane.append(node("p", "", "盘点后显示未扫描目录、读取错误和跳过项。"));
    return;
  }
  const coverage = row.coverage;
  const summary = row.cleanup_summary;
  const problems = summary?.unverified_locations || [];
  const complete = row.status === "complete" && row.cleanup_preview?.status === "complete" && !problems.length;
  const mark = node("div", "coverage-result", row.status === "unavailable" ? "该卷不可用" : complete ? "已完成盘点" : "部分覆盖 · 存在未核验范围");
  mark.dataset.complete = String(complete);
  pane.append(mark);
  const readings = [
    ["已读取目录", count(coverage?.directories_listed)],
    ["未扫描目录", count(coverage?.unfinished_directories)],
    ["跳过重解析点", count(coverage?.reparse_points)],
    ["读取错误", coverage ? count(Object.values(coverage.errors).reduce((sum, value) => sum + value, 0)) : "—"],
    ["未核验体积", summary?.unverified_logical_bytes == null && summary ? "未知" : size(summary?.unverified_logical_bytes)],
  ];
  for (const [name, value] of readings) {
    const line = node("div", "reading");
    line.append(node("span", "", name), node("strong", "", value));
    pane.append(line);
  }
  if (problems.length) pane.append(renderIssues(problems));
}

function renderIssues(problems) {
  const issues = node("ul", "issue-list");
  for (const issue of problems) {
    const reasons = Object.entries(issue.reason_counts).map(([key, value]) => `${reasonNames[key] || key}（${value}）`);
    const label = issue.path || ruleNames[issue.rule] || issue.rule || "卷";
    issues.append(node("li", "", `${label} · ${reasons.join("、")}`));
  }
  return issues;
}

function renderDetails() {
  const title = byId("detail-title");
  const caption = byId("detail-caption");
  const pane = byId("detail-rows");
  pane.replaceChildren();
  byId("tab-usage").setAttribute("aria-pressed", String(state.tab === "usage"));
  byId("tab-candidates").setAttribute("aria-pressed", String(state.tab === "candidates"));
  byId("tab-result").hidden = !state.result;
  byId("tab-result").setAttribute("aria-pressed", String(state.tab === "result"));
  title.textContent = state.active ? `${state.active}: 盘点详情` : "盘点详情";
  const row = state.report?.volumes[state.active];
  if (state.tab === "result") {
    const receipt = state.result?.volumes[state.active];
    const action = state.mode === "demo" ? "模拟删除" : "已删除";
    caption.textContent = receipt
      ? `${action} ${count(receipt.counts.removed || 0)} 项 · 保留或未确认 ${count(receipt.skipped_files)} 项`
      : "该磁盘本轮没有执行项";
    renderResult(state.active);
  } else if (!row) {
    caption.textContent = state.active ? "等待所选磁盘的盘点结果" : "选择磁盘后查看";
    pane.append(node("p", "empty", state.active ? "勾选该磁盘，点击「开始盘点」。" : "刷新容量后可选取本地磁盘。"));
  } else {
    caption.textContent = Number.isFinite(row.observed_logical_bytes) ? `本次读到的文件逻辑大小 ${size(row.observed_logical_bytes)}` : "本次无法读取该卷";
    if (state.tab === "usage") renderUsage(row.entries || []);
    else renderCandidates(row);
  }
  renderCoverage(row);
}

async function refresh(initial = false) {
  state.loading = true;
  setControls();
  try {
    const data = await request("/api/volumes");
    state.mode = data.mode;
    const known = Object.keys(data.volumes);
    state.selected = new Set(initial ? known : known.filter(drive => state.selected.has(drive)));
    state.volumes = data.volumes;
    if (initial && data.sample) state.report = data.sample;
    if (!known.includes(state.active)) state.active = known[0] || "";
    const connection = byId("connection");
    connection.dataset.mode = data.mode;
    connection.lastChild.textContent = data.mode === "demo" ? "演示数据" : "仅本机";
    notice(known.length ? "" : "未发现可盘点的固定磁盘。");
    renderDrives();
    renderTotals();
  } catch (error) {
    byId("connection").dataset.mode = "error";
    byId("connection").lastChild.textContent = "连接失败";
    notice(error.message, "error");
  } finally {
    state.loading = false;
    setControls();
  }
}

async function scan() {
  if (state.scanning || state.cleaning || !state.selected.size) return;
  const drives = [...state.selected].sort();
  state.plan = null;
  state.scanning = true;
  setControls();
  notice(`正在只读盘点 ${drives.map(drive => drive + ":").join("、")}，请稍候。`);
  try {
    state.report = await request("/api/inventory", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ drives }),
    });
    state.result = null;
    state.tab = "candidates";
    state.scanned = drives;
    const plan = state.report.cleanup_plan;
    if (plan) {
      state.plan = { ...plan, expires: Date.now() + plan.valid_for_seconds * 1000 };
      setTimeout(() => {
        if (state.plan?.token === plan.token) setControls();
      }, plan.valid_for_seconds * 1000);
    }
    for (const [drive, row] of Object.entries(state.report.volumes)) {
      if (state.volumes[drive]) {
        state.volumes[drive] = { status: row.status, capacity_bytes: row.capacity_bytes, free_bytes: row.free_bytes };
      }
    }
    if (!drives.includes(state.active)) state.active = drives[0];
    renderDrives();
    renderTotals();
    const incomplete = state.report.status !== "complete" || Object.values(state.report.volumes).some(
      row => row.cleanup_summary?.unverified_locations.length,
    );
    const autoCount = plan ? Object.values(plan.targets).reduce((sum, target) => sum + target.files, 0) : 0;
    const reviewCount = Object.values(state.report.volumes).reduce((sum, row) => sum + (row.review_files?.length || 0), 0);
    const scope = autoCount ? `本轮有 ${count(autoCount)} 个 pip 缓存文件可进入清理复核。`
      : "本轮没有可一键处理的 pip 缓存。";
    const reviewNotice = reviewCount ? `另有 ${count(reviewCount)} 个文件待单独复核。` : "";
    notice((incomplete ? "已保留部分盘点结果。" : "本次盘点完成。") + scope + reviewNotice, incomplete ? "error" : "info");
  } catch (error) {
    notice(error.message, "error");
  } finally {
    state.scanning = false;
    setControls();
  }
}

async function previewPip() {
  const caption = byId("pip-preview-caption");
  const results = byId("pip-preview-results");
  state.pipView = true;
  state.previewingPip = true;
  state.plan = null;
  state.scanned = [];
  setControls();
  notice();
  caption.textContent = "正在检查本机 pip 报告的缓存目录。";
  results.replaceChildren();
  try {
    const report = await request("/api/pip-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    caption.textContent = report.cache_root || "来源目录无法确认";
    if (report.status === "unavailable") {
      notice(report.message || "无法预览此 pip 缓存目录。", "error");
    } else {
      const coverage = report.status === "partial" ? "部分覆盖，未核验体积未知。" : "已完成 pip 缓存预览。";
      notice(`${coverage} 已识别逻辑大小 ${size(report.candidate_logical_bytes)}。本次未执行清理。`,
        report.status === "partial" ? "error" : "info");
      results.append(renderFileList(report.files, "readonly"));
    }
    if (report.unverified_locations.length) {
      results.append(node("h3", "manual-heading", "未核验范围"), renderIssues(report.unverified_locations));
    }
  } catch (error) {
    caption.textContent = "预览未完成";
    notice(error.message, "error");
  } finally {
    state.previewingPip = false;
    setControls();
  }
}

async function cleanup() {
  if (!state.plan || byId("cleanup").disabled) return;
  const { token } = state.plan;
  state.plan = null;
  state.cleaning = true;
  setControls();
  notice(state.mode === "demo" ? "正在生成模拟清理回执。" : "正在复核并清理本轮选定的 pip 缓存。");
  try {
    state.result = await request("/api/cleanup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    for (const [drive, row] of Object.entries(state.result.volumes)) {
      if (state.volumes[drive] && Number.isFinite(row.free_after_bytes)) {
        state.volumes[drive].free_bytes = row.free_after_bytes;
      }
    }
    if (!state.result.volumes[state.active]) state.active = Object.keys(state.result.volumes)[0];
    state.tab = "result";
    renderDrives();
    renderTotals();
    const message = state.mode === "demo" ? "模拟清理完成，回执标出了删除与保留的示例文件。"
      : state.result.status === "partial" ? "清理部分完成，逐盘回执列出跳过项。"
        : "清理完成，可查看逐盘回执。";
    notice(message, state.result.status === "partial" ? "error" : "info");
  } catch (error) {
    notice(error.message, "error");
  } finally {
    state.cleaning = false;
    setControls();
  }
}

if (byId("scan")) {
  byId("scan").addEventListener("click", scan);
  byId("pip-preview").addEventListener("click", previewPip);
  byId("back-to-disks").addEventListener("click", () => {
    state.pipView = false;
    notice();
    setControls();
  });
  byId("cleanup").addEventListener("click", cleanup);
  byId("refresh").addEventListener("click", () => refresh());
  byId("select-all").addEventListener("click", () => {
    const drives = Object.keys(state.volumes);
    state.selected = new Set(state.selected.size === drives.length ? [] : drives);
    setControls();
  });
  for (const tab of ["usage", "candidates", "result"]) {
    byId("tab-" + tab).addEventListener("click", () => {
      state.tab = tab;
      renderDetails();
    });
  }
  refresh(true);
}
