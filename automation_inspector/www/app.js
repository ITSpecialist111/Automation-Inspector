"use strict";

const PAGE_SIZE = 50;
const THEME_KEY = "automation-inspector-theme";
const IGNORED_KEY = "automation-inspector-ignored-v1";
const STATUS_LABELS = {
  enabled: "Enabled",
  disabled: "Disabled",
  not_loaded: "Not loaded",
  unavailable: "Unavailable",
  ok: "Healthy",
  missing: "Missing",
  unknown: "Unknown",
  ignored: "Ignored",
};

const state = {
  data: null,
  etag: null,
  lastLoadedAt: null,
  stale: false,
  loading: false,
  displayLimit: PAGE_SIZE,
  toastTimer: null,
  view: "all",
  expanded: new Set(),
  ignored: {},
  error: null,
};

const element = (id) => document.getElementById(id);

function create(tag, options = {}) {
  const item = document.createElement(tag);
  if (options.className) item.className = options.className;
  if (options.text !== undefined && options.text !== null) {
    item.textContent = String(options.text);
  }
  if (options.title) item.title = options.title;
  return item;
}

function addText(parent, text, className) {
  const item = create("span", { className, text });
  parent.append(item);
  return item;
}

function icon(name, className = "") {
  const item = create("span", { className: `icon icon-${name} ${className}`.trim() });
  item.setAttribute("aria-hidden", "true");
  return item;
}

function initializeIgnores() {
  try {
    state.ignored = InspectionState.parseIgnored(window.localStorage.getItem(IGNORED_KEY));
  } catch (_error) {
    state.ignored = {};
  }
}

function toggleIgnored(key, info, entity) {
  state.ignored = InspectionState.toggleIgnored(state.ignored, key, info, entity);
  let persisted = true;
  try {
    window.localStorage.setItem(IGNORED_KEY, JSON.stringify(state.ignored));
  } catch (_error) {
    persisted = false;
  }
  renderPage();
  const selector = `[data-item-key="${CSS.escape(key)}"] [data-ignore-entity="${CSS.escape(entity.id)}"]`;
  (document.querySelector(selector) || element("search-input")).focus();
  showToast(
    persisted
      ? (entity.ignored ? "Finding restored." : "Finding ignored for this configuration.")
      : "Changed for this session only. Browser storage is unavailable.",
    !persisted,
  );
}

function safeDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function formatDate(value) {
  const date = safeDate(value);
  if (!date) return "Never";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function relativeTime(value) {
  const date = safeDate(value);
  if (!date) return "never";
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  const months = Math.floor(days / 30);
  return `${months}mo ago`;
}

function statusClass(status) {
  return Object.hasOwn(STATUS_LABELS, status) ? status : "disabled";
}

function statusBadge(status) {
  return create("span", {
    className: `status-badge ${statusClass(status)}`,
    text: STATUS_LABELS[status] || String(status || "Unknown"),
  });
}

function safeHomeAssistantBase() {
  if (window.location.pathname.includes("/api/hassio_ingress/")) {
    return window.location.origin;
  }
  const configured = state.data?.home_assistant?.frontend_url;
  if (configured) {
    try {
      const url = new URL(configured);
      if (url.protocol === "http:" || url.protocol === "https:") return url.origin;
    } catch (_error) {
      // Fall through to the conventional local Home Assistant endpoint.
    }
  }
  return `${window.location.protocol}//${window.location.hostname}:8123`;
}

function homeAssistantUrl(path) {
  try {
    return new URL(path, safeHomeAssistantBase()).href;
  } catch (_error) {
    return null;
  }
}

function safeDocsUrl(value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    const allowedHosts = new Set([
      "www.home-assistant.io",
      "contributors.home-assistant.io",
      "developers.home-assistant.io",
    ]);
    if (url.protocol === "https:" && allowedHosts.has(url.hostname)) {
      return url.href;
    }
  } catch (_error) {
    return null;
  }
  return null;
}

function link(text, href, className) {
  if (!href) return create("span", { className, text });
  const anchor = create("a", { className, text });
  anchor.href = href;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  return anchor;
}

function showToast(message, isError = false) {
  const toast = element("toast");
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.classList.remove("hidden");
  if (state.toastTimer) window.clearTimeout(state.toastTimer);
  state.toastTimer = window.setTimeout(() => toast.classList.add("hidden"), 5000);
}

