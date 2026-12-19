# QA tools and cloud-native guardrails

Two optional layers on top of the existing offline/online evaluation and the local security rules.
Both are **off by default**; the app behaves exactly as before until you turn them on.

## 1. Guardrails: one interface, four options

Request path: `user text -> [local rules] -> [cloud provider] -> topical LLM guardrail -> agents -> final agent -> [local redaction] -> [cloud provider] -> user`.

| Option | Where it runs | Switch | What it adds |
|---|---|---|---|
| Local rules | in the app (always first) | none | prompt-injection patterns, secret redaction. Free, no network hop, works when a cloud is down |
| Amazon Bedrock Guardrails | AWS `ApplyGuardrail` API | `GUARDRAIL_PROVIDER=bedrock` | content filters, prompt-attack filter, PII mask/block, denied topics |
| Azure AI Content Safety | Azure `text:analyze` + Prompt Shields | `GUARDRAIL_PROVIDER=azure` | hate/self-harm/sexual/violence severity, jailbreak detection on input |
| Google Cloud Model Armor | `sanitizeUserPrompt` / `sanitizeModelResponse` | `GUARDRAIL_PROVIDER=modelarmor` | responsible-AI filters, injection/jailbreak, malicious URLs, sensitive data |
| Databricks Unity AI Gateway | in front of the model | point the LLM base URL at the gateway | per-request guardrails (PII, safety, injection), rate limits and budgets, usage logs |

Combine providers with a comma list (`GUARDRAIL_PROVIDER=bedrock,azure`); the first block wins. Local always runs first.

Settings: `GUARDRAIL_FAIL_MODE=open|closed` (what to do when a provider errors: default `open`, matching the existing topical guardrail; regulated workloads should use `closed`), `GUARDRAIL_TIMEOUT_S` (default 3).
`GET /ready` reports missing provider settings by name, never by value.

### Turn one on

**AWS** (sandbox): `terraform -chdir=infra/terraform/aws apply -var enable_bedrock_guardrail=true` creates the guardrail, the `bedrock:ApplyGuardrail` permission on the task role, and the container variables (`GUARDRAIL_PROVIDER`, `BEDROCK_GUARDRAIL_ID`, `BEDROCK_GUARDRAIL_VERSION`). The task role needs no keys. Check the region supports Bedrock Guardrails first.

**Azure**: `terraform -chdir=infra/terraform/azure apply -var enable_content_safety=true`, then set `GUARDRAIL_PROVIDER=azure` and `AZURE_CONTENT_SAFETY_ENDPOINT=<output content_safety_endpoint>` in the config map. Key authentication is disabled on the resource; the pod's workload identity gets the *Cognitive Services User* role, and the app uses `azure-identity` (add it to your image: `pip install azure-identity`).

**Google Cloud**: `terraform -chdir=infra/terraform/gcp apply -var enable_model_armor=true`, then set `GUARDRAIL_PROVIDER=modelarmor` and `MODEL_ARMOR_TEMPLATE=<output model_armor_template>`. Workload Identity supplies credentials; add `google-auth` to the image.

**Databricks**: create a model service for the LLM in Unity AI Gateway, attach the built-in guardrails you need, and set the app's LLM base URL and token to the gateway endpoint. No app code changes; the gateway also gives you rate limits, spend caps and usage tracking. Because it guards the model call (not the user text before the supervisor), pair it with the local rules.

### Design trade-offs
- **Fail open vs closed.** Open keeps the travel app answering during a provider outage; closed refuses. A travel plan is low-stakes, so the default is open. Insurance, telecom and finance projects in `Multi_Agent_Industry_Projects.docx` default to closed.
- **Latency.** Each cloud call adds one network round trip on input and one on output (typically tens to a few hundred ms; measure yours via `travel_guardrail_provider_seconds`). Local rules short-circuit obvious attacks before any call.
- **Cost.** Cloud guardrails bill per text unit or request. Output checks double the number of calls; disable them by omitting the provider if input checks suffice.
- **Streaming.** The app returns a finished plan, so the output check sees complete text. A streaming UI would need chunked checks.
- **Vendor lock-in.** The interface keeps the cloud service replaceable; policy definitions (filter strengths, PII lists) still live in each cloud.
- **Indirect injection.** Tool/web results are cleaned by the local sanitiser. Azure Prompt Shields can also scan documents (`documents` field); not wired, because it adds one call per tool result.

Metrics: `travel_guardrail_provider_calls_total{provider,direction,result}`, `travel_guardrail_provider_seconds`, and the existing `travel_guardrail_events_total`. Add an alert on `result="error"` rising: that means your safety layer is failing open.

## 2. QA tools

The offline harness answers "did the agent behave" (routing, trajectory, HITL, guardrails). These tools answer "is the answer good".

| Tool | Role | In this repo | Status |
|---|---|---|---|
| DeepEval | answer metrics (pattern, Faithfulness, AnswerRelevancy) | `evals/qa/adapters.py` | pattern check run for real; LLM-graded metrics run end to end with a **stub** judge (wiring only). A real judge (`--judge groq`) has not been run here |
| RAGAS | StringPresence, Faithfulness | same | StringPresence run for real; Faithfulness needs a real judge, not run here |
| Opik | Contains heuristic; `OpikTracer` for traces | adapters.py, tracing.py | heuristic run; tracer constructs, not run against a server |
| Arize Phoenix | OpenTelemetry/OpenInference traces | `evals/qa/tracing.py` | spans verified with an in-memory exporter; not run against a Phoenix server |
| TruLens | `TruGraph` wrapper | `tracing.wrap_trulens` | wrapper constructs; in my sandbox the process did not exit afterwards, so verify on your machine before using |
| Deepchecks, HoneyHive | evaluation / monitoring platforms | export only | no SDK code. `python -m evals.qa --export cases.jsonl` writes a neutral dataset. HoneyHive's SDK is OpenTelemetry based; follow its docs to add the exporter |
| TestQuality | test management | CI step (commented) | uploads the pytest JUnit file with the vendor CLI; unverified |
| TestStory.ai | generates test cases from user stories | none | a design-time tool: paste the user stories in `docs/`, review its output, add what you keep to `evals/dataset.py` |
| TestTeller | RAG agent that generates test cases from docs and code | none | same: a generator you run by hand, then curate |

Run:
```
pip install -r requirements.txt -r requirements-qa.txt
python -m evals.qa --mode mock --adapters deepeval,ragas,opik --judge none --export evals/results/qa-cases.jsonl
python -m evals.qa --mode live --adapters deepeval,ragas --judge groq      # real judge; spends tokens; needs GROQ_API_KEY
```
Telemetry from DeepEval, RAGAS and Opik is switched off by default in `evals/qa/__init__.py`.

Turn on tracing (each needs its own endpoint; **prompts and answers are sent to it**, so use a collector you control):
- Phoenix: `PHOENIX_COLLECTOR_ENDPOINT=http://phoenix:6006/v1/traces` (with `OTEL_EXPORTER_OTLP_ENDPOINT` set, the existing tracer provider also feeds Phoenix).
- Opik: `OPIK_URL_OVERRIDE=http://opik:5173/api` (self-hosted) or `OPIK_API_KEY` (cloud), and remove `OPIK_TRACK_DISABLE`.

### Choosing among them
Pick one metrics library (DeepEval or RAGAS) for CI gates and one trace UI (Phoenix or Opik) for production debugging; running all of them multiplies judge cost and gives overlapping numbers. LLM judges disagree with each other and with people: keep human approve/reject rates (already in `/api/metrics`) as the ground truth and treat judge scores as a trend line.
