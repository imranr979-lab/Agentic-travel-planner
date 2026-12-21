# Security

Full analysis: `docs/THREAT_MODEL.md` (STRIDE + OWASP LLM Top 10, with residual risks). This page lists the controls and the settings.

| Layer | Control | Setting |
|---|---|---|
| Input | Deterministic prompt-injection screen, then LLM guardrail | always on |
| Tools | Per-agent allow-list (flight_agent, hotel_agent, weather_agent each see only their tools); tool output sanitised before the LLM sees it | `TOOL_POLICY=enforce` (`audit` logs only, `off` disables) |
| Output | Secret-shaped strings redacted from every response | always on |
| Identity | API keys (hashed) or OIDC/JWT; roles viewer < planner < admin | `AUTH_MODE=off|apikey|oidc`, `API_KEYS`, `OIDC_ISSUER`, `OIDC_AUDIENCE` |
| Abuse | Per-client token bucket (429), concurrency cap (503 + Retry-After), body-size cap | `RATE_LIMIT_PER_MIN`, `MAX_CONCURRENT_RUNS`, `MAX_BODY_BYTES` |
| HTTP | CSP, HSTS, `X-Content-Type-Options`, no-store on `/api`, request ids, `/docs` off | `APP_ENV=production` |
| Operations | `/metrics` needs the token; `/ready` names failing checks only; content-free audit log | `METRICS_TOKEN` (16+ chars), `READINESS_REQUIRED` |
| Secrets | Secrets Manager / k8s secret / Render env; never in git or logs | rotate anything exposed |
| Platform | KMS encryption, WAF, private database, default-deny NetworkPolicy, non-root container, Pod Security `restricted` | Terraform and `infra/k8s` |
| Pipeline | gitleaks, pip-audit, Trivy (image and IaC), SBOM | `.github/workflows/security.yml` |

API keys: `python -m auth new-key` prints a key once and its hash; store only the hash in `API_KEYS="name:role:sha256hex"`.
OIDC needs the optional dependency: `docker build --build-arg WITH_OIDC=1 .`.
Cloud-native AI guardrails (Amazon Bedrock Guardrails, Azure AI Content Safety, Google Cloud Model Armor): [Guardrails](Guardrails). Attestations such as SOC 2, HIPAA or FedRAMP are issued per organisation; this page documents the controls that support a customer security review.
