import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  escapeHtml, formatDuration, initialize, refresh, renderDirections,
  renderMetrics, renderTickets, state,
} from "../app/static/app.js";

function page() {
  document.body.innerHTML = `
    <div class="sync"><span id="sync-label"></span></div>
    <div id="error-banner" hidden></div><span id="ticket-count"></span>
    <div id="ticket-list"></div><div id="empty-state" hidden></div>
    <span id="metric-created"></span><span id="metric-answered"></span>
    <span id="metric-overdue"></span><span id="metric-median"></span>
    <select id="direction-filter"><option value="">All</option></select>`;
}

const ticket = {
  source_ticket_id: "T-1", customer_id: "C-1", channel: "chat", direction: "support",
  text: "hello", waiting_seconds: 61, sla_status: "warning",
};

beforeEach(() => { page(); state.direction = ""; });

describe("pure rendering", () => {
  it("formats durations and clamps invalid values", () => {
    expect(formatDuration(59)).toBe("59 сек");
    expect(formatDuration(61)).toBe("1 мин 1 сек");
    expect(formatDuration(-2)).toBe("0 сек");
  });

  it("escapes untrusted content and safely renders unknown SLA", () => {
    expect(escapeHtml(`<img src=x onerror='x'>`)).not.toContain("<img");
    renderTickets({ total: 1, items: [{ ...ticket, text: "<script>x</script>", sla_status: "new" }] });
    expect(document.querySelector("script")).toBeNull();
    expect(document.querySelector(".status").textContent).toContain("Unknown");
    expect(document.querySelector("#ticket-count").textContent).toBe("1");
  });

  it("renders empty state and both median branches", () => {
    renderTickets({ total: 0, items: [] });
    expect(document.querySelector("#empty-state").hidden).toBe(false);
    renderMetrics({ created: 2, answered: 1, overdue: 0, median_first_response_seconds: null });
    expect(document.querySelector("#metric-median").textContent).toBe("—");
    renderMetrics({ created: 2, answered: 1, overdue: 0, median_first_response_seconds: 90 });
    expect(document.querySelector("#metric-median").textContent).toContain("1 мин");
  });

  it("sorts/deduplicates directions and preserves selection", () => {
    state.direction = "legacy";
    renderDirections(["sales", "support", "sales"]);
    expect([...document.querySelectorAll("option")].map((x) => x.value)).toEqual([
      "", "sales", "support", "legacy",
    ]);
    expect(document.querySelector("select").value).toBe("legacy");
  });
});

describe("refresh", () => {
  it("renders API data and refreshes directions", async () => {
    global.fetch = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ total: 1, items: [ticket] }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ created: 1, answered: 0, overdue: 0, median_first_response_seconds: null }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ items: ["support"] }) });
    await refresh();
    expect(document.querySelectorAll(".ticket")).toHaveLength(1);
    expect(document.querySelector("#error-banner").hidden).toBe(true);
  });

  it("shows a fetch error and recovers", async () => {
    global.fetch = vi.fn().mockResolvedValue({ ok: false, status: 503, statusText: "Down" });
    await refresh();
    expect(document.querySelector("#error-banner").hidden).toBe(false);
    expect(document.querySelector(".sync").classList.contains("error")).toBe(true);
    global.fetch = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ total: 0, items: [] }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ created: 0, answered: 0, overdue: 0, median_first_response_seconds: null }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ items: [] }) });
    await refresh();
    expect(document.querySelector("#error-banner").hidden).toBe(true);
    expect(document.querySelector(".sync").classList.contains("error")).toBe(false);
  });

  it("aborts an older refresh so it cannot overwrite new data", async () => {
    let resolveOld;
    const old = new Promise((resolve) => { resolveOld = resolve; });
    global.fetch = vi.fn()
      .mockReturnValueOnce(old)
      .mockReturnValueOnce(old)
      .mockReturnValueOnce(old)
      .mockResolvedValueOnce({ ok: true, json: async () => ({ total: 0, items: [] }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ created: 9, answered: 0, overdue: 0, median_first_response_seconds: null }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ items: [] }) });
    const first = refresh();
    const second = refresh();
    await second;
    resolveOld({ ok: true, json: async () => ({ total: 99, items: [] }) });
    await first;
    expect(document.querySelector("#metric-created").textContent).toBe("9");
  });

  it("polls and refreshes after filter changes", async () => {
    vi.useFakeTimers();
    global.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ items: [], total: 0, created: 0, answered: 0, overdue: 0, median_first_response_seconds: null }) });
    const timer = initialize(document, { pollInterval: 1000 });
    await vi.advanceTimersByTimeAsync(1000);
    const option = document.createElement("option");
    option.value = "sales";
    document.querySelector("select").append(option);
    document.querySelector("select").value = "sales";
    document.querySelector("select").dispatchEvent(new Event("change"));
    await Promise.resolve();
    expect(state.direction).toBe("sales");
    expect(global.fetch).toHaveBeenCalled();
    clearInterval(timer);
  });
});
