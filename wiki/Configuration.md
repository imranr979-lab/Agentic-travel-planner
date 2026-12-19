# Configuration

Set these in `.env` locally or in the Render environment. Only `GROQ_API_KEY` is strictly required.

## Keys and services
| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` | Groq LLM access (required) |
| `GROQ_MODEL` | Model name, default `openai/gpt-oss-120b` |
| `TAVILY_API_KEY` | Tavily MCP (flights and hotels web search) |
| `OPENWEATHER_API_KEY` | Custom weather MCP server |
| `AVIATIONSTACK_API_KEY` | Optional AviationStack MCP (needs `uv`; free plan blocks list endpoints) |
| `DATABASE_URL` | PostgreSQL URL for LangGraph checkpoints (`sslmode=require` is added if missing) |

## Behavior
| Variable | Default | Purpose |
|---|---|---|
| `CHECKPOINTER` | `postgres` | `memory` uses an in-memory saver (state lost on restart) |
| `MAX_REVISIONS` | `3` | "Request changes" rounds allowed before the limit policy applies |
| `REVISION_LIMIT_POLICY` | `escalate` | `escalate` or `finalize` (see [Architecture](Architecture)) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Enables OpenTelemetry trace export |
| `DB_POOL_MAX` | `5` | PostgreSQL pool size |
| `LOG_LEVEL` | `INFO` | Logging level |

## MCP and weather server
| Variable | Default | Purpose |
|---|---|---|
| `MCP_TOOL_TIMEOUT` | `45` | Seconds per tool attempt |
| `MCP_TOOL_RETRIES` | `2` | Extra attempts after the first |
| `MCP_MAX_RESULT_CHARS` | `20000` | Truncate very large tool results |
| `WEATHER_MCP_SERVER` | `custom_weather_mcp_server.py` | Path to the weather MCP server |
| `WEATHER_CACHE_TTL_SECONDS` | `600` | Weather cache lifetime, `0` disables |
| `WEATHER_HTTP_TIMEOUT` | `10` | OpenWeather request timeout (seconds) |
| `OPENWEATHER_BASE_URL` | OpenWeather default | Override the API base URL |
| `AVIATION_MCP_COMMAND` / `AVIATION_MCP_ARGS` | `uvx` / `aviationstack-mcp` | How the AviationStack MCP is started |

## Evaluation and monitoring
See [Evaluation](Evaluation): `EVAL_STORE`, `EVAL_DB`, `EVAL_STORE_TEXT`, `METRICS_TOKEN` and the `EVAL_MAX_*` alert thresholds.

## Security, scalability and logging
| Variable | Purpose |
|---|---|
| `APP_ENV` | `production` hides `/docs` and `/openapi.json` |
| `LOG_FORMAT` | `json` for one JSON object per line (cloud log pipelines) |
| `AUTH_MODE` | `off` (default), `apikey` or `oidc`; see [Security](Security) |
| `API_KEYS` | `name:role:sha256hex,...` (hashes only) |
| `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL`, `OIDC_ROLE_CLAIM` | OIDC token validation |
| `RATE_LIMIT_PER_MIN` | Per-client requests per minute per instance (default 30) |
| `MAX_CONCURRENT_RUNS` | Agent runs per instance before 503 (default 8) |
| `MAX_BODY_BYTES` | Request body cap (default 65536) |
| `TRUSTED_PROXY_HOPS` | How many proxies to trust for `X-Forwarded-For` (ALB = 1) |
| `TOOL_POLICY` | `enforce` (default), `audit` or `off` |
| `READINESS_REQUIRED` | Keys `/ready` must find (default the three provider keys) |
| `LLM_USD_PER_1M_TOKENS` | Price used for the estimated-cost metric |

## Security notes
- Never commit `.env`. Rotate any key that appears in a log, screenshot or chat.
- The Tavily MCP URL contains the API key, so the `httpx` and `httpcore` loggers are set to WARNING to keep it out of logs.
- Set `METRICS_TOKEN` to protect `/api/metrics`.
