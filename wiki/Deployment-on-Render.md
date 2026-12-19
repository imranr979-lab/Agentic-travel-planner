# Deployment on Render

## Prerequisites
- A Render **Web Service** built from the repo's `Dockerfile` (Python 3.11 slim)
- A Render **PostgreSQL** instance (use its **Internal Database URL** when both are in the same region)

## Environment variables
Set at least: `GROQ_API_KEY`, `TAVILY_API_KEY`, `OPENWEATHER_API_KEY`, `DATABASE_URL`. Recommended: `METRICS_TOKEN`, `EVAL_STORE=postgres`. See [Configuration](Configuration).

## Steps
Optional: create the service and database from `render.yaml` (New, Blueprint). Set the `sync: false` secrets in the dashboard.
1. Push to GitHub. Render builds the Docker image and starts `uvicorn app:app --host 0.0.0.0 --port $PORT`.
2. Wait until the service shows **Live**, then open `/health`.
3. Run the canary: `python -m evals.canary --url https://YOUR-APP.onrender.com`.

## Notes
- The `Dockerfile` uses `$PORT` set by Render. For local `python app.py`, set `reload=False` in production or use the Docker command (a reloading Windows server can leave an orphaned worker holding port 8000).
- The free tier sleeps when idle; the first request can take 1 to 2 minutes.
- Render's database closes idle connections. The app uses a health-checked connection pool, which avoids "the connection is closed".
- Render's disk is ephemeral. Use `EVAL_STORE=postgres` to keep evaluation traces.
- Files in `static/` and `templates/` are cached by browsers. The page links assets with a `?v=` query; bump it when you change CSS or JS.

## Observability on Render (Prometheus + Grafana)
`render.yaml` defines a **private** Prometheus service (`travel-planner-prometheus`, scrapes the app over Render's private network with the Bearer token) and a login-protected Grafana (`travel-planner-grafana`, dashboard and data source provisioned). The token lives in the env var group `travel-planner-shared` (`generateValue: true`), so it is never committed.

- New setup: New, Blueprint, pick the repo; then set `GF_SECURITY_ADMIN_PASSWORD` and `GF_SERVER_ROOT_URL` for Grafana in the dashboard.
- Existing service with a hand-set `METRICS_TOKEN`: either keep that variable and add it by hand to the Prometheus service, or remove it before applying the blueprint, otherwise Render sees two definitions.
- Autoscaling (`scaling` block) needs a Professional workspace; delete the block on Starter.
- Alerts: Prometheus evaluates `alert-rules.yaml`; route them with Grafana alerting (contact point) because there is no Alertmanager here.
- Files: `infra/observability/render/{prometheus,grafana}/`. Status: written and parsed, not applied by the author.

## Other clouds
[AWS](Deployment-on-AWS), [Google Cloud](Deployment-on-GCP), [Azure](Deployment-on-Azure).

## AWS alternative
See [Infrastructure as Code](Infrastructure-as-Code).
