# Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `pip install` fails building `pydantic-core` (needs `link.exe`) | Python 3.14 has no prebuilt wheel for old pins | Use Python 3.12 in a fresh env, or loosen the `pydantic` pin |
| `GROQ_API_KEY is not defined` in a notebook | `.env` not loaded | `load_dotenv()` then `os.getenv("GROQ_API_KEY")` |
| Groq `429 ... tokens per day (TPD)` | Free-tier daily quota used up | Wait for the window to reset, use a smaller model via `GROQ_MODEL`, or upgrade |
| Groq `413` / per-minute limit | Prompt too large | Already clipped; wait a minute and retry |
| `the connection is closed` | Idle PostgreSQL connection dropped | Use the pooled checkpointer (default) |
| `Connection closed` from an MCP server | Wrong Python path or server crashed at start | Run `python custom_weather_mcp_server.py` directly and read the error |
| Weather MCP disabled | `OPENWEATHER_API_KEY` missing or not yet active | Add the key; new keys can take a while to activate |
| AviationStack `function_access_restricted` | Free plan blocks list endpoints | Expected; fares use Tavily |
| GUI stuck on old behavior | Old Python process still on port 8000 (Windows) | `netstat -ano \| findstr :8000`, `taskkill /PID <pid> /F`, restart |
| Layout or JS not updating | Browser cache | Bump `?v=` in `index.html`, hard refresh (Ctrl+F5) |
| Red "Offline" badge | `/health` unreachable | Open the app via `http://127.0.0.1:8000`, not by opening the HTML file |
| Canary shows `rate limited` | Groq quota | Drop `--full`, run it less often |

## Useful commands
```bash
python check_db.py                         # database connectivity (if you keep this script)
python -m evals.offline                    # does the graph still behave?
curl http://127.0.0.1:8000/health          # which MCP servers are configured
```
| Run ended with `escalated: true` | Revision limit reached with policy `escalate` | Expected: a human follows up. Raise `MAX_REVISIONS` or set `REVISION_LIMIT_POLICY=finalize` if you prefer the old behaviour |
| `/metrics` returns 401 | `METRICS_TOKEN` is set | Send `X-Metrics-Token`; for Prometheus scrape privately or via a proxy that adds the header |
| No traces in the collector | `OTEL_EXPORTER_OTLP_ENDPOINT` unset or collector unreachable | Set it (for example `http://otel-collector:4318`); check the collector logs |
