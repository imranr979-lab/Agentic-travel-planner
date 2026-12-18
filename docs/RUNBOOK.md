# Runbook

Every alert links to a section here. Start with: is the app up (`/health`), is it ready (`/ready` names the failing check), what changed (last deploy), and the dashboard "Travel Planner: SLOs".

## error-budget-burn
Alerts: `TravelErrorBudgetFastBurn`, `TravelErrorBudgetSlowBurn`.
1. Dashboard panel "Error budget burn rate": is it still burning or already recovered?
2. `sum by (outcome) (increase(travel_requests_total[1h]))` - which outcome grew: `error` (provider or our bug; split with `sum by (tool) (increase(travel_tool_calls_total{ok="false"}[1h]))`), `blocked` (guardrail: attack or false positives), `escalated` (revision limit)?
3. Provider problem: check the provider status page; if the LLM is down the app answers with a friendly error, so wait and communicate. Our bug: find the request id in the JSON logs, open the trace by `trace_id`.
4. Recent deploy? Roll back: ECS `aws ecs update-service --task-definition <previous>`; Render "Rollback"; k8s `kubectl -n travel-planner rollout undo deploy/travel-planner`.
5. After mitigation write an RCA (template below) within 48 hours.

## saturation
Alerts: `TravelSaturated`, `TravelInflightNearLimit`.
1. Panel "Saturation": in-flight runs vs `MAX_CONCURRENT_RUNS`, load-shed and rate-limited counters.
2. Load shedding is working as designed (503 + Retry-After). If it is sustained, scale out (autoscaling max reached? raise `max_tasks` / HPA max) or raise `MAX_CONCURRENT_RUNS` only if CPU/memory have headroom.
3. If caused by one client, check the audit log by client address and block it at the WAF.

## security-event
Alerts: `TravelToolDenied`, `TravelInjectionSpike`, `TravelSecretRedacted`.
1. `TravelSecretRedacted` is an incident: a secret-shaped string reached the output filter. Find the request id, identify the source (tool output or model), **rotate the secret**, review logs for others.
2. `TravelToolDenied`: an agent tried a tool outside its allow-list. Treat as likely indirect injection; find the tool result that carried the instruction (trace id), add a pattern or remove the source.
3. `TravelInjectionSpike`: usually scanning or a demo with attack text. Check client addresses; add a WAF rule if one source dominates.

## cost-spike
`TravelCostSpike`: compare `travel_llm_cost_usd_total` to the baseline; look for retries or a client looping. Rate limits and `MAX_REVISIONS` bound the worst case.

## database
`/ready` returns 503 `database`: tasks stay in service (liveness is independent) but new plans fail. Check RDS/Cloud SQL/Flexible Server health, connection count, storage. Restore from the latest backup if corrupted.

## RCA template
Summary - Impact (users, duration, SLO budget used) - Timeline (UTC) - Root cause and contributing factors - What went well/badly - Action items with owner and date (detect, mitigate, prevent).
