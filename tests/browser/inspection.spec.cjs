const { test, expect } = require("@playwright/test");
const AxeBuilder = require("@axe-core/playwright").default;

async function replaceReport(page, change) {
  const response = await page.request.get("/api/v1/inspection");
  const report = await response.json();
  change(report);
  await page.route("**/api/v1/inspection*", (route) => route.fulfill({ json: report }));
}

async function ignoreLaundry(page) {
  const laundry = page.locator('[data-item-key="automation.laundry_reminder"]');
  await laundry.locator("summary").click();
  await laundry.getByRole("button", { name: "Ignore unavailable finding for sensor.washing_machine", exact: true }).click();
  await expect(page.locator("#ignored-count")).toHaveText("1");
}

async function readMetrics(page) {
  return page.locator("#metrics .metric-card").evaluateAll((cards) => cards.map((card) => [
    card.querySelector(".metric-label").textContent,
    card.querySelector(".metric-value").textContent,
    card.querySelector(".metric-note").textContent,
  ]));
}

async function showView(page, view, firstMetric) {
  await page.locator(`[data-view="${view}"]`).click();
  await expect(page.locator("#metrics .metric-label").first()).toHaveText(firstMetric);
}

test("loads the real app and synthetic inspection", async ({ page }) => {
  const response = await page.goto("/");
  expect(response.headers()["content-security-policy"]).toContain("'nonce-");
  await expect(page.getByRole("heading", { name: "Automation Inspector", exact: true })).toBeVisible();
  await expect(page.locator("#automation-list .automation-card")).toHaveCount(12);
  await expect(page.locator("#instance-name")).toContainText("Demo Home");
});

test("navigates automation, script, helper, and ignored views", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#all-count")).toHaveText("12");
  await page.locator('[data-view="script"]').click();
  await expect(page.locator("#automation-list .automation-card")).toHaveCount(3);
  await page.locator('[data-view="automation"]').click();
  await expect(page.locator("#automation-list .automation-card")).toHaveCount(9);
  await page.locator('[data-view="helpers"]').click();
  await expect(page.locator("#workspace")).toBeHidden();
  await expect(page.locator("#helper-panel")).toBeVisible();
  await expect(page.locator(".helper-row")).toHaveCount(2);
  await page.locator('[data-view="ignored"]').click();
  await expect(page.locator("#empty-state")).toBeVisible();
  await page.locator('[data-view="all"]').click();
  await expect(page.locator("#automation-list .automation-card")).toHaveCount(12);
});

test("overview metrics follow the selected view", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#all-count")).toHaveText("12");
  const { summary } = await (await page.request.get("/api/v1/inspection")).json();
  expect(await readMetrics(page)).toEqual([
    ["Inspected items", String(summary.inspected_items), "9 automations · 3 scripts"],
    ["Need attention", String(summary.items_with_issues), "0 ignored / 1 not loaded"],
    ["Dependency issues", "3", `${summary.unique_entities} unique references`],
    ["Compatibility", String(summary.compatibility_issues), "Errors and deprecations"],
    ["Unresolved targets", String(summary.unresolved_targets), "Devices, areas, floors, or labels"],
    ["Trace failures", String(summary.trace_failures), "Latest completed runs"],
  ]);

  await showView(page, "automation", "Automations");
  expect(await readMetrics(page)).toEqual([
    ["Automations", "9", "7 enabled · 1 disabled · 1 not loaded"],
    ["Need attention", String(summary.automations_with_issues), "0 ignored / 1 not loaded"],
    ["Dependency issues", "3", "9 unique references"],
    ["Compatibility", "1", "Errors and deprecations"],
    ["Unresolved targets", "0", "Devices, areas, floors, or labels"],
    ["Trace failures", "1", "Latest completed runs"],
  ]);

  await showView(page, "script", "Scripts");
  expect(await readMetrics(page)).toEqual([
    ["Scripts", "3", "2 enabled · 1 unavailable"],
    ["Need attention", String(summary.scripts_with_issues), "0 ignored / 1 unavailable"],
    ["Dependency issues", "0", "0 unique references"],
    ["Compatibility", "0", "Errors and deprecations"],
    ["Unresolved targets", "0", "Devices, areas, floors, or labels"],
    ["Trace failures", "0", "Latest completed runs"],
  ]);

  await showView(page, "helpers", "Unreferenced helpers");
  expect(await readMetrics(page)).toEqual([
    ["Unreferenced helpers", "2", "of 2 helpers"],
    ["Referenced helpers", "0", "Used by inspected items"],
    ["Healthy", "2", "Unreferenced, normal state"],
    ["Unhealthy", "0", "Unavailable, unknown, or missing"],
    ["Disabled", "0", "Disabled in the entity registry"],
    ["Helper types", "2", "input_boolean 1 · timer 1"],
  ]);

  await showView(page, "all", "Inspected items");
  await ignoreLaundry(page);
  await showView(page, "ignored", "Items with ignores");
  expect(await readMetrics(page)).toEqual([
    ["Items with ignores", "1", "1 automation · 0 scripts"],
    ["Need attention", "0", "1 ignored / 0 not loaded"],
    ["Dependency issues", "0", "1 unique reference"],
    ["Compatibility", "0", "Errors and deprecations"],
    ["Unresolved targets", "0", "Devices, areas, floors, or labels"],
    ["Trace failures", "0", "Latest completed runs"],
  ]);
  await expect(page.locator("#metrics .metric-card")).toHaveCount(6);
});

