import http from "k6/http";
import { check } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";

const baseUrl = __ENV.BASE_URL || "http://api:8000";
const runId = __ENV.RUN_ID || "load";
const duration = __ENV.DURATION || "60s";
const vus = Number(__ENV.VUS || 20);
const summaryPath = __ENV.SUMMARY_PATH || "/results/summary.json";

const unexpectedResponses = new Counter("unexpected_responses");
const requestErrors = new Rate("request_errors");
const postEventDuration = new Trend("post_event_duration", true);
const ticketsDuration = new Trend("tickets_duration", true);
const metricsDuration = new Trend("metrics_duration", true);
const healthDuration = new Trend("health_duration", true);

export const options = {
  summaryTrendStats: ["avg", "min", "med", "max", "p(90)", "p(95)", "p(99)"],
  scenarios: {
    steady: {
      executor: "constant-vus",
      vus,
      duration,
      gracefulStop: "10s",
    },
  },
  thresholds: {
    request_errors: ["rate==0"],
  },
};

let lastPayload = null;

function record(response, trend, expected) {
  trend.add(response.timings.duration);
  const valid = expected(response);
  requestErrors.add(!valid);
  unexpectedResponses.add(valid ? 0 : 1);
  check(response, { "response matches contract": () => valid });
}

function newEvent() {
  const token = `${runId}-${__VU}-${__ITER}`;
  const payload = {
    external_id: `load-event-${token}`,
    event_type: "customer_message",
    ticket_id: `load-ticket-${token}`,
    occurred_at: new Date().toISOString(),
    customer_id: `load-customer-${__VU}`,
    channel: "load-test",
    direction: ["sales", "support", "billing"][__VU % 3],
    text: "Deterministic HTTP load regression event",
  };
  lastPayload = payload;
  const response = http.post(`${baseUrl}/api/events`, JSON.stringify(payload), {
    headers: { "Content-Type": "application/json" },
    tags: { endpoint: "post_event" },
  });
  record(response, postEventDuration, (item) => {
    if (item.status !== 202) return false;
    try {
      return item.json("outcome") === "created";
    } catch (_) {
      return false;
    }
  });
}

function duplicateEvent() {
  if (lastPayload === null) {
    newEvent();
    return;
  }
  const response = http.post(`${baseUrl}/api/events`, JSON.stringify(lastPayload), {
    headers: { "Content-Type": "application/json" },
    tags: { endpoint: "post_event" },
  });
  record(response, postEventDuration, (item) => {
    if (item.status !== 202) return false;
    try {
      return item.json("duplicate") === true && item.json("outcome") === "duplicate";
    } catch (_) {
      return false;
    }
  });
}

export default function () {
  const choice = Math.random() * 100;
  if (choice < 80) {
    newEvent();
  } else if (choice < 90) {
    duplicateEvent();
  } else if (choice < 95) {
    const direction = ["sales", "support", "billing"][__ITER % 3];
    const response = http.get(`${baseUrl}/api/tickets?direction=${direction}&limit=200`, {
      tags: { endpoint: "tickets" },
    });
    record(response, ticketsDuration, (item) => item.status === 200);
  } else if (choice < 98) {
    const response = http.get(`${baseUrl}/api/metrics`, { tags: { endpoint: "metrics" } });
    record(response, metricsDuration, (item) => item.status === 200);
  } else {
    const response = http.get(`${baseUrl}/health`, { tags: { endpoint: "health" } });
    record(response, healthDuration, (item) => item.status === 200);
  }
}

export function handleSummary(data) {
  return { [summaryPath]: JSON.stringify(data, null, 2) };
}
