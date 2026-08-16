import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

async function createTicket(request, suffix, overrides = {}) {
  const occurredAt = new Date(Date.now() - 65_000).toISOString();
  const response = await request.post("/api/events", { data: {
    external_id: `e2e-event-${suffix}`,
    event_type: "customer_message",
    ticket_id: `e2e-ticket-${suffix}`,
    occurred_at: occurredAt,
    customer_id: `customer-${suffix}`,
    channel: "chat",
    direction: `direction-${suffix}`,
    text: "Need an answer",
    ...overrides,
  } });
  expect(response.status()).toBe(202);
  return response.json();
}

test("dashboard loads metrics, SLA text and filters without console errors", async ({ page, request }, testInfo) => {
  const errors = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  const suffix = `${testInfo.project.name}-${Date.now()}`;
  const baseline = await (await request.get("/api/metrics")).json();
  await createTicket(request, suffix);
  await createTicket(request, `${suffix}-other`);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Response Pulse" })).toBeVisible();
  await expect(page.locator("#metric-created")).toHaveText(String(baseline.created + 2));
  await expect(page.locator(`#ticket-list`)).toContainText(`e2e-ticket-${suffix}`);
  await page.locator("#direction-filter").selectOption(`direction-${suffix}`);
  await expect(page.locator("#ticket-count")).toHaveText("1");
  await expect(page.locator("#ticket-list")).toContainText(`e2e-ticket-${suffix}`);
  await expect(page.locator("#ticket-list")).not.toContainText(`e2e-ticket-${suffix}-other`);
  await expect(page.locator("article.ticket .status.warning")).toBeVisible();
  await page.locator("#direction-filter").focus();
  await page.keyboard.press("Home");
  await page.keyboard.press("Enter");
  expect(errors).toEqual([]);
});

test("has no critical/serious axe findings and no mobile overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/tickets**", (route) => route.fulfill({
    contentType: "application/json", body: JSON.stringify({ total: 0, items: [] }),
  }));
  await page.route("**/api/directions", (route) => route.fulfill({
    contentType: "application/json", body: JSON.stringify({ items: [] }),
  }));
  await page.goto("/");
  await expect(page.locator("#empty-state")).toBeVisible();
  const findings = await new AxeBuilder({ page }).analyze();
  expect(findings.violations.filter((item) => ["critical", "serious"].includes(item.impact))).toEqual([]);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(overflow).toBe(false);
});

test("API error recovers and XSS stays inert @chromium-only", async ({ page, request }) => {
  const suffix = `xss-${Date.now()}`;
  await createTicket(request, suffix, { text: `<img src=x onerror="window.__xss=true">` });
  await page.route("**/api/metrics", (route) => route.fulfill({ status: 503, body: "down" }));
  await page.goto("/");
  await expect(page.locator("#error-banner")).toBeVisible();
  await page.unroute("**/api/metrics");
  await page.locator("#direction-filter").selectOption("");
  await expect(page.locator("#error-banner")).toBeHidden();
  await expect(page.locator("#ticket-list")).toContainText("<img src=x");
  expect(await page.evaluate(() => window.__xss)).toBeUndefined();
});

test("real polling refreshes dashboard @chromium-only", async ({ page, request }) => {
  await page.goto("/");
  const suffix = `poll-${Date.now()}`;
  await createTicket(request, suffix);
  await expect(page.locator("#ticket-list")).toContainText(`e2e-ticket-${suffix}`, { timeout: 15_000 });
});

test("twenty concurrent duplicate events leave one open ticket @chromium-only", async ({ request }) => {
  const suffix = `concurrent-${Date.now()}`;
  const occurredAt = new Date().toISOString();
  const payload = {
    external_id: `e2e-event-${suffix}`,
    event_type: "customer_message",
    ticket_id: `e2e-ticket-${suffix}`,
    occurred_at: occurredAt,
    customer_id: `customer-${suffix}`,
    channel: "chat",
    direction: `direction-${suffix}`,
    text: "Concurrent duplicate",
  };
  const responses = await Promise.all(
    Array.from({ length: 20 }, () => request.post("/api/events", { data: payload })),
  );
  expect(responses.every((response) => response.status() === 202)).toBe(true);
  const outcomes = await Promise.all(responses.map((response) => response.json()));
  expect(outcomes.filter((item) => item.outcome === "created")).toHaveLength(1);
  expect(outcomes.filter((item) => item.outcome === "duplicate")).toHaveLength(19);

  const tickets = await (
    await request.get(`/api/tickets?direction=${encodeURIComponent(payload.direction)}`)
  ).json();
  expect(tickets.total).toBe(1);
  expect(tickets.items.map((item) => item.source_ticket_id)).toEqual([payload.ticket_id]);
});

test("employee response removes the ticket from the dashboard @chromium-only", async ({ page, request }) => {
  const suffix = `close-${Date.now()}`;
  await createTicket(request, suffix, { occurred_at: new Date().toISOString() });
  await page.goto("/");
  await page.locator("#direction-filter").selectOption(`direction-${suffix}`);
  await expect(page.locator("#ticket-list")).toContainText(`e2e-ticket-${suffix}`);

  const response = await request.post("/api/events", { data: {
    external_id: `e2e-response-${suffix}`,
    event_type: "employee_response",
    ticket_id: `e2e-ticket-${suffix}`,
    occurred_at: new Date().toISOString(),
    employee_id: "e2e-employee",
  } });
  expect(response.status()).toBe(202);
  await page.reload();
  await expect(page.locator("#ticket-list")).not.toContainText(`e2e-ticket-${suffix}`);
});
