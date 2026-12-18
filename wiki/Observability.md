# Observability

The project keeps its custom online-evaluation traces (`evals/online.py`) and also exposes the same facts in the formats operations teams use.

| Signal | Where | Notes |
|---|---|---|
| Metrics | `GET /metrics` (Prometheus text) | `travel_requests_total{kind,outcome}`, `travel_request_seconds`, `travel_node_seconds{node}`, `travel_tool_calls_total{tool,ok}`, `travel_llm_tokens_total`, `travel_revisions`, `travel_escalations_total`. Same token protection as `/api/metrics`: send `X-Metrics-Token: <token>` **or** `Authorization: Bearer <token>`. Labels are low-cardinality: no thread ids, no user text. |
| Traces | OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set | FastAPI auto-instrumentation plus one span per agent run (`travel.start`, `travel.resume`). No-op when unset. |
| Alerts | `infra/observability/alert-rules.yaml` | Error rate, p95 latency, MCP tool failure rate, escalations, token-spend spike, target down. CloudWatch alarms cover the AWS path. |
| Dashboard | `infra/observability/grafana/travel-planner.json` | Provisioned automatically by the compose stack (dashboard "Travel Planner: SLOs"). |
| Canary | `python -m evals.canary` | Synthetic requests against the deployed app (online evaluation with known inputs). |
| Logs (AWS) | CloudWatch log group `/ecs/travel-planner` | App and OTel collector sidecar output. |

## What has and has not been verified
| Piece | Status |
|---|---|
| Metrics token check (`_metrics_authorized` in `app.py`) | 5 unit tests pass (34 tests in the whole suite). On the local compose stack: no token returned 401, `X-Metrics-Token` returned 200, `Authorization: Bearer` returned 200 |
| Local stack: app + Postgres + OTel collector + Prometheus + Grafana | **Verified 2026-12-17.** All containers up; `/metrics` returned 401 without the token and 200 with the Bearer token; Prometheus Targets showed `travel-planner` **UP (1/1)** at `http://app:8000/metrics`; after real trip requests the Grafana dashboard "Travel Planner: SLOs" showed requests by outcome, plan latency, per-node p95, revision rounds, tokens per hour and LLM calls per request. MCP tool failures and Escalations showed no data / 0 because none occurred |
| Render | `/metrics` returned 200 with `X-Metrics-Token`. Prometheus and Grafana were run against the Render deployment (reported by the owner; no targets-page or dashboard output was shared in this session, so add screenshots as evidence). The no-token 401 was not confirmed on Render |
| AWS sandbox (destroyed the same day) | `/health` 200 and `/metrics` 403 through the ALB; CloudWatch logs and target-group health read; ECS deployment events and the circuit breaker watched. CloudWatch alarms and the SNS topic were created by Terraform but never fired or tested. Prometheus and Grafana were not run on AWS |
| OTLP traces reaching a backend | Not verified, and none is configured: the collector's only exporter is `debug` (writes spans to the collector log, with prompt and response attributes stripped). Add an OTLP backend (Tempo, Honeycomb, Datadog, X-Ray) in `infra/observability/otel-collector.yaml` to keep traces |
| `alert-rules.yaml` | Syntax checked by CI (`promtool check rules`); rules never fired against real traffic. The Error ratio panel's axis reached about 10000% during low-traffic testing; not yet traced to a specific request |
| Dashboard queries | Three panels (Error ratio, Revision rounds, LLM calls per request) divided by `clamp_min(..., 1e-9)` and showed absurd values (LLM calls per request about 2.3 million) when the request rate was briefly zero. Now divided by `(rate > 0)`, so they show No data instead |

## 1. Choose and protect the metrics token
The token is a shared secret you invent; nothing issues it. Generate a random one and keep it out of git and out of chat.

PowerShell (Windows PowerShell 5.1 or 7):
```powershell
$b = New-Object byte[] 32
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
$env:METRICS_TOKEN = ($b | ForEach-Object { $_.ToString('x2') }) -join ''
```
Git Bash / Linux / macOS:
```bash
export METRICS_TOKEN="$(openssl rand -hex 32)"
```
`$env:METRICS_TOKEN` only lives in that terminal window. A new window has no value, and a stale value from an older window is the usual cause of an unexpected 401.

Put the same value in `.env` as `METRICS_TOKEN=...` (git-ignored). On Render, add it as an environment variable (`sync: false` in `render.yaml` means you type it in the dashboard once). On AWS it lives in Secrets Manager as `travel-planner/METRICS_TOKEN`.

## 2. Prometheus reads the token from a file
`infra/observability/prometheus.yml` uses `authorization: {type: Bearer, credentials_file: /etc/prometheus/metrics_token}`, so the token never appears in a config file. Create the file before starting the stack (the file must exist; if it does not, Docker creates a *directory* of that name and Prometheus cannot read it). `secrets/` is git-ignored.

