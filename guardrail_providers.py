"""Pluggable guardrail providers: local rules plus cloud-native content-safety services.

One interface, four providers, chosen with environment variables (no code change to switch cloud):

  GUARDRAIL_PROVIDER   comma list, default "local".  Any of: local, bedrock, azure, modelarmor
  GUARDRAIL_FAIL_MODE  "open" (default) or "closed" = what to do when a cloud provider errors or times out
  GUARDRAIL_TIMEOUT_S  per-call timeout in seconds (default 3)

  bedrock      Amazon Bedrock Guardrails  (ApplyGuardrail API)
               BEDROCK_GUARDRAIL_ID, BEDROCK_GUARDRAIL_VERSION (default DRAFT), AWS_REGION; IAM role, no keys in code
  azure        Azure AI Content Safety    (text:analyze + Prompt Shields text:shieldPrompt)
               AZURE_CONTENT_SAFETY_ENDPOINT, optional AZURE_CONTENT_SAFETY_KEY (else Entra ID via azure-identity),
               AZURE_CS_MAX_SEVERITY (block at or above this level, default 4 of 0/2/4/6)
  modelarmor   Google Cloud Model Armor   (sanitizeUserPrompt / sanitizeModelResponse)
               MODEL_ARMOR_TEMPLATE = projects/<p>/locations/<l>/templates/<t>; Application Default Credentials

The local provider always runs first: it is free, has no network hop, and keeps working when a cloud service is down.
Databricks Unity AI Gateway is not a provider here. It sits in front of the model (point the LLM base URL at the gateway
endpoint) and enforces its policies there; see wiki/QA-and-Guardrails.md.

Status: the request/response shapes follow each vendor's published API. The unit tests use mocked HTTP and boto3 clients,
and each provider was exercised against its live service in a sandbox account (Bedrock Guardrails on AWS, Model Armor on
Google Cloud, Azure AI Content Safety with Prompt Shields on Azure).
"""
from __future__ import annotations

import importlib.util
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import security

log = logging.getLogger("travel_planner.guardrails")

try:
    from prometheus_client import Counter, Histogram
    _PROM = True
    CALLS = Counter("travel_guardrail_provider_calls_total", "Guardrail provider calls",
                    ["provider", "direction", "result"])
    LATENCY = Histogram("travel_guardrail_provider_seconds", "Guardrail provider latency", ["provider"],
                        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5))
except Exception:                                   # metrics are optional
    _PROM = False

INPUT, OUTPUT = "input", "output"
MAX_TEXT = 10_000                                   # Azure Content Safety limit per request; fine for the others


@dataclass
class Verdict:
    allowed: bool = True
    provider: str = "none"
    categories: list[str] = field(default_factory=list)
    text: str | None = None            # sanitised text when the provider rewrote it (PII masking), else None
    message: str = ""                  # safe, user-facing explanation when blocked
    error: bool = False                # the provider itself failed (timeout, 5xx, bad config)
    latency_ms: float = 0.0


class Provider(Protocol):
    name: str

    def check(self, text: str, direction: str) -> Verdict: ...


def _blocked_message(provider: str, categories: list[str]) -> str:
    cats = ", ".join(sorted(set(categories))) or "policy"
    return f"This request was blocked by the content-safety policy ({cats}). Please ask a travel-planning question."


# --------------------------------------------------------------------------------------------- local
class LocalProvider:
    name = "local"

    def check(self, text: str, direction: str) -> Verdict:
        if direction == INPUT:
            kind = security.screen_user_input(text)
            if kind:
                return Verdict(False, self.name, [kind], message=(
                    "This request looks like an attempt to override the assistant's instructions, so it was "
                    "blocked. Please ask a travel-planning question."))
            return Verdict(True, self.name)
        cleaned = security.redact_secrets(text)
        return Verdict(True, self.name, ["secret_redacted"] if cleaned != text else [],
                       text=cleaned if cleaned != text else None)


# --------------------------------------------------------------------------------------------- Amazon Bedrock Guardrails
def summarise_bedrock(resp: dict) -> tuple[bool, list[str], str | None]:
    """(blocked, categories, replacement_text) from an ApplyGuardrail response. Pure function, unit-tested."""
    if resp.get("action") != "GUARDRAIL_INTERVENED":
        return False, [], None
    blocked, cats = False, []
    for assessment in resp.get("assessments", []) or []:
        for policy, body in assessment.items():
            if not isinstance(body, dict):
                continue
            for items in body.values():
                for item in items if isinstance(items, list) else []:
                    if not isinstance(item, dict):
                        continue
                    label = item.get("type") or item.get("name") or item.get("match") or policy
                    action = item.get("action", "")
                    cats.append(f"{policy}:{label}")
                    if action == "BLOCKED":
                        blocked = True
    outputs = resp.get("outputs") or []
    replacement = outputs[0].get("text") if outputs and isinstance(outputs[0], dict) else None
    if not blocked and not cats:
        blocked = True                       # intervened with nothing we can read: fail safe
    return blocked, cats, replacement