test("special entity target selectors inspect without inventing dependencies", async ({ page }) => {
  await page.goto("/");
  const bedtime = page.locator('[data-item-key="automation.bedtime"]');
  await expect(bedtime.locator(".finding-count")).toHaveText("Clear");
  await bedtime.locator("summary").click();
  await expect(bedtime.locator(".target-chip")).toHaveText(["Entities: all"]);
  await expect(bedtime.locator(".entity-list")).toContainText("No direct or resolved entity dependencies.");
});

test("filters and resets inspection results", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#all-count")).toHaveText("12");
  await page.locator("#status-filter").selectOption("disabled");
  await expect(page.locator(".automation-card")).toHaveCount(1);
  await expect(page.locator(".automation-title")).toHaveText("Heating schedule");
  await page.locator("#clear-filters").click();
  await page.locator("#search-input").fill("washing_machine");
  await expect(page.locator(".automation-card")).toHaveCount(1);
  await expect(page.locator(".automation-title")).toHaveText("Laundry reminder");
  await page.locator("#clear-filters").click();
  await page.locator("#run-filter").selectOption("older");
  await expect(page.locator(".automation-card")).toHaveCount(5);
  await page.locator("#clear-filters").click();
  await page.locator("#sort-filter").selectOption("name");
  await expect(page.locator(".automation-title").first()).toHaveText("Announce to household");
});

test("ignores persist and can be restored without hiding other issues", async ({ page }) => {
  await page.goto("/");
  const laundry = page.locator('[data-item-key="automation.laundry_reminder"]');
  await laundry.locator("summary").click();
  await laundry.getByRole("button", { name: "Ignore unavailable finding for sensor.washing_machine", exact: true }).click();
  await expect(laundry.locator(".finding-count")).toContainText("Clear");
  await expect(laundry.locator("details")).toHaveAttribute("open", "");
  await expect(page.locator("#ignored-count")).toHaveText("1");
  await page.reload();
  await expect(page.locator("#ignored-count")).toHaveText("1");
  await page.locator('[data-view="ignored"]').click();
  await expect(page.locator(".automation-card")).toHaveCount(1);
  await laundry.locator("summary").click();
  await laundry.getByRole("button", { name: "Restore unavailable finding for sensor.washing_machine", exact: true }).click();
  await expect(page.locator("#ignored-count")).toHaveText("0");
  await expect(page.locator("#empty-state")).toBeVisible();
});

