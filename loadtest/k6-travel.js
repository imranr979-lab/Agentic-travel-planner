// Load test for the Travel Planner. Plans call an LLM and take 20-90 s, so this tests admission control, not raw RPS.
//   k6 run -e BASE_URL=https://your-host -e API_TOKEN=... loadtest/k6-travel.js       (use staging, never production)
// Pass criteria: no 5xx other than 503 load-shed (with Retry-After), p95 of /health < 300 ms while plans are running,
// 429/503 appear once offered load exceeds RATE_LIMIT_PER_MIN / MAX_CONCURRENT_RUNS (the system degrades by refusing, not by falling over).
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';

const shed = new Counter('load_shed_503');
const limited = new Counter('rate_limited_429');
export const options = {
  scenarios: {
    plans: { executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1m', preAllocatedVUs: 50, maxVUs: 100,
      stages: [{ target: 10, duration: '2m' }, { target: 40, duration: '5m' }, { target: 0, duration: '1m' }] },
    health: { executor: 'constant-arrival-rate', rate: 5, timeUnit: '1s', duration: '8m', preAllocatedVUs: 5, exec: 'health' },
  },
  thresholds: {
    'http_req_duration{kind:health}': ['p(95)<300'],
    'http_req_failed{kind:plan}': ['rate<0.5'],
  },
};
const base = __ENV.BASE_URL;
const headers = { 'Content-Type': 'application/json', ...(__ENV.API_TOKEN ? { Authorization: `Bearer ${__ENV.API_TOKEN}` } : {}) };

export default function () {
  const res = http.post(`${base}/api/travel`, JSON.stringify({ message: '3 days in Lisbon in May, mid budget, love food' }),
    { headers, tags: { kind: 'plan' }, timeout: '180s' });
  if (res.status === 503) { shed.add(1); check(res, { '503 has Retry-After': (r) => !!r.headers['Retry-After'] }); }
  else if (res.status === 429) { limited.add(1); }
  else { check(res, { 'plan ok or awaiting approval': (r) => r.status === 200 }); }
  sleep(1);
}
export function health() { http.get(`${base}/health`, { tags: { kind: 'health' } }); }
