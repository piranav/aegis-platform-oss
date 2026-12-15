// Load test for the governance gateway (POST /v1/evaluate) with k6.
//
//   AEGIS_API_URL=https://api.example.com AEGIS_API_KEY=aeg_... k6 run deploy/loadtest/evaluate.js
//   ... k6 cloud run deploy/loadtest/evaluate.js     # results in Grafana Cloud k6
//
// Each API key is limited to AEGIS_RATE_LIMIT_REQUESTS per minute (120 by default). Raise it in
// /opt/aegis/.env for the test (then `bin/deploy <current tag>`), or pass several agent keys
// comma-separated in AEGIS_API_KEY. PEAK_RPS sets the top arrival rate (default 20/s).
import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";

const BASE = (__ENV.AEGIS_API_URL || "").replace(/\/$/, "");
const KEYS = (__ENV.AEGIS_API_KEY || "").split(",").map((k) => k.trim()).filter(Boolean);
const PEAK = Number(__ENV.PEAK_RPS || 20);
const rateLimited = new Counter("aegis_rate_limited");

export const options = {
  scenarios: {
    ramp: {
      executor: "ramping-arrival-rate",
      startRate: 1,
      timeUnit: "1s",
      preAllocatedVUs: 20,
      maxVUs: 200,
      stages: [
        { target: Math.ceil(PEAK / 4), duration: "1m" },
        { target: Math.ceil(PEAK / 2), duration: "2m" },
        { target: PEAK, duration: "2m" },
        { target: 0, duration: "30s" },
      ],
    },
  },
  thresholds: {
    "http_req_failed{expected:yes}": ["rate<0.01"],
    "http_req_duration{action:read}": ["p(95)<300"],
    "http_req_duration{action:email}": ["p(95)<400"],
    "http_req_duration{action:transfer}": ["p(95)<400"],
  },
};

// A realistic mix: mostly harmless reads, some outbound email, a few risky transfers.
const ACTIONS = [
  { weight: 0.7, tag: "read", tool_name: "read_file", tool_args: { path: "/srv/reports/q3.csv" } },
  { weight: 0.2, tag: "email", tool_name: "send_email", tool_args: { to: "customer@example.com", body: "Your order shipped" } },
  { weight: 0.1, tag: "transfer", tool_name: "transfer_money", tool_args: { amount: 25000, to_account: "DE00 0000" } },
];

function pick() {
  let r = Math.random();
  for (const action of ACTIONS) {
    if ((r -= action.weight) <= 0) return action;
  }
  return ACTIONS[0];
}

export function setup() {
  if (!BASE || KEYS.length === 0) throw new Error("Set AEGIS_API_URL and AEGIS_API_KEY");
  const health = http.get(`${BASE}/healthz`);
  if (health.status !== 200) throw new Error(`API not healthy: ${health.status}`);
}

export default function () {
  const action = pick();
  const key = KEYS[(__VU + __ITER) % KEYS.length];
  const response = http.post(
    `${BASE}/v1/evaluate`,
    JSON.stringify({
      agent_name: "k6-load-test",
      tool_name: action.tool_name,
      tool_args: action.tool_args,
      user_id: `load-user-${__VU}`,
      session_id: `k6-${__VU}`,
    }),
    {
      headers: { "content-type": "application/json", "x-api-key": key },
      tags: { action: action.tag, expected: "yes" },
      responseCallback: http.expectedStatuses(200, 429),
    },
  );
  if (response.status === 429) rateLimited.add(1);
  check(response, {
    "decision returned": (r) => r.status !== 200 || ["allow", "deny", "escalate"].includes(r.json("decision")),
  });
}
