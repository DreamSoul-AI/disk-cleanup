"use strict";

const categoryState = { scan: null, result: null, action: "", selected: new Set(), controls: [] };
const mainAction = byId("category-action");
const resultLabels = {
  removed: "模拟删除",
  skipped_changed: "已跳过 · 文件状态改变",
  skipped_in_use: "已跳过 · 文件占用",
  failed: "删除失败 · 保留样本",
  not_selected: "未勾选 · 保留样本",
  review_only: "待复核 · 保留样本",
};

function demoRequest(action, body) {
  return request(`/api/category-demo/${action}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

function demoCheckbox(label) {
  const wrapper = node("label", "category-option-label");
  const input = node("input");
  input.type = "checkbox";
  wrapper.append(input, node("strong", "", label));
  return { wrapper, input };
}

function updateCategoryControls() {
  const { scan, result, action, selected, controls } = categoryState;
  const busy = Boolean(action);
  const choosing = Boolean(scan && !result);
  mainAction.disabled = busy || (choosing && !selected.size);
  mainAction.dataset.busy = String(busy);
  mainAction.dataset.mode = choosing ? "clean" : "scan";
  byId("category-action-label").textContent = action === "scan" ? "正在扫描"
    : action === "execute" ? "正在清理" : choosing ? "模拟一键清理" : result ? "重新扫描" : "扫描";
  byId("category-selection").hidden = !choosing;
  byId("category-results").hidden = !result;

  let estimated = 0;
  let itemCount = 0;
  for (const { panel, amount, caption, options, eligibleBytes, protectedOnly } of controls) {
    let selectedBytes = 0;
    for (const option of options) {
      option.input.checked = selected.has(option.id);
      option.input.disabled = busy || !option.selectable;
      if (option.input.checked) {
        selectedBytes += option.bytes;
        itemCount += option.fileCount;
      }
    }
    estimated += selectedBytes;
    panel.dataset.selected = String(selectedBytes > 0);
    amount.textContent = eligibleBytes ? size(selectedBytes || eligibleBytes) : protectedOnly ? "保留" : "待复核";
    caption.textContent = selectedBytes ? "已选预计释放" : eligibleBytes ? "可选 · 未勾选" : "";
  }
  byId("category-action-summary").textContent = result ? `模拟释放 ${size(result.released_logical_bytes)}`
    : choosing ? `已选 ${count(itemCount)} 项 · 预计 ${size(estimated)}` : "";
}

function setDemoSelection(id, checked) {
  if (checked) categoryState.selected.add(id);
  else categoryState.selected.delete(id);
}

function createAppCard(app) {
  const panel = node("details", "category-app");
  const heading = node("summary", "category-app-heading");
  const icon = node("span", "category-icon", { chrome: "C", edge: "e" }[app.id] || "");
  icon.dataset.icon = app.id;
  icon.setAttribute("aria-hidden", "true");
  const metric = node("span", "category-app-metric");
  const amount = node("strong");
  const caption = node("small");
  metric.append(amount, caption);
  heading.append(icon, node("strong", "category-app-name", app.name), metric);
  const body = node("div", "category-app-body");
  panel.append(heading, body);
  const protectedOnly = app.options.every(option => option.protected);
  return { panel, body, amount, caption, group: app.group, protectedOnly };
}

function applicationsByDataGroup(scan) {
  const rows = [];
  for (const group of scan.data_groups) {
    for (const app of scan.applications) {
      const options = app.options.filter(option => option.data_group === group);
      if (options.length) rows.push({ ...app, group, options });
    }
  }
  return rows;
}

function renderAppGroups(container, cards, bytesFor) {
  const groups = new Map();
  for (const card of cards) {
    if (!groups.has(card.group)) groups.set(card.group, []);
    groups.get(card.group).push(card);
  }

  container.replaceChildren();
  for (const [group, entries] of groups) {
    const section = node("section", "category-app-group");
    const heading = node("h3", "", group);
    heading.id = `${container.id}-group-${container.childElementCount}`;
    section.setAttribute("aria-labelledby", heading.id);
    const apps = node("div", "category-card-list");
    entries.sort((a, b) => bytesFor(b) - bytesFor(a));
    apps.append(...entries.map(({ panel }) => panel));
    section.append(heading, apps);
    container.append(section);
  }
}

function renderCategoryOptions(scan) {
  const list = byId("category-list");
  categoryState.controls = [];
  categoryState.selected.clear();
  for (const app of applicationsByDataGroup(scan)) {
    const card = createAppCard(app);
    const controls = [];
    for (const option of app.options) {
      const line = demoCheckbox(option.name);
      const total = option.files.reduce((sum, file) => sum + file.logical_bytes, 0);
      const item = node("div", "category-option");
      const heading = node("div", "category-file-heading");
      const value = node("span", "category-option-size");
      if (!option.selectable) value.append(node("span", "category-tag", option.protected ? "保留" : "待复核"));
      value.append(node("strong", "", size(total)));
      heading.append(line.wrapper, value);
      const details = node("details", "category-option-files");
      details.append(node("summary", "", `查看 ${option.files.length} 个文件与依据`));
      for (const file of option.files) {
        const row = node("div", "category-sample-file");
        const fileHeading = node("div", "category-file-heading");
        fileHeading.append(node("code", "", file.path), node("strong", "", size(file.logical_bytes)));
        row.append(fileHeading, renderEvidence(file.evidence, false));
        details.append(row);
      }
      item.append(heading, node("p", "category-option-note", option.reason), details);
      card.body.append(item);
      controls.push({ id: option.id, input: line.input, selectable: option.selectable, bytes: total, fileCount: option.files.length });
      setDemoSelection(option.id, option.selectable && option.selected_by_default);
      line.input.addEventListener("change", () => {
        setDemoSelection(option.id, line.input.checked);
        updateCategoryControls();
      });
    }
    const eligibleBytes = controls.reduce((sum, option) => sum + (option.selectable ? option.bytes : 0), 0);
    categoryState.controls.push({ ...card, options: controls, eligibleBytes });
  }
  renderAppGroups(list, categoryState.controls, card => card.eligibleBytes);
}

function renderDemoCoverage(coverage) {
  const pane = byId("category-coverage-list");
  pane.replaceChildren();
  for (const [drive, problems] of Object.entries(coverage)) {
    if (!problems.length) continue;
    pane.append(node("p", "", `${drive}: 存在未核验范围`), renderIssues(problems));
  }
  const details = byId("category-coverage");
  details.hidden = !pane.hasChildNodes();
  details.open = false;
}

function renderDemoResult(result) {
  const filesByRule = new Map();
  for (const row of Object.values(result.volumes)) {
    for (const file of row.files) {
      if (!filesByRule.has(file.rule)) filesByRule.set(file.rule, []);
      filesByRule.get(file.rule).push(file);
    }
  }
  const applications = applicationsByDataGroup(categoryState.scan).map(app => {
    const files = app.options.flatMap(option => filesByRule.get(option.id) || []);
    const released = files.reduce((total, file) => total + (file.status === "removed" ? file.logical_bytes : 0), 0);
    return { app, released };
  });
  const cards = applications.map(({ app, released }) => {
    const card = createAppCard(app);
    const { body, amount, caption } = card;
    const hasSelectableOptions = app.options.some(option => option.selectable);
    amount.textContent = hasSelectableOptions ? size(released) : card.protectedOnly ? "已保留" : "待复核";
    caption.textContent = hasSelectableOptions ? "模拟释放" : "";
    for (const option of app.options) {
      const item = node("div", "category-option");
      item.append(node("strong", "", option.name));
      const files = filesByRule.get(option.id) || [];
      for (const file of [...files].sort((a, b) => b.logical_bytes - a.logical_bytes)) {
        const row = node("div", "category-result-file");
        const heading = node("div", "category-file-heading");
        heading.append(node("code", "", file.path), node("strong", "", size(file.logical_bytes)));
        const label = option.protected && file.status === "review_only" ? "已保留" : resultLabels[file.status] || file.status;
        const badge = node("span", "category-tag", label);
        badge.dataset.status = file.status;
        row.append(heading, badge);
        item.append(row);
      }
      body.append(item);
    }
    return { ...card, released };
  });
  renderAppGroups(byId("category-result-list"), cards, card => card.released);
}

function clearCategoryScan() {
  categoryState.scan = null;
  categoryState.controls = [];
  categoryState.result = null;
  categoryState.selected.clear();
  byId("category-coverage").hidden = true;
}

async function scanCategories() {
  const scan = await demoRequest("scan", {});
  clearCategoryScan();
  categoryState.scan = scan;
  renderCategoryOptions(scan);
  renderDemoCoverage(scan.coverage);
}

async function cleanCategories() {
  const { scan, selected } = categoryState;
  const { token } = await demoRequest("prepare", { scan_id: scan.scan_id, options: [...selected] });
  const result = await demoRequest("execute", { token });
  renderDemoResult(result);
  categoryState.result = result;
}

mainAction.addEventListener("click", async () => {
  if (mainAction.disabled) return;
  const clean = categoryState.scan && !categoryState.result;
  categoryState.action = clean ? "execute" : "scan";
  const hadFocus = document.activeElement === mainAction;
  notice();
  updateCategoryControls();
  try {
    if (clean) await cleanCategories();
    else await scanCategories();
  } catch (error) {
    if (clean) clearCategoryScan();
    notice(error.message, "error");
  } finally {
    categoryState.action = "";
    updateCategoryControls();
    if (hadFocus && !mainAction.disabled) mainAction.focus({ preventScroll: true });
  }
});

updateCategoryControls();