function updateThemeButton() {
  const current = document.documentElement.getAttribute("data-theme") || "light";
  const button = element("theme-button");
  button.setAttribute(
    "aria-label",
    current === "dark" ? "Switch to light theme" : "Switch to dark theme",
  );
  button.title = current === "dark" ? "Use light theme" : "Use dark theme";
  button.replaceChildren(icon(current === "dark" ? "sun" : "moon"));
}

function initializeTheme() {
  const parameterTheme = new URLSearchParams(window.location.search).get("scoutTheme");
  if (!parameterTheme) {
    try {
      const saved = window.localStorage.getItem(THEME_KEY);
      if (saved === "light" || saved === "dark") {
        document.documentElement.setAttribute("data-theme", saved);
      }
    } catch (_error) {
      // Storage can be blocked in privacy-oriented iframe configurations.
    }
  }
  updateThemeButton();
}

function toggleTheme() {
  const current = document.documentElement.getAttribute("data-theme") || "light";
  const next = current === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try {
    window.localStorage.setItem(THEME_KEY, next);
  } catch (_error) {
    // A theme change still works for the current page when storage is blocked.
  }
  updateThemeButton();
}

function metricCard(label, value, note, tone = "") {
  const card = create("article", { className: `metric-card ${tone}`.trim() });
  addText(card, label, "metric-label");
  addText(card, value ?? 0, "metric-value");
  addText(card, note, "metric-note");
  return card;
}

const METRIC_SCOPES = {
  all: "Inspected items",
  automation: "Automations",
  script: "Scripts",
  ignored: "Items with ignores",
};
const TARGET_GAP_FIELDS = [
  "missing_devices",
  "missing_areas",
  "missing_floors",
  "missing_labels",
  "missing_excluded_devices",
  "missing_excluded_areas",
  "missing_excluded_floors",
  "missing_excluded_labels",
];

function traceFailed(trace) {
  return Boolean(
    trace && (
      trace.error ||
      (trace.template_errors || []).length ||
      ["error", "failed_max_runs"].includes(trace.script_execution)
    ),
  );
}

function countBy(values) {
  const counts = new Map();
  values.forEach((value) => counts.set(value, (counts.get(value) || 0) + 1));
  return counts;
}