PowerShell (writes the value with no trailing newline):
```powershell
New-Item -ItemType Directory -Force secrets | Out-Null
[IO.File]::WriteAllText("$PWD\secrets\metrics_token", $env:METRICS_TOKEN)
```
Git Bash / Linux / macOS:
```bash
mkdir -p secrets && printf '%s' "$METRICS_TOKEN" > secrets/metrics_token
```
If `METRICS_TOKEN` is not set for the app, the app ignores the header; put any placeholder in the file so the mount works.

## 3. Run the local stack
Needs a `.env` with `GROQ_API_KEY`, `TAVILY_API_KEY`, `OPENWEATHER_API_KEY` (and `METRICS_TOKEN`).
```powershell
docker compose -f docker-compose.observability.yml up --build      # add -d to run in the background
docker compose -f docker-compose.observability.yml ps
docker compose -f docker-compose.observability.yml logs app        # app log; add -f to follow
docker compose -f docker-compose.observability.yml down            # stop (add -v to also delete the Postgres volume)
```
| URL | What |
|---|---|
| http://localhost:8000 | App (`/health`, `/metrics`) |
| http://localhost:9090 | Prometheus (Status > Targets: `travel-planner` should be UP; Status > Rules for the alert rules) |
| http://localhost:3000 | Grafana (anonymous viewer; dashboard "Travel Planner: SLOs") |

Two compose settings were needed for the stack to start reliably:
- `db` has a `pg_isready` healthcheck and the app has `depends_on: db: {condition: service_healthy}`, `restart: on-failure`. The app connects to Postgres at import time, so without this it crashed with `PoolTimeout`.
- The compose `DATABASE_URL` ends in `?sslmode=disable`. The app adds `sslmode=require` unless a mode is present, and the local Postgres has no SSL (`server does not support SSL`). Render keeps the default.

## 4. Test the metrics protection
In PowerShell use `curl.exe`, not `curl` (in Windows PowerShell 5.1 `curl` is an alias for `Invoke-WebRequest`). `head`, `grep` and `printf` do not exist in PowerShell either.
```powershell
curl.exe -s -o NUL -w "no token:  %{http_code}`n"  http://localhost:8000/metrics                                           # expect 401
curl.exe -s -o NUL -w "X-Metrics-Token: %{http_code}`n" -H "X-Metrics-Token: $env:METRICS_TOKEN" http://localhost:8000/metrics   # expect 200
curl.exe -s -o NUL -w "Bearer: %{http_code}`n" -H "Authorization: Bearer $env:METRICS_TOKEN" http://localhost:8000/metrics      # expect 200
```
Git Bash / Linux / macOS:
```bash
curl -s -o /dev/null -w "no token:  %{http_code}\n" http://localhost:8000/metrics
curl -s -o /dev/null -w "X-Metrics-Token: %{http_code}\n" -H "X-Metrics-Token: $METRICS_TOKEN" http://localhost:8000/metrics
curl -s -o /dev/null -w "Bearer: %{http_code}\n" -H "Authorization: Bearer $METRICS_TOKEN" http://localhost:8000/metrics
curl -s -H "X-Metrics-Token: $METRICS_TOKEN" http://localhost:8000/metrics | head -20     # first lines of the metrics text
```
Unit tests for the same check:
```powershell
python -m pytest tests/test_metrics_auth.py -q     # 5 tests
python -m pytest -q                                # whole suite (34 passed)
```

## 5. Render
```powershell
$APP_URL = "https://<your-service>.onrender.com"
curl.exe -s -o NUL -w "status: %{http_code}`n" -H "X-Metrics-Token: $env:METRICS_TOKEN" "$APP_URL/metrics"      # 200 observed
curl.exe -s -o NUL -w "no token: %{http_code}`n" "$APP_URL/metrics"                                              # expect 401 (not yet confirmed on Render)
```
To scrape Render from a Prometheus you run yourself (outside Render), use the commented `travel-planner-render` job in `infra/observability/prometheus.yml`: `scheme: https`, `metrics_path: /metrics`, the same Bearer `credentials_file`, and target `<service>.onrender.com`.

If a Render deploy does not start after a commit, check that the blueprint line `autoDeployTrigger: checksPass` matches your setup (it waits for GitHub checks to pass).

## 6. Canary (online evaluation of the deployed app)
```powershell
$APP_URL = "https://<your-service>.onrender.com"      # a plain PowerShell variable, NOT $env:APP_URL unless you set that
python -m evals.canary --url $APP_URL                  # quick: health, MCP servers up, one request
python -m evals.canary --url $APP_URL --full           # also runs the Request changes -> Approve revision loop (3 extra LLM-heavy calls)
```
Options: `--require-mcp tavily,weather` (servers that must be up), `--max-latency 90`, `--timeout 150`. The exit code is non-zero when a check fails, so it can run from a scheduled job (the `render.yaml` cron does this daily). A usage error such as `the following arguments are required: --url` means the URL variable was empty in that shell.

## 7. AWS (ECS Fargate): logs, health and deployment signals
```powershell
$env:AWS_PROFILE = "sandbox"; $region = "us-east-2"
aws logs tail /ecs/travel-planner --follow --region $region                       # live app log
aws logs tail /ecs/travel-planner --since 30m --region $region --filter-pattern "401"   # e.g. Groq "Invalid API Key"
aws ecs describe-services --cluster travel-planner --services travel-planner --region $region `
  --query "services[0].deployments[].{status:status,state:rolloutState,reason:rolloutStateReason,taskdef:taskDefinition}"
aws ecs describe-services --cluster travel-planner --services travel-planner --region $region `
  --query "services[0].events[:10].message"                                       # latest service events