test("theme parameters override saved and system preferences", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/?scoutTheme=light");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.locator("#theme-button").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("script identity uses registry keys for configuration and trace links", async ({ page }) => {
  await page.goto("/");
  await page.locator('[data-view="script"]').click();
  const script = page.locator('[data-item-key="script.good_night_2"]');
  await script.locator("summary").click();
  await expect(script.getByRole("link", { name: "Open configuration for Good night", exact: true })).toHaveAttribute("href", /\/config\/script\/edit\/good_night$/);
  await expect(script.getByRole("link", { name: "View traces for Good night", exact: true })).toHaveAttribute("href", /\/config\/script\/trace\/good_night$/);
  await expect(script.locator(".trace-list")).toContainText("Configuration key: good_night");
  await expect(script.locator(".trace-list")).toContainText("Home Assistant state: off");
  await expect(script.locator(".trace-list")).toContainText("Source: Home Assistant runtime configuration");
  await expect(script.locator(".finding-count")).toHaveText("Clear");
});

test("restored scripts stay visible in the issues filter with source diagnostics", async ({ page }) => {
  await page.goto("/");
  await page.locator('[data-view="script"]').click();
  await page.locator("#issues-only").check();
  await expect(page.locator(".automation-card")).toHaveCount(1);
  const script = page.locator('[data-item-key="script.movie_time"]');
  await expect(script.locator(".finding-count")).toHaveText("1 issue");
  await expect(script.locator(".automation-status")).toHaveText("Unavailable");
  await script.locator("summary").click();
  await expect(script.locator(".trace-list")).toContainText("Home Assistant state: unavailable");
  await expect(script.locator(".trace-list")).toContainText("Configuration key: movie_time");
  await expect(script.locator(".trace-list")).toContainText("Source: State attributes only (configuration unavailable)");
  await expect(script.locator(".trace-list")).toContainText("Restored placeholder: Yes");
  await expect(script.locator(".warning-row").filter({ hasText: "Check Repairs" })).toBeVisible();
  await expect(script.locator(".entity-list")).toContainText("Dependencies could not be checked");
  await expect(script.getByRole("button", { name: /^Ignore / })).toHaveCount(0);
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(results.violations).toEqual([]);
});

test("configuration edits automatically restore ignored findings", async ({ page }) => {
  await page.goto("/");
  await ignoreLaundry(page);
  await replaceReport(page, (report) => { report.automations["automation.laundry_reminder"].config_hash = "changed-config"; });
  await page.locator("#refresh-button").click();
  await expect(page.locator("#ignored-count")).toHaveText("0");
  await expect(page.locator('[data-item-key="automation.laundry_reminder"] .finding-count')).toHaveText("1 issue");
});

test("a missing configuration cannot be ignored", async ({ page }) => {
  await replaceReport(page, (report) => { report.automations["automation.laundry_reminder"].config_hash = null; });
  await page.goto("/");
  const laundry = page.locator('[data-item-key="automation.laundry_reminder"]');
  await laundry.locator("summary").click();
  await expect(laundry.getByRole("button", { name: "Ignore unavailable finding for sensor.washing_machine", exact: true })).toBeDisabled();
});

test("blocked storage keeps ignores session-only and reports it", async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", { get() { throw new DOMException("Storage blocked", "SecurityError"); } });
  });
  await page.goto("/");
  await ignoreLaundry(page);
  await expect(page.locator("#toast")).toContainText("session only");
  await page.reload();
  await expect(page.locator("#all-count")).toHaveText("12");
  await expect(page.locator("#ignored-count")).toHaveText("0");
});

test("refresh failures retain results and recover without stale warnings", async ({ page }) => {
  await page.clock.install();
  await page.goto("/");
  await expect(page.locator(".automation-card")).toHaveCount(12);
  await page.route("**/api/v1/inspection*", (route) => route.fulfill({ status: 503, json: { detail: "Home Assistant is restarting" } }));
  await page.locator("#refresh-button").click();
  await expect(page.locator("#alert-stack")).toContainText("Home Assistant is restarting");
  await expect(page.locator(".automation-card")).toHaveCount(12);
  await page.clock.fastForward(31000);
  await expect(page.locator("#connection-status")).toHaveText("Inspection unavailable");
  await page.unroute("**/api/v1/inspection*");
  await page.locator("#refresh-button").click();
  await expect(page.locator("#connection-status")).toHaveText("Inspection current");
  await expect(page.locator("#alert-stack")).toBeEmpty();
});