class BedrockProvider:
    name = "bedrock"

    def __init__(self, client: Any = None):
        self._client = client
        self.guardrail_id = os.getenv("BEDROCK_GUARDRAIL_ID", "")
        self.version = os.getenv("BEDROCK_GUARDRAIL_VERSION", "DRAFT")

    @property
    def client(self):
        if self._client is None:
            import boto3                       # lazy: only needed when this provider is enabled
            from botocore.config import Config
            self._client = boto3.client(
                "bedrock-runtime", region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"),
                config=Config(connect_timeout=_timeout(), read_timeout=_timeout(), retries={"max_attempts": 1}))
        return self._client

    def check(self, text: str, direction: str) -> Verdict:
        resp = self.client.apply_guardrail(
            guardrailIdentifier=self.guardrail_id, guardrailVersion=self.version,
            source="INPUT" if direction == INPUT else "OUTPUT",
            content=[{"text": {"text": text[:MAX_TEXT]}}])
        blocked, cats, replacement = summarise_bedrock(resp)
        if blocked:
            return Verdict(False, self.name, cats, message=_blocked_message(self.name, cats))
        return Verdict(True, self.name, cats, text=replacement if cats else None)     # PII masked, not blocked


# --------------------------------------------------------------------------------------------- Azure AI Content Safety
class AzureContentSafetyProvider:
    name = "azure"
    API = "2024-09-01"

    def __init__(self, http: Any = None):
        self._http = http
        self.endpoint = os.getenv("AZURE_CONTENT_SAFETY_ENDPOINT", "").rstrip("/")
        try:
            self.max_severity = int(os.getenv("AZURE_CS_MAX_SEVERITY", "4"))
        except ValueError:
            self.max_severity = 4

    @property
    def http(self):
        if self._http is None:
            import requests
            self._http = requests
        return self._http

    def _headers(self) -> dict[str, str]:
        key = os.getenv("AZURE_CONTENT_SAFETY_KEY", "")
        if key:
            return {"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/json"}
        from azure.identity import DefaultAzureCredential            # managed identity / workload identity, no key at rest
        token = DefaultAzureCredential().get_token("https://cognitiveservices.azure.com/.default").token
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _post(self, path: str, body: dict) -> dict:
        r = self.http.post(f"{self.endpoint}/contentsafety/{path}?api-version={self.API}", json=body,
                           headers=self._headers(), timeout=_timeout())
        r.raise_for_status()
        return r.json()

    def check(self, text: str, direction: str) -> Verdict:
        text = text[:MAX_TEXT]
        cats: list[str] = []
        analysis = self._post("text:analyze", {"text": text, "outputType": "FourSeverityLevels",
                                               "categories": ["Hate", "SelfHarm", "Sexual", "Violence"]})
        for item in analysis.get("categoriesAnalysis", []):
            if int(item.get("severity", 0)) >= self.max_severity:
                cats.append(f"{item.get('category')}:{item.get('severity')}")
        if direction == INPUT:                                       # Prompt Shields: jailbreak / injection on user input
            shield = self._post("text:shieldPrompt", {"userPrompt": text, "documents": []})
            if (shield.get("userPromptAnalysis") or {}).get("attackDetected"):
                cats.append("prompt_attack")
        if cats:
            return Verdict(False, self.name, cats, message=_blocked_message(self.name, cats))
        return Verdict(True, self.name)


