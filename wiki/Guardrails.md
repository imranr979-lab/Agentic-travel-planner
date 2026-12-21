# Guardrails

Guardrails run in layers so that no single control is the only line of defence. Every request is screened before any agent runs, and every response is screened before the user sees it.

## The request path
`User text -> Local rules -> Cloud guardrail -> Topical LLM guardrail -> Agents + human approval -> Local redaction -> Cloud guardrail -> User`

| Layer | Purpose | Cost and behaviour |
|---|---|---|
| Local rules | Deterministic prompt-injection screen; secret-shaped strings redacted from output | Always first; free; no network hop; works if a cloud is down |
| Cloud guardrail service | Managed classifiers for harmful content, prompt attacks, sensitive data | Selected by `GUARDRAIL_PROVIDER`; first provider that blocks wins |
| Topical LLM guardrail | Relevance and safety for a travel assistant | Blocked requests stop with a stated reason |
| Tool policy | Per-agent tool allow-lists; tool output sanitised | `TOOL_POLICY=enforce` |

## One interface, three cloud services
```
GUARDRAIL_PROVIDER=local,bedrock       # AWS
GUARDRAIL_PROVIDER=local,modelarmor    # Google Cloud
GUARDRAIL_PROVIDER=local,azure         # Azure
GUARDRAIL_FAIL_MODE=open               # or closed for regulated workloads
GUARDRAIL_TIMEOUT_S=3
```
Implementation: `guardrail_providers.py`. Each provider returns PASS, MASK or BLOCK with a reason.

| | Amazon Bedrock Guardrails | Google Cloud Model Armor | Azure AI Content Safety (Microsoft Foundry) |
|---|---|---|---|
| API used | `ApplyGuardrail` on input and output | `sanitizeUserPrompt`, `sanitizeModelResponse` | `text:analyze` and Prompt Shields (`text:shieldPrompt`) |
| Screens | Content filters, prompt attacks, PII mask or block, denied topics | Responsible-AI filters, injection and jailbreak, malicious URLs, sensitive data | Hate, self-harm, sexual and violence severity; jailbreak and injection |
| Policy lives in | A guardrail resource created by Terraform | A Model Armor template created by Terraform | Severity threshold `AZURE_CS_MAX_SEVERITY` plus Prompt Shields |
| Application identity | ECS task role limited to `bedrock:ApplyGuardrail` | Workload Identity with `roles/modelarmor.user` | Microsoft Entra workload identity, role Cognitive Services User |
| Keys | None | None | None; local key authentication disabled |

Microsoft positions Content Safety as part of Foundry's safety capabilities, and Prompt Shields are part of Foundry guardrails.

## What ran in the sandbox runs
- **AWS:** Bedrock Guardrails evaluated live requests through the ECS task role.
- **Google Cloud:** Model Armor flagged a message containing a malicious URL (`malicious_uris`) and the request was blocked.
- **Azure:** Content Safety was called with the pod's managed identity (5 calls recorded). In the application UI a normal Paris plan passed, a violent prompt was blocked by the model guardrail in about 1.5 s, and a prompt injection was blocked by local rules in 23 ms.

## Operating policy
- Local rules always run first, so the common attack is stopped without a network call.
- Fail mode is open by default; regulated workloads set closed.
- Metrics: `travel_guardrail_provider_calls_total{provider,direction,result}`, `travel_guardrail_provider_seconds`, `travel_guardrail_events_total`. Alert on `result="error"` rising.
- The cloud guardrail packages are optional at build time: `docker build --build-arg WITH_CLOUD_GUARDRAILS=1 .`

## Edge protection (separate from the AI guardrail)
| AWS | Google Cloud | Azure |
|---|---|---|
| AWS WAF managed rules and per-IP rate limit | Cloud Armor: XSS and SQLi rules (priority 500) ahead of a throttle (priority 1000) | Application Gateway WAF policy: OWASP 3.2 in Prevention mode, IP allow-list (priority 10), rate limit (priority 20) |

More: [Security](Security) · [QA Tools and Cloud Guardrails](QA-and-Guardrails) · [Cloud Comparison](Cloud-Comparison)
