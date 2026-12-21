# Scalability and reliability

A plan takes 20 to 90 seconds and costs several LLM calls, so the system scales by **bounded admission**, not raw throughput.

1. Per-client rate limit (429), then a concurrency cap per instance (503 + `Retry-After`): the service degrades by refusing, never by falling over.
2. Horizontal scale: ECS target tracking (CPU and requests per target), Kubernetes HPA, Render `scaling` block (Professional workspace).
3. State lives in Postgres (LangGraph checkpoints), so any instance can resume an approval; no sticky sessions.
4. Graceful shutdown: `--timeout-graceful-shutdown 30`, ECS `stopTimeout` 35 s and ALB deregistration delay 120 s, k8s termination grace period.
5. Liveness (`/health`) never touches the database; readiness (`/ready`) does, so a database blip stops new traffic without restarting healthy pods.
6. Rolling deploys keep full capacity (ECS min healthy 100%); the circuit breaker rolls back a crashing image (demonstrated in the AWS sandbox).
7. Load test: `k6 run -e BASE_URL=https://staging-host loadtest/k6-travel.js`. Pass = `/health` p95 under 300 ms while plans run, refusals carry `Retry-After`, no 5xx other than 503.

Design notes: rate limiting is per instance, with the WAF rate rule as the global backstop; admission is bounded rather than queued, so a burst is refused with a clear retry hint instead of being delayed. SLOs: `docs/SLO.md`. Incidents: `docs/RUNBOOK.md`.
