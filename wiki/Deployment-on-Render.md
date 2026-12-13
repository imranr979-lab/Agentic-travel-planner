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

## AWS alternative
See [Infrastructure as Code](Infrastructure-as-Code).