function plural(count, noun) {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function statusBreakdown(items) {
  const counts = countBy(items.map((info) => info.status));
  return ["enabled", "disabled", "unavailable", "not_loaded"]
    .filter((status) => counts.get(status))
    .map((status) => `${counts.get(status)} ${STATUS_LABELS[status].toLocaleLowerCase()}`)
    .join(" · ") || "None inspected";
}

function itemMetricCards(items) {
  const scripts = items.filter((info) => info.item_type === "script").length;
  const entities = items.flatMap((info) => info.entities || []);
  const attention = items.filter((info) => info.issue_count > 0).length;
  const ignored = items.reduce((total, info) => total + info.ignored_count, 0);
  const inactive = state.view === "script"
    ? `${items.filter((info) => info.status === "unavailable").length} unavailable`
    : `${items.filter((info) => !info.loaded).length} not loaded`;
  const unhealthy = entities.filter((entity) => !entity.ok && !entity.ignored).length;
  const compatibility = items
    .flatMap((info) => info.compatibility_issues || [])
    .filter((finding) => finding.severity === "error" || finding.severity === "warning").length;
  const unresolved = items
    .flatMap((info) => info.targets || [])
    .reduce((total, target) => total + TARGET_GAP_FIELDS.reduce((sum, field) => sum + (target[field] || []).length, 0), 0);
  const traceFailures = items.filter((info) => traceFailed(info.trace)).length;
  const breakdown = state.view === "automation" || state.view === "script"
    ? statusBreakdown(items)
    : `${plural(items.length - scripts, "automation")} · ${plural(scripts, "script")}`;
  return [
    metricCard(METRIC_SCOPES[state.view] || METRIC_SCOPES.all, items.length, breakdown),
    metricCard("Need attention", attention, `${ignored} ignored / ${inactive}`, attention ? "danger" : ""),
    metricCard(
      "Dependency issues",
      unhealthy,
      plural(new Set(entities.map((entity) => entity.id)).size, "unique reference"),
      unhealthy ? "danger" : "",
    ),
    metricCard("Compatibility", compatibility, "Errors and deprecations", compatibility ? "warning" : ""),
    metricCard("Unresolved targets", unresolved, "Devices, areas, floors, or labels", unresolved ? "warning" : ""),
    metricCard("Trace failures", traceFailures, "Latest completed runs", traceFailures ? "danger" : ""),
  ];
}

function helperMetricCards() {
  const helpers = state.data?.unreferenced_helpers || [];
  const total = Math.max(Number(state.data?.summary?.helpers) || 0, helpers.length);
  const statuses = countBy(helpers.map((helper) => helper.status));
  const healthy = statuses.get("ok") || 0;
  const disabled = statuses.get("disabled") || 0;
  const unhealthy = helpers.length - healthy - disabled;
  const domains = [...countBy(helpers.map((helper) => String(helper.id).split(".")[0]))]
    .sort((left, right) => right[1] - left[1] || left[0].localeCompare(right[0]));
  return [
    metricCard("Unreferenced helpers", helpers.length, `of ${plural(total, "helper")}`),
    metricCard("Referenced helpers", total - helpers.length, "Used by inspected items"),
    metricCard("Healthy", healthy, "Unreferenced, normal state"),
    metricCard("Unhealthy", unhealthy, "Unavailable, unknown, or missing", unhealthy ? "warning" : ""),
    metricCard("Disabled", disabled, "Disabled in the entity registry"),
    metricCard(
      "Helper types",
      domains.length,
      domains.slice(0, 3).map(([domain, count]) => `${domain} ${count}`).join(" · ") || "None",
    ),
  ];
}

function renderMetrics() {
  const cards = state.view === "helpers"
    ? helperMetricCards()
    : itemMetricCards(viewItems().map(([, info]) => info));
  element("metrics").replaceChildren(...cards);
}

function alertRow(message, tone = "warning") {
  const row = create("div", { className: `alert ${tone}` });
  row.append(icon("circle-alert"), create("span", { text: message }));
  return row;
}

function renderAlerts(extraError = state.error) {
  const stack = element("alert-stack");
  stack.replaceChildren();
  if (extraError) stack.append(alertRow(extraError, "error"));
  if (state.stale) {
    stack.append(
      alertRow(
        "Home Assistant could not be refreshed. Showing the last successful inspection.",
        "warning",
      ),
    );
  }
  const warnings = Array.isArray(state.data?.warnings) ? state.data.warnings : [];
  warnings.slice(0, 5).forEach((warning) => stack.append(alertRow(String(warning))));
  if (warnings.length > 5) {
    stack.append(alertRow(`${warnings.length - 5} additional source warnings were suppressed.`));
  }
}

function updateConnection(error = state.error) {
  const dot = element("connection-dot");
  const label = element("connection-status");
  dot.classList.remove("connected", "error");
  if (error) {
    dot.classList.add("error");
    label.textContent = "Inspection unavailable";
  } else if (state.stale) {
    label.textContent = "Last-known-good inspection";
  } else if (state.data) {
    dot.classList.add("connected");
    label.textContent = "Inspection current";
  } else {
    label.textContent = "Preparing inspection…";
  }
  element("generated-time").textContent = state.data?.generated_at
    ? `Generated ${relativeTime(state.data.generated_at)}`
    : "Waiting for data";
}

function automationSearchText(key, info) {
  const parts = [key, info.friendly_name, info.status, info.config_id, info.mode, info.item_type];
  (info.entities || []).forEach((entity) => {
    parts.push(entity.id, entity.name, entity.state, entity.status);
  });
  (info.compatibility_issues || []).forEach((finding) => {
    parts.push(finding.code, finding.message, finding.current, finding.replacement);
  });
  (info.targets || []).forEach((target) => {
    parts.push(
      target.component,
      ...(target.entity_ids || []),
      ...(target.device_ids || []),
      ...(target.area_ids || []),
      ...(target.floor_ids || []),
      ...(target.label_ids || []),
      ...(target.excluded_entity_ids || []),
      ...(target.excluded_device_ids || []),
      ...(target.excluded_area_ids || []),
      ...(target.excluded_floor_ids || []),
      ...(target.excluded_label_ids || []),
      ...Object.values(target.dynamic_target || {}).flat(),
      ...Object.values(target.dynamic_exclude_target || {}).flat(),
    );
  });
  return parts.filter(Boolean).join(" ").toLocaleLowerCase();
}

function inspectionItems() {
  return [
    ...Object.entries(state.data?.automations || {}),
    ...Object.entries(state.data?.scripts || {}),
  ].map(([key, info]) => [key, InspectionState.withIgnored(state.ignored, key, info)]);
}

function viewItems() {
  return inspectionItems().filter(([, info]) => {
    if (state.view === "all") return true;
    if (state.view === "ignored") return info.ignored_count > 0;
    return info.item_type === state.view;
  });
}

function renderNavigation() {
  const items = inspectionItems();
  const counts = {
    all: items.length,
    automation: Object.keys(state.data?.automations || {}).length,
    script: Object.keys(state.data?.scripts || {}).length,
    ignored: items.reduce((total, [, info]) => total + info.ignored_count, 0),
    helpers: (state.data?.unreferenced_helpers || []).length,
  };
  const countIds = { all: "all-count", automation: "automation-count", script: "script-count", ignored: "ignored-count", helpers: "nav-helper-count" };
  document.querySelectorAll("[data-view]").forEach((button) => {
    const active = button.dataset.view === state.view;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
    element(countIds[button.dataset.view]).textContent = String(counts[button.dataset.view]);
  });
  const titles = { all: "All items", automation: "Automations", script: "Scripts", ignored: "Ignored findings" };
  element("automation-title").textContent = titles[state.view] || "All items";
  element("workspace").classList.toggle("hidden", state.view === "helpers");
}

function daysSince(value) {
  const date = safeDate(value);
  return date ? (Date.now() - date.getTime()) / 86400000 : Number.POSITIVE_INFINITY;
}

function filteredAutomations() {
  const query = element("search-input").value.trim().toLocaleLowerCase();
  const status = element("status-filter").value;
  const run = element("run-filter").value;
  const issuesOnly = element("issues-only").checked;
  const sort = element("sort-filter").value;
  const entries = viewItems().filter(([key, info]) => {
    if (status !== "all" && info.status !== status) return false;
    if (issuesOnly && Number(info.issue_count || 0) === 0) return false;
    const age = daysSince(info.last_triggered);
    if (run === "never" && info.last_triggered) return false;
    if (run === "older" && age <= 30) return false;
    if (!Number.isNaN(Number(run)) && run !== "all" && age > Number(run)) return false;
    return !query || automationSearchText(key, info).includes(query);
  });

  const byName = (left, right) =>
    String(left[1].friendly_name || left[0]).localeCompare(
      String(right[1].friendly_name || right[0]),
      undefined,
      { sensitivity: "base" },
    );
  entries.sort((left, right) => {
    if (sort === "name") return byName(left, right);
    const leftTime = safeDate(left[1].last_triggered)?.getTime() || 0;
    const rightTime = safeDate(right[1].last_triggered)?.getTime() || 0;
    if (sort === "recent") return rightTime - leftTime || byName(left, right);
    if (sort === "oldest") return leftTime - rightTime || byName(left, right);
    return Number(right[1].issue_count || 0) - Number(left[1].issue_count || 0) || byName(left, right);
  });
  return entries;
}

function entityUrl(entity) {
  return homeAssistantUrl(entity.kind === "service"
    ? "/developer-tools/action"
    : `/developer-tools/state?entity_id=${encodeURIComponent(entity.id)}`);
}

function automationHeader(key, info) {
  const main = create("div", { className: "automation-main" });
  const title = create("div", { className: "automation-title-wrap" });
  title.append(
    create("h3", { className: "automation-title", text: info.friendly_name || key }),
    create("span", {
      className: "automation-id",
      text: info.entity_id || `YAML / ${info.config_id || key}`,
    }),
  );
  const status = create("div", { className: "automation-status" });
  status.append(statusBadge(info.status));
  const dependencies = create("span", { className: "row-cell dependency-count" });
  addText(dependencies, (info.entities || []).length);
  addText(dependencies, " deps", "cell-label");
  const run = create("span", { className: "row-cell last-run", title: formatDate(info.last_triggered) });
  addText(run, "Run: ", "cell-label");
  addText(run, relativeTime(info.last_triggered));
  const findings = create("div", { className: `finding-count${info.issue_count ? " has-findings" : ""}` });
  addText(findings, info.issue_count ? `${info.issue_count} ${info.issue_count === 1 ? "issue" : "issues"}` : "Clear");
  if (info.ignored_count) addText(findings, `${info.ignored_count} ignored`, "ignored-indicator");
  main.append(title, status, dependencies, run, findings, icon("chevron-down", "row-chevron"));
  return main;
}

function automationActions(key, info) {
  const actions = create("div", { className: "automation-actions detail-actions" });
  if (info.loaded && info.config_id) {
    const domain = info.item_type === "script" ? "script" : "automation";
    for (const [action, iconName, label] of [["edit", "external-link", "Open configuration"], ["trace", "activity", "View traces"]]) {
      const anchor = link("", homeAssistantUrl(`/config/${domain}/${action}/${encodeURIComponent(info.config_id)}`), "button small-button");
      anchor.title = `${label} for ${info.friendly_name || key}`;
      anchor.setAttribute("aria-label", anchor.title);
      anchor.append(icon(iconName));
      actions.append(anchor);
    }
  }
  return actions;
}

function detailPanel(title, className = "") {
  const panel = create("section", { className: `detail-panel ${className}`.trim() });
  panel.append(create("h4", { text: title }));
  return panel;
}

function dependenciesPanel(key, info) {
  const panel = detailPanel("Dependencies");
  const list = create("ul", { className: "entity-list" });
  const entities = info.entities || [];
  if (!entities.length) {
    list.append(create("li", {
      className: "section-note",
      text: info.configuration_available === false
        ? "Dependencies could not be checked because the configuration was unavailable."
        : "No direct or resolved entity dependencies.",
    }));
  }
  entities.forEach((entity) => {
    const row = create("li", { className: `entity-row${entity.ignored ? " ignored" : ""}` });
    const identity = create("div");
    identity.append(
      link(
        entity.id,
        entityUrl(entity),
        "entity-id",
      ),
      create("span", {
        className: "entity-name",
        text: `${entity.kind === "service" ? "Registered service" : entity.name || entity.id} / ${entity.state} / ${(entity.sources || []).map((source) => source.replaceAll("_", " ")).join(", ") || "configuration"}`,
      }),
    );
    const controls = create("div", { className: "entity-controls" });
    controls.append(statusBadge(entity.ignored ? "ignored" : entity.status));
    if (!entity.ok) {
      const button = create("button", { className: "button small-button", title: entity.ignored ? "Restore finding" : "Ignore until this configuration changes" });
      button.type = "button";
      button.dataset.ignoreEntity = entity.id;
      button.setAttribute("aria-label", `${entity.ignored ? "Restore" : "Ignore"} ${entity.status} finding for ${entity.id}`);
      button.disabled = !info.config_hash;
      if (button.disabled) button.title = "Configuration is unavailable. This finding cannot be ignored.";
      button.append(icon(entity.ignored ? "undo-2" : "eye-off"));
      button.addEventListener("click", () => toggleIgnored(key, info, entity));
      controls.append(button);
    }
    row.append(identity, controls);
    list.append(row);
  });
  panel.append(list);
  return panel;
}

function findingsPanel(info) {
  const findings = info.compatibility_issues || [];
  if (!findings.length) return null;
  const panel = detailPanel("Validation & compatibility");
  const list = create("ul", { className: "finding-list" });
  findings.forEach((finding) => {
    const severity = ["error", "warning", "info"].includes(finding.severity)
      ? finding.severity
      : "info";
    const row = create("li", { className: `finding ${severity}` });
    const heading = create("div", { className: "finding-title" });
    heading.append(
      create("p", { className: "finding-message", text: finding.message || finding.code }),
      create("span", { className: `status-badge ${severity === "error" ? "missing" : "disabled"}`, text: severity }),
    );
    row.append(heading);
    if (finding.replacement) {
      row.append(
        create("span", {
          className: "finding-replacement",
          text: `Use: ${finding.replacement}`,
        }),
      );
    }
    const location = create("span", {
      className: "finding-path path",
      text: finding.path || "$",
    });
    row.append(location);
    const docs = safeDocsUrl(finding.docs_url);
    if (docs) row.append(link("Learn more", docs, "finding-path"));
    list.append(row);
  });
  panel.append(list);
  return panel;
}

function appendTargetChips(container, label, values, tone = "") {
  (values || []).forEach((value) => {
    container.append(
      create("span", {
        className: `target-chip${tone ? ` ${tone}` : ""}`,
        text: `${label}: ${value}`,
      }),
    );
  });
}

function targetsPanel(info) {
  const targets = info.targets || [];
  if (!targets.length) return null;
  const panel = detailPanel("Targets");
  const list = create("ul", { className: "target-list" });
  targets.forEach((target) => {
    const row = create("li", { className: "target-row" });
    row.append(
      create("strong", {
        text: `${target.kind || "target"}${target.component ? ` · ${target.component}` : ""}`,
      }),
      create("span", { className: "target-path path", text: target.path || "$.target" }),
    );
    const chips = create("div", { className: "target-chips" });
    appendTargetChips(chips, "Entity", target.entity_ids);
    appendTargetChips(chips, "Entities", target.entity_match ? [target.entity_match] : []);
    appendTargetChips(chips, "Device", target.device_ids);
    appendTargetChips(chips, "Area", target.area_ids);
    appendTargetChips(chips, "Floor", target.floor_ids);
    appendTargetChips(chips, "Label", target.label_ids);
    const dynamic = target.dynamic_target || {};
    appendTargetChips(chips, "Runtime entity", dynamic.entity_id, "dynamic");
    appendTargetChips(chips, "Runtime device", dynamic.device_id, "dynamic");
    appendTargetChips(chips, "Runtime area", dynamic.area_id, "dynamic");
    appendTargetChips(chips, "Runtime floor", dynamic.floor_id, "dynamic");
    appendTargetChips(chips, "Runtime label", dynamic.label_id, "dynamic");
    appendTargetChips(chips, "Exclude entity", target.excluded_entity_ids);
    appendTargetChips(chips, "Exclude entities", target.excluded_entity_match ? [target.excluded_entity_match] : []);
    appendTargetChips(chips, "Exclude device", target.excluded_device_ids);
    appendTargetChips(chips, "Exclude area", target.excluded_area_ids);
    appendTargetChips(chips, "Exclude floor", target.excluded_floor_ids);
    appendTargetChips(chips, "Exclude label", target.excluded_label_ids);
    const dynamicExclude = target.dynamic_exclude_target || {};
    appendTargetChips(chips, "Runtime exclude entity", dynamicExclude.entity_id, "dynamic");
    appendTargetChips(chips, "Runtime exclude device", dynamicExclude.device_id, "dynamic");
    appendTargetChips(chips, "Runtime exclude area", dynamicExclude.area_id, "dynamic");
    appendTargetChips(chips, "Runtime exclude floor", dynamicExclude.floor_id, "dynamic");
    appendTargetChips(chips, "Runtime exclude label", dynamicExclude.label_id, "dynamic");
    appendTargetChips(chips, "Missing device", target.missing_devices, "missing");
    appendTargetChips(chips, "Missing area", target.missing_areas, "missing");
    appendTargetChips(chips, "Missing floor", target.missing_floors, "missing");
    appendTargetChips(chips, "Missing label", target.missing_labels, "missing");
    appendTargetChips(chips, "Missing excluded device", target.missing_excluded_devices, "missing");
    appendTargetChips(chips, "Missing excluded area", target.missing_excluded_areas, "missing");
    appendTargetChips(chips, "Missing excluded floor", target.missing_excluded_floors, "missing");
    appendTargetChips(chips, "Missing excluded label", target.missing_excluded_labels, "missing");
    if (!chips.childElementCount) {
      chips.append(create("span", { className: "section-note", text: "No matching entities." }));
    }
    row.append(chips);
    list.append(row);
  });
  panel.append(list);
  return panel;
}

function diagnosticsPanel(info) {
  if (!info.trace && !info.not_triggered_traces && !(info.warnings || []).length && !info.mode && !info.config_id && !info.state && !info.configuration_source) return null;
  const panel = detailPanel("Source & execution", "full-width");
  const list = create("ul", { className: "trace-list" });
  if (info.state) list.append(create("li", { className: "trace-line", text: `Home Assistant state: ${info.state}` }));
  if (info.config_id) list.append(create("li", { className: "trace-line path", text: `Configuration key: ${info.config_id}` }));
  const sourceLabels = {
    runtime: "Home Assistant runtime configuration",
    automations_file: "Read-only automations.yaml",
    attributes: "State attributes only (configuration unavailable)",
  };
  if (Object.hasOwn(sourceLabels, info.configuration_source)) {
    list.append(create("li", { className: "trace-line", text: `Source: ${sourceLabels[info.configuration_source]}` }));
  }
  if (info.restored === true) list.append(create("li", { className: "trace-line", text: "Restored placeholder: Yes" }));
  if (info.mode) list.append(create("li", { className: "trace-line", text: `Mode: ${info.mode}` }));
  if (Number(info.not_triggered_traces) > 0) {
    list.append(create("li", {
      className: "trace-line",
      text: `Non-firing trigger evaluations retained: ${info.not_triggered_traces}`,
    }));
  }
  if (info.trace) {
    const hasError = traceFailed(info.trace);
    const summary = create("li", { className: `trace-line${hasError ? " error" : ""}` });
    summary.append(
      create("strong", { text: hasError ? "Latest trace failed" : "Latest trace completed" }),
      create("span", {
        text: ` · ${info.trace.script_execution || info.trace.state || "unknown"}`,
      }),
    );
    if (info.trace.error) summary.append(create("span", { text: ` · ${info.trace.error}` }));
    list.append(summary);
    (info.trace.template_errors || []).forEach((error) => {
      list.append(create("li", { className: "trace-line error", text: `Template: ${error}` }));
    });
    const childRuns = info.trace.child_runs || [];
    const childCounts = countBy(childRuns.map((child) => `${child.domain}.${child.item_id}`));
    childRuns.forEach((child) => {
      const childDomain = child.domain === "script" ? "script" : "automation";
      const childKey = `${childDomain}.${child.item_id}`;
      const label = (childCounts.get(childKey) || 0) > 1 && child.run_id
        ? `${childKey} (${String(child.run_id).slice(0, 8)})`
        : childKey;
      const runQuery = child.run_id ? `?run_id=${encodeURIComponent(child.run_id)}` : "";
      const childRow = create("li", { className: "trace-line" });
      childRow.append(
        create("span", { text: "Child trace: " }),
        link(
          label,
          homeAssistantUrl(`/config/${childDomain}/trace/${encodeURIComponent(child.item_id)}${runQuery}`),
          "finding-path",
        ),
      );
      list.append(childRow);
    });
  }
  (info.warnings || []).forEach((warning) => {
    list.append(create("li", { className: "warning-row", text: warning }));
  });
  panel.append(list);
  return panel;
}

function renderDetailBody(body, key, info) {
  const actions = automationActions(key, info);
  if (actions.childElementCount) body.append(actions);
  body.append(dependenciesPanel(key, info));
  [findingsPanel(info), targetsPanel(info), diagnosticsPanel(info)]
    .filter(Boolean)
    .forEach((panel) => body.append(panel));
}

function automationCard(key, info) {
  const card = create("article", {
    className: `automation-card${info.issue_count ? " has-issues" : ""}${info.loaded ? "" : " not-loaded"}`,
  });
  card.dataset.itemKey = key;
  const details = create("details", { className: "inspection-details" });
  const summary = create("summary", { className: "details-summary" });
  summary.append(automationHeader(key, info));
  const body = create("div", { className: "details-body" });
  details.append(summary, body);
  if (state.expanded.has(key)) {
    details.open = true;
    renderDetailBody(body, key, info);
    details.dataset.rendered = "true";
  }
  details.addEventListener("toggle", () => {
    if (details.open) state.expanded.add(key);
    else state.expanded.delete(key);
    if (details.open && details.dataset.rendered !== "true") {
      renderDetailBody(body, key, info);
      details.dataset.rendered = "true";
    }
  });
  card.append(details);
  return card;
}

function renderAutomations() {
  if (!state.data) return;
  const list = element("automation-list");
  list.replaceChildren();
  const entries = filteredAutomations();
  const visible = entries.slice(0, state.displayLimit);
  visible.forEach(([key, info]) => list.append(automationCard(key, info)));

  element("loading-state").classList.add("hidden");
  element("empty-state").querySelector("h3").textContent = "No matching items";
  element("empty-state").querySelector("p").textContent = "No results in this view.";
  element("empty-state").classList.toggle("hidden", entries.length !== 0);
  document.querySelector(".list-columns").classList.toggle("hidden", entries.length === 0);
  const loadMoreRow = element("load-more-row");
  loadMoreRow.classList.toggle("hidden", visible.length >= entries.length);
  element("load-more").textContent = `Show ${Math.min(PAGE_SIZE, entries.length - visible.length)} more`;
  const total = viewItems().length;
  element("result-count").textContent =
    entries.length === total
      ? `${entries.length} items inspected`
      : `${entries.length} of ${total} items match`;
}

function renderHelpers() {
  const helpers = state.data?.unreferenced_helpers || [];
  const panel = element("helper-panel");
  panel.classList.toggle("hidden", state.view !== "helpers");
  element("helper-empty").classList.toggle("hidden", helpers.length !== 0);
  element("helper-count").textContent = String(helpers.length);
  const list = element("helper-list");
  list.replaceChildren();
  helpers.forEach((helper) => {
    const row = create("article", { className: "helper-row" });
    const identity = create("div");
    identity.append(
      create("span", { className: "helper-name", text: helper.name || helper.id }),
      link(
        helper.id,
        homeAssistantUrl(`/developer-tools/state?entity_id=${encodeURIComponent(helper.id)}`),
        "helper-id",
      ),
    );
    row.append(
      identity,
      create("span", {
        className: `entity-chip${helper.status === "ok" ? "" : " problem"}`,
        text: helper.state,
      }),
    );
    list.append(row);
  });
}

function renderPage() {
  if (!state.data) return;
  renderNavigation();
  renderMetrics();
  renderAlerts();
  renderAutomations();
  renderHelpers();
  const home = state.data.home_assistant || {};
  element("instance-name").textContent = home.location_name
    ? `${home.location_name} · Home Assistant ${home.version || "unknown"}`
    : `Home Assistant ${home.version || "unknown"}`;
  element("version-note").textContent =
    `Schema ${state.data.schema_version || "?"} · analyzed in ${state.data.summary?.duration_ms || 0} ms`;
  element("footer-version").textContent = `Automation Inspector ${state.data.app_version || ""}`.trim();
  updateConnection();
}

function setLoading(loading) {
  state.loading = loading;
  const button = element("refresh-button");
  button.disabled = loading;
  button.setAttribute("aria-busy", String(loading));
  if (!state.data) element("loading-state").classList.toggle("hidden", !loading);
}

async function loadInspection(force = false) {
  if (state.loading) return;
  setLoading(true);
  try {
    const url = new URL("api/v1/inspection", window.location.href);
    if (force) url.searchParams.set("refresh", "true");
    const headers = new Headers();
    if (state.etag && !force) headers.set("If-None-Match", state.etag);
    const response = await fetch(url, { cache: "no-cache", headers });
    if (response.status === 304) {
      state.error = null;
      state.lastLoadedAt = new Date();
      state.stale = response.headers.get("X-Automation-Inspector-Stale") === "true";
      updateConnection();
      renderAlerts();
      return;
    }
    let body;
    try {
      body = await response.json();
    } catch (_error) {
      body = null;
    }
    if (!response.ok) {
      throw new Error(body?.detail || `Inspection request failed (${response.status})`);
    }
    if (!body || body.schema_version !== 2 || typeof body.automations !== "object") {
      throw new Error("The server returned an unsupported inspection format.");
    }
    if (!body.scripts || typeof body.scripts !== "object") body.scripts = {};
    state.data = body;
    state.error = null;
    state.etag = response.headers.get("ETag");
    state.lastLoadedAt = new Date();
    state.stale = response.headers.get("X-Automation-Inspector-Stale") === "true";
    state.displayLimit = PAGE_SIZE;
    renderPage();
    if (force) showToast("Inspection refreshed successfully.");
  } catch (error) {
    const message = error instanceof Error ? error.message : "Unable to load the inspection.";
    state.error = message;
    if (state.data) state.stale = true;
    renderAlerts(message);
    updateConnection(message);
    showToast(message, true);
    if (!state.data) {
      element("loading-state").classList.add("hidden");
      element("empty-state").classList.remove("hidden");
      element("empty-state").querySelector("h3").textContent = "Inspection unavailable";
      element("empty-state").querySelector("p").textContent = "Automation Inspector will retry automatically.";
      window.setTimeout(() => loadInspection(false), 15000);
    }
  } finally {
    setLoading(false);
  }
}

function resetFilters() {
  element("filter-form").reset();
  state.displayLimit = PAGE_SIZE;
  renderAutomations();
  element("search-input").focus();
}

function bindEvents() {
  document.querySelectorAll("[data-view]").forEach((button) => {
    button.addEventListener("click", () => {
      state.view = button.dataset.view;
      state.displayLimit = PAGE_SIZE;
      renderPage();
    });
  });
  element("theme-button").addEventListener("click", toggleTheme);
  element("refresh-button").addEventListener("click", () => loadInspection(true));
  element("clear-filters").addEventListener("click", resetFilters);
  element("filter-form").addEventListener("submit", (event) => event.preventDefault());
  ["search-input", "status-filter", "run-filter", "sort-filter", "issues-only"].forEach((id) => {
    const eventName = id === "search-input" ? "input" : "change";
    element(id).addEventListener(eventName, () => {
      state.displayLimit = PAGE_SIZE;
      renderAutomations();
    });
  });
  element("load-more").addEventListener("click", () => {
    state.displayLimit += PAGE_SIZE;
    renderAutomations();
  });
}

initializeTheme();
initializeIgnores();
bindEvents();
loadInspection(false);
window.setInterval(() => loadInspection(false), 60000);
window.setInterval(() => updateConnection(), 30000);