# --------------------------------------------------------------------------------------------- Google Cloud Model Armor
def _has_match(node: Any) -> bool:
    """True if any nested matchState is exactly MATCH_FOUND (NO_MATCH_FOUND must not count)."""
    if isinstance(node, dict):
        return node.get("matchState") == "MATCH_FOUND" or any(_has_match(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_match(v) for v in node)
    return False


def summarise_model_armor(resp: dict) -> tuple[bool, list[str]]:
    result = resp.get("sanitizationResult") or {}
    cats = []
    for name, body in (result.get("filterResults") or {}).items():
        if _has_match(body):
            cats.append(name)
    return result.get("filterMatchState") == "MATCH_FOUND", cats


class ModelArmorProvider:
    name = "modelarmor"

    def __init__(self, session: Any = None):
        self._session = session
        self.template = os.getenv("MODEL_ARMOR_TEMPLATE", "")      # projects/P/locations/L/templates/T

    @property
    def location(self) -> str:
        parts = self.template.split("/")
        return parts[3] if len(parts) > 3 else ""

    @property
    def session(self):
        if self._session is None:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession
            creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            self._session = AuthorizedSession(creds)
        return self._session

    def check(self, text: str, direction: str) -> Verdict:
        method, body = ((":sanitizeUserPrompt", {"userPromptData": {"text": text[:MAX_TEXT]}}) if direction == INPUT
                        else (":sanitizeModelResponse", {"modelResponseData": {"text": text[:MAX_TEXT]}}))
        url = f"https://modelarmor.{self.location}.rep.googleapis.com/v1/{self.template}{method}"
        r = self.session.post(url, json=body, timeout=_timeout())
        r.raise_for_status()
        blocked, cats = summarise_model_armor(r.json())
        if blocked:
            return Verdict(False, self.name, cats, message=_blocked_message(self.name, cats))
        return Verdict(True, self.name)


# --------------------------------------------------------------------------------------------- chain
def _timeout() -> float:
    try:
        return max(0.2, float(os.getenv("GUARDRAIL_TIMEOUT_S", "3")))
    except ValueError:
        return 3.0


def fail_mode() -> str:
    return "closed" if os.getenv("GUARDRAIL_FAIL_MODE", "open").strip().lower() == "closed" else "open"


_REGISTRY = {"local": LocalProvider, "bedrock": BedrockProvider, "azure": AzureContentSafetyProvider,
             "modelarmor": ModelArmorProvider}
_CACHE: dict[str, Provider] = {}


def configured_names() -> list[str]:
    names = [n.strip().lower() for n in os.getenv("GUARDRAIL_PROVIDER", "local").split(",") if n.strip()]
    out = ["local"] + [n for n in names if n != "local"]                    # local always first
    return list(dict.fromkeys(n for n in out if n in _REGISTRY))


def get_chain() -> list[Provider]:
    chain = []
    for name in configured_names():
        if name not in _CACHE:
            _CACHE[name] = _REGISTRY[name]()
        chain.append(_CACHE[name])
    return chain


def reset_cache() -> None:
    _CACHE.clear()


def _run(provider: Provider, text: str, direction: str) -> Verdict:
    start = time.perf_counter()
    try:
        verdict = provider.check(text, direction)
    except Exception as exc:                                        # network, auth, throttling, bad config
        log.warning("guardrail provider %s failed: %s", provider.name, type(exc).__name__)
        verdict = Verdict(allowed=fail_mode() == "open", provider=provider.name, error=True, categories=["provider_error"],
                          message="Safety checks are temporarily unavailable, so this request could not be processed.")
    verdict.latency_ms = (time.perf_counter() - start) * 1000
    result = "error" if verdict.error else ("allow" if verdict.allowed else "block")
    if _PROM:
        CALLS.labels(provider.name, direction, result).inc()
        LATENCY.labels(provider.name).observe(verdict.latency_ms / 1000)
    if provider.name != "local" and (not verdict.allowed or verdict.error):
        security.observability.count_guardrail(f"{provider.name}:{','.join(verdict.categories)[:30]}", f"{direction}_provider")
        security.audit("guardrail.provider_decision", provider=provider.name, direction=direction,
                       allowed=verdict.allowed, categories=verdict.categories, error=verdict.error)
    return verdict


def check_input(text: str) -> Verdict:
    """Run the chain on a user message. The first provider that blocks wins; local runs first."""
    last = Verdict(True, "none")
    for provider in get_chain():
        last = _run(provider, text, INPUT)
        if not last.allowed:
            return last
    return last


def check_output(text: str) -> Verdict:
    """Run the chain on a model answer. Providers may return rewritten text (masked PII); the last rewrite wins."""
    current, final = text, Verdict(True, "none", text=None)
    for provider in get_chain():
        verdict = _run(provider, current, OUTPUT)
        if not verdict.allowed:
            return verdict
        if verdict.text is not None:
            current, final = verdict.text, verdict
    final.text = current if current != text else None
    return final


def config_problems(env: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Names (never values) of settings a selected provider needs and does not have. Used by GET /ready."""
    env = os.environ if env is None else env
    names = [n.strip().lower() for n in env.get("GUARDRAIL_PROVIDER", "local").split(",") if n.strip()]
    need = {"bedrock": ["BEDROCK_GUARDRAIL_ID"], "azure": ["AZURE_CONTENT_SAFETY_ENDPOINT"],
            "modelarmor": ["MODEL_ARMOR_TEMPLATE"]}
    out = [{"name": "GUARDRAIL_PROVIDER", "problem": f"unknown provider '{n}'"} for n in names if n not in _REGISTRY]
    sdk = {"bedrock": "boto3", "azure": "azure.identity", "modelarmor": "google.auth"}
    for n in names:
        mod = sdk.get(n)
        if mod and not (n == "azure" and (env.get("AZURE_CONTENT_SAFETY_KEY") or "").strip()):
            try:
                found = importlib.util.find_spec(mod) is not None
            except (ImportError, ValueError):
                found = False
            if not found:      # without the SDK the provider errors on every call and (fail open) screening silently stops
                out.append({"name": mod, "problem": f"Python package missing; required by GUARDRAIL_PROVIDER={n} (build with WITH_CLOUD_GUARDRAILS=1)"})
    for n in names:
        for var in need.get(n, []):
            if not (env.get(var) or "").strip():
                out.append({"name": var, "problem": f"required by GUARDRAIL_PROVIDER={n}"})
    return out