test("initial error recovery restores normal empty-state text", async ({ page }) => {
  await page.route("**/api/v1/inspection*", (route) => route.fulfill({ status: 503, json: { detail: "Not ready" } }));
  await page.goto("/");
  await expect(page.locator("#empty-state h3")).toHaveText("Inspection unavailable");
  await page.unroute("**/api/v1/inspection*");
  await page.locator("#refresh-button").click();
  await expect(page.locator(".automation-card")).toHaveCount(12);
  await page.locator("#search-input").fill("no-such-automation");
  await expect(page.locator("#empty-state h3")).toHaveText("No matching items");
});

test("cached inspections use ETags and preserve open details", async ({ page }) => {
  await page.clock.install();
  await page.goto("/");
  const laundry = page.locator('[data-item-key="automation.laundry_reminder"]');
  await laundry.locator("summary").click();
  await page.route("**/api/v1/inspection*", (route) => {
    const etag = route.request().headers()["if-none-match"];
    expect(etag).toBeTruthy();
    return route.fulfill({ status: 304, headers: { ETag: etag } });
  });
  const cached = page.waitForResponse((response) => response.url().includes("/api/v1/inspection") && response.status() === 304);
  await page.clock.fastForward(60000);
  await cached;
  await expect(laundry.locator("details")).toHaveAttribute("open", "");
  await expect(page.locator("#connection-status")).toHaveText("Inspection current");
});

test("large reports paginate without losing filters", async ({ page }) => {
  await replaceReport(page, (report) => {
    const item = report.automations["automation.evening_lights"];
    report.automations = Object.fromEntries(Array.from({ length: 61 }, (_, index) => {
      const entityId = `automation.scheduled_${index}`;
      return [entityId, { ...item, entity_id: entityId, friendly_name: `Scheduled ${String(index).padStart(2, "0")}` }];
    }));
    report.scripts = {};
    Object.assign(report.summary, { automations: 61, scripts: 0, inspected_items: 61 });
  });
  await page.goto("/");
  await expect(page.locator(".automation-card")).toHaveCount(50);
  await page.locator("#load-more").click();
  await expect(page.locator(".automation-card")).toHaveCount(61);
  await expect(page.locator("#load-more-row")).toBeHidden();
  await page.locator("#search-input").fill("Scheduled 60");
  await expect(page.locator(".automation-card")).toHaveCount(1);
});

test("API text stays text and links cannot use unsafe protocols", async ({ page }) => {
  const text = '<img src=x onerror="window.injectionRan=true">';
  await replaceReport(page, (report) => {
    const item = report.automations["automation.laundry_reminder"];
    item.friendly_name = text;
    item.entities[0].name = text;
    item.compatibility_issues = [{ code: "probe", severity: "warning", message: text, path: "$", docs_url: "javascript:alert(1)" }];
    report.home_assistant.frontend_url = "javascript:alert(1)";
  });
  await page.goto("/");
  const laundry = page.locator('[data-item-key="automation.laundry_reminder"]');
  await expect(laundry.locator(".automation-title")).toHaveText(text);
  await laundry.locator("summary").click();
  await expect(laundry.locator(".finding-message")).toHaveText(text);
  await expect(page.locator("img, a[href^='javascript:']")).toHaveCount(0);
  expect(await page.evaluate(() => window.injectionRan)).toBeUndefined();
});

test("keyboard controls and inspection requests stay read-only", async ({ page }) => {
  const methods = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/")) methods.push(request.method());
  });
  await page.goto("/");
  await page.locator('[data-view="script"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.locator(".automation-card")).toHaveCount(3);
  const summary = page.locator(".details-summary").first();
  await summary.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("details").first()).toHaveAttribute("open", "");
  await page.keyboard.press("Space");
  await expect(page.locator("details").first()).not.toHaveAttribute("open", "");
  await page.locator("#refresh-button").click();
  await expect(page.locator("#refresh-button")).toBeEnabled();
  expect(methods.length).toBeGreaterThan(1);
  expect(methods.every((method) => method === "GET")).toBe(true);
});