$tg = aws elbv2 describe-target-groups --names travel-planner --region $region --query "TargetGroups[0].TargetGroupArn" --output text
aws elbv2 describe-target-health --target-group-arn $tg --region $region          # Healthy / Unhealthy
$alb = terraform output -raw alb_dns                                              # from infra/terraform/aws/
curl.exe -s -o NUL -w "health: %{http_code}`n"  "http://$alb/health"              # 200
curl.exe -s -o NUL -w "metrics: %{http_code}`n" "http://$alb/metrics"             # 403: blocked on the public listener
```
In the console: **ECS > Clusters > travel-planner > Services > travel-planner**, tabs **Health and metrics**, **Logs**, **Deployments** (circuit breaker status and rollback banner) and **Events**. Target health is under **EC2 > Target groups > travel-planner**.

`/metrics` and `/api/metrics` are blocked with a 403 at the ALB, so Prometheus has to scrape from inside the VPC (or use Amazon Managed Prometheus/Grafana). The collector runs as a sidecar in the task definition.

Reading the signals:
- `401 Invalid API Key` in the log: a provider key secret is wrong or still a placeholder. Check lengths without printing values, then force a new deployment:
```powershell
foreach ($n in "GROQ_API_KEY","TAVILY_API_KEY","OPENWEATHER_API_KEY","METRICS_TOKEN") {
  $v = aws secretsmanager get-secret-value --secret-id "travel-planner/$n" --region $region --query SecretString --output text
  "{0}: length {1}" -f $n, $v.Length       # length 7 = a placeholder
}
aws ecs update-service --cluster travel-planner --service travel-planner --force-new-deployment --region $region
```
- Circuit breaker `Monitoring 1/3 failed tasks` then `Triggered 3/3`: the new revision cannot start; ECS rolls back automatically and the previous task keeps serving. See the Infrastructure-as-Code page for the full failed-release walkthrough.

## 8. Validate the config files
```powershell
docker run --rm -v "${PWD}/infra/observability:/r" --entrypoint promtool prom/prometheus:v2.55.1 check rules /r/alert-rules.yaml
docker compose -f docker-compose.observability.yml config > NUL        # compose file parses
```
CI (`.github/workflows/infra.yml`) runs `promtool check rules`, the collector config validation and the compose config check on every pull request.

## Runbook
| Alert | First checks |
|---|---|
| TravelErrorRateHigh | `/api/metrics` alerts, Groq rate limits (429), recent deploy; roll back if correlated |
| TravelLatencyP95High | `travel_node_seconds` by node (usually flight/hotel web search or LLM), provider status |
| ToolFailureRateHigh | Which tool label is failing; MCP server logs; API key activation |
| EscalationsRising | Read the feedback of escalated threads; adjust agent prompts or MAX_REVISIONS |
| TokenSpendSpike | Retry loops, prompt growth, a single heavy user |

## Troubleshooting what we hit
| Symptom | Cause | Fix |
|---|---|---|
| `docker` is not recognized | Docker Desktop not installed, or the terminal was opened before install | Install Docker Desktop (needs WSL2: `wsl --install` as admin, then restart); open a new terminal |
| Compose app exits with `PoolTimeout` | App started before Postgres was ready | `db` healthcheck + `depends_on: service_healthy` (already in the compose file) |
| `server does not support SSL` | App defaulted to `sslmode=require` against local Postgres | `?sslmode=disable` in the compose `DATABASE_URL` |
| `curl` prints nothing and status `000` | The app is not running or not reachable yet | `docker compose ... ps` and `logs app` |
| 401 with the right token | Stale `$env:METRICS_TOKEN` in this window, or the app was started with a different token | Set the variable again in this window; make `.env`, `secrets/metrics_token` and the app agree; restart the app |
| `printf`, `head`, `grep` not recognized | Those are bash tools, not PowerShell | Use the PowerShell forms above (`Select-Object -First 20`, `Select-String`) or Git Bash |
| `Prometheus target DOWN: 401` | `secrets/metrics_token` is missing, empty or wrong | Recreate the file (section 2) and restart Prometheus |
| `AWS: Unable to locate credentials` in a new terminal | `$env:AWS_PROFILE` is per window | `$env:AWS_PROFILE = "sandbox"`; `aws sso login --profile sandbox` if the session expired |
| `aws` is not recognized after install | The AWS CLI folder is not on PATH | Add `C:\Program Files\Amazon\AWSCLIV2` to PATH; open a new terminal |
