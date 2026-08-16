export const state = { direction: "" };

export const labels = {
  normal: { icon: "●", text: "Normal" },
  warning: { icon: "▲", text: "Warning" },
  overdue: { icon: "!", text: "Overdue" },
};

let activeController = null;
let refreshSequence = 0;

export function formatDuration(value) {
  const seconds = Math.max(0, Math.floor(Number(value) || 0));
  if (seconds < 60) return `${seconds} сек`;
  return `${Math.floor(seconds / 60)} мин ${seconds % 60} сек`;
}

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

export async function getJson(url, { signal } = {}) {
  const response = await fetch(url, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  return response.json();
}

export function renderTickets(data, root = document) {
  const list = root.querySelector("#ticket-list");
  const empty = root.querySelector("#empty-state");
  root.querySelector("#ticket-count").textContent = String(data.total);
  empty.hidden = data.items.length !== 0;
  list.innerHTML = data.items.map((ticket) => {
    const status = labels[ticket.sla_status] ?? { icon: "?", text: "Unknown" };
    const statusClass = labels[ticket.sla_status] ? ticket.sla_status : "unknown";
    return `
      <article class="ticket ${statusClass}">
        <div class="ticket-meta">
          <strong>${escapeHtml(ticket.customer_id)}</strong>
          <span>${escapeHtml(ticket.channel)} · ${escapeHtml(ticket.direction)}</span>
        </div>
        <div class="ticket-copy">
          <strong>${escapeHtml(ticket.source_ticket_id)}</strong>
          <p title="${escapeHtml(ticket.text)}">${escapeHtml(ticket.text)}</p>
        </div>
        <div>
          <small>Ожидает</small>
          <div class="waiting">${formatDuration(ticket.waiting_seconds)}</div>
        </div>
        <span class="status ${statusClass}">${status.icon}&nbsp; ${status.text}</span>
      </article>`;
  }).join("");
}

export function renderMetrics(data, root = document) {
  root.querySelector("#metric-created").textContent = String(data.created);
  root.querySelector("#metric-answered").textContent = String(data.answered);
  root.querySelector("#metric-overdue").textContent = String(data.overdue);
  root.querySelector("#metric-median").textContent = data.median_first_response_seconds == null
    ? "—"
    : formatDuration(Math.round(data.median_first_response_seconds));
}

export function renderDirections(directions, root = document) {
  const select = root.querySelector("#direction-filter");
  const selected = state.direction;
  const values = [...new Set(directions)].sort((a, b) => a.localeCompare(b));
  if (selected && !values.includes(selected)) values.push(selected);
  select.replaceChildren();
  const all = root.createElement("option");
  all.value = "";
  all.textContent = "Все направления";
  select.append(all);
  for (const direction of values) {
    const option = root.createElement("option");
    option.value = direction;
    option.textContent = direction;
    select.append(option);
  }
  select.value = selected;
}

export async function refresh(root = document) {
  activeController?.abort();
  const controller = new AbortController();
  activeController = controller;
  const sequence = ++refreshSequence;
  const sync = root.querySelector(".sync");
  const label = root.querySelector("#sync-label");
  const error = root.querySelector("#error-banner");
  try {
    const ticketUrl = state.direction
      ? `/api/tickets?direction=${encodeURIComponent(state.direction)}`
      : "/api/tickets";
    const [tickets, metrics, directions] = await Promise.all([
      getJson(ticketUrl, { signal: controller.signal }),
      getJson("/api/metrics", { signal: controller.signal }),
      getJson("/api/directions", { signal: controller.signal }),
    ]);
    if (controller.signal.aborted || sequence !== refreshSequence) return;
    renderTickets(tickets, root);
    renderMetrics(metrics, root);
    renderDirections(directions.items, root);
    error.hidden = true;
    sync.classList.remove("error");
    label.textContent = `Обновлено ${new Date().toLocaleTimeString("ru-RU", {
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    })}`;
  } catch (cause) {
    if (cause?.name === "AbortError" || controller.signal.aborted) return;
    if (sequence !== refreshSequence) return;
    error.textContent = `Не удалось обновить данные: ${cause.message}`;
    error.hidden = false;
    sync.classList.add("error");
    label.textContent = "Нет связи с API";
  }
}

export function initialize(root = document, { pollInterval = 10_000 } = {}) {
  const select = root.querySelector("#direction-filter");
  select.addEventListener("change", (event) => {
    state.direction = event.target.value;
    void refresh(root);
  });
  void refresh(root);
  return setInterval(() => void refresh(root), pollInterval);
}

if (typeof document !== "undefined" && document.querySelector("#direction-filter")) {
  initialize(document);
}