test("assets render and expanded views pass accessibility checks", async ({ page }, testInfo) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  await page.goto("/");
  await expect(page.locator(".automation-card")).toHaveCount(12);
  await page.evaluate(() => document.fonts.ready);
  const fonts = await page.evaluate(() => [...document.fonts].filter((font) => font.status === "loaded").map((font) => font.family));
  expect(fonts).toContain("DM Sans");
  expect(fonts).toContain("Source Code Pro");
  await page.screenshot({ path: `test-results/overview-${testInfo.project.name}.png` });
  await page.locator('[data-item-key="automation.laundry_reminder"] summary').click();
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(results.violations.map(({ id, nodes }) => ({ id, targets: nodes.map((node) => node.target) }))).toEqual([]);
  await page.screenshot({ path: `test-results/details-${testInfo.project.name}.png` });
  await page.locator("#theme-button").click();
  const darkResults = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(darkResults.violations.map(({ id, nodes }) => ({ id, targets: nodes.map((node) => node.target) }))).toEqual([]);
  await page.screenshot({ path: `test-results/dark-${testInfo.project.name}.png` });
  expect(errors).toEqual([]);
});

test("content and controls fit narrow, tablet, and wide screens", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator(".automation-card")).toHaveCount(12);
  await page.locator('[data-item-key="automation.laundry_reminder"] summary').click();
  for (const width of [320, 375, 768, 1024, 1920]) {
    await page.setViewportSize({ width, height: 1000 });
    const layout = await page.evaluate(() => {
      const context = document.createElement("canvas").getContext("2d");
      return {
        overflow: document.documentElement.scrollWidth > window.innerWidth,
        clippedSelects: [...document.querySelectorAll("select")].filter((select) => {
          const style = getComputedStyle(select);
          context.font = style.font;
          const textWidth = context.measureText(select.selectedOptions[0].textContent).width;
          return textWidth + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + 20 > select.clientWidth;
        }).map((select) => select.id),
      };
    });
    expect(layout, `Layout at ${width}px`).toEqual({ overflow: false, clippedSelects: [] });
  }
});

test("renders HA 2026.12 target exclusions, trace evaluations, child traces, and contributor docs links", async ({ page }) => {
  await replaceReport(page, (report) => {
    const item = report.automations["automation.evening_lights"];
    item.targets = [
      {
        path: "$.actions[0].target",
        kind: "action",
        component: "light.turn_off",
        entity_ids: ["light.living_room"],
        floor_ids: ["ground_floor"],
        excluded_area_ids: ["scullery"],
        excluded_entity_ids: ["light.hallway"],
        missing_excluded_areas: ["old_pantry"],
      },
    ];
    item.not_triggered_traces = 2;
    item.trace = {
      run_id: "run-12",
      state: "stopped",
      script_execution: "finished",
      template_errors: [],
      child_runs: [{ domain: "script", item_id: "good_night", run_id: "child-1" }],
    };
    item.compatibility_issues = [
      {
        code: "ha_repair_issue",
        severity: "warning",
        path: "$",
        message: "Active Home Assistant Repair (automation): deprecated button event.",
        docs_url: "https://contributors.home-assistant.io/blog/2026/11/09/button-event-types-revised/",
      },
    ];
  });
  await page.goto("/");
  await page.locator("#search-input").fill("scullery");
  await expect(page.locator(".automation-card")).toHaveCount(1);
  const card = page.locator('[data-item-key="automation.evening_lights"]');
  await card.locator("summary").click();
  await expect(card.locator(".target-chip")).toContainText([
    "Entity: light.living_room",
    "Floor: ground_floor",
    "Exclude entity: light.hallway",
    "Exclude area: scullery",
    "Missing excluded area: old_pantry",
  ]);
  await expect(card.locator(".trace-list")).toContainText("Non-firing trigger evaluations retained: 2");
  await expect(card.getByRole("link", { name: "script.good_night", exact: true })).toHaveAttribute(
    "href",
    /\/config\/script\/trace\/good_night\?run_id=child-1$/,
  );
  await expect(card.getByRole("link", { name: "Learn more", exact: true })).toHaveAttribute(
    "href",
    "https://contributors.home-assistant.io/blog/2026/11/09/button-event-types-revised/",
  );
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(axe.violations).toEqual([]);
});