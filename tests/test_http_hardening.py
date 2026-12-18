"""HTTP-level tests: auth + roles, rate limiting, load shedding, readiness, headers, request ids, body cap, redaction."""
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["EVAL_DB"] = str(Path(tempfile.mkdtemp()) / "traces.db")

import pytest                                                    # noqa: E402
from fastapi.testclient import TestClient                        # noqa: E402

import auth                                                      # noqa: E402
import security                                                  # noqa: E402

KEY = "unit-test-api-key-value"


@pytest.fixture(scope="module")
def app_module():
    from evals.offline import load_backend
    load_backend("mock")
    import app as app_module
    return app_module


@pytest.fixture()
def client(app_module, monkeypatch):
    """HTTP-layer tests use a stub agent so they never add plans to the shared eval store (tests/test_online.py counts them)."""
    app_module.RATE = security.RateLimiter(1000)                  # generous unless a test replaces it
    monkeypatch.setattr(app_module, "run_travel_agent", lambda **kw: {"status": "ok"})
    return TestClient(app_module.app)


def _ask(client, **kw):
    return client.post("/api/travel", json={"message": "Plan a 3 day Paris trip under 2000"}, **kw)


# ------------------------------------------------------------------------------------------ headers etc.
def test_security_headers_and_request_id(client):
    r = client.get("/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "Strict-Transport-Security" not in r.headers                           # plain http
    assert len(r.headers["X-Request-ID"]) >= 8
    r2 = client.get("/health", headers={"X-Forwarded-Proto": "https"})
    assert "Strict-Transport-Security" in r2.headers


def test_request_id_is_echoed_only_if_well_formed(client):
    assert client.get("/health", headers={"X-Request-ID": "abc-12345678"}).headers["X-Request-ID"] == "abc-12345678"
    evil = client.get("/health", headers={"X-Request-ID": "x\r\ninjected: 1"}).headers["X-Request-ID"]
    assert "injected" not in evil


def test_oversized_body_is_rejected(client):
    r = client.post("/api/travel", content=b"x" * (70 * 1024), headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_api_responses_are_not_cached(client):
    assert _ask(client).headers["Cache-Control"] == "no-store"


# -------------------------------------------------------------------------------------------------- auth
def test_open_by_default(client, monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    assert _ask(client).status_code == 200


def test_apikey_mode_requires_a_valid_key_and_role(client, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "apikey")
    monkeypatch.setenv("API_KEYS", f"alice:planner:{auth.hash_key(KEY)},view:viewer:{auth.hash_key('viewer-key-value-xx')}")
    assert _ask(client).status_code == 401
    assert _ask(client, headers={"X-API-Key": "wrong"}).status_code == 401
    assert _ask(client, headers={"X-API-Key": KEY}).status_code == 200
    assert _ask(client, headers={"Authorization": f"Bearer {KEY}"}).status_code == 200
    assert _ask(client, headers={"X-API-Key": "viewer-key-value-xx"}).status_code == 403    # viewer cannot plan trips
    assert _ask(client).headers.get("WWW-Authenticate") == "Bearer"


def test_apikey_mode_with_no_keys_locks_everyone_out_and_is_not_ready(client, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "apikey")
    monkeypatch.setenv("API_KEYS", "")
    assert _ask(client, headers={"X-API-Key": KEY}).status_code == 401
    assert any(p["name"] == "API_KEYS" for p in auth.config_problems())


def test_health_and_metrics_do_not_need_a_user_key(client, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "apikey")
    monkeypatch.setenv("API_KEYS", f"alice:planner:{auth.hash_key(KEY)}")
    assert client.get("/health").status_code == 200                               # liveness probes carry no credentials


def test_auth_failure_is_audited_without_the_key(client, monkeypatch, caplog):
    caplog.set_level("INFO", logger="travel_planner.audit")
    monkeypatch.setenv("AUTH_MODE", "apikey")
    monkeypatch.setenv("API_KEYS", f"alice:planner:{auth.hash_key(KEY)}")
    _ask(client, headers={"X-API-Key": "sekret-attempt-123456"})
    assert "auth.denied" in caplog.text and "sekret-attempt" not in caplog.text


# --------------------------------------------------------------------------------------------- rate limit
def test_rate_limit_returns_429_with_retry_after(client, app_module, monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    app_module.RATE = security.RateLimiter(2)
    assert _ask(client).status_code == 200 and _ask(client).status_code == 200
    r = _ask(client)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert client.get("/health").status_code == 200                               # only API writes are limited


# ------------------------------------------------------------------------------------------- load shedding
def test_load_shedding_returns_503_when_all_slots_busy(client, app_module, monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    monkeypatch.setattr(app_module, "RUN_SLOTS", threading.BoundedSemaphore(1))
    app_module.RUN_SLOTS.acquire()                                                # simulate one run in progress
    r = _ask(client)
    assert r.status_code == 503 and r.headers["Retry-After"] == "5"
    app_module.RUN_SLOTS.release()
    assert _ask(client).status_code == 200                                        # slot freed: served again


def test_slot_is_released_when_the_run_raises(client, app_module, monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(app_module, "RUN_SLOTS", sem)

    def boom(**kw):
        raise RuntimeError("provider down")
    monkeypatch.setattr(app_module, "run_travel_agent", boom)
    assert _ask(client).status_code == 500
    assert sem.acquire(blocking=False)                                            # not leaked


# -------------------------------------------------------------------------------------------- readiness
def test_ready_reports_names_only(client, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    r = client.get("/ready")
    assert r.status_code == 503
    body = r.json()
    assert {"name": "GROQ_API_KEY", "problem": "looks like a placeholder"} in body["problems"]
    assert "placeholder" not in str([p["name"] for p in body["problems"]])


def test_ready_ok_with_real_looking_secrets(client, monkeypatch):
    for n in security.REQUIRED_SECRETS_DEFAULT:
        monkeypatch.setenv(n, "k" * 40)
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    monkeypatch.delenv("AUTH_MODE", raising=False)
    r = client.get("/ready")
    assert r.status_code == 200 and r.json() == {"status": "ready"}


# --------------------------------------------------------------------------------------------- redaction
def test_secret_in_agent_result_is_redacted_in_the_response(client, app_module, monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    monkeypatch.setattr(app_module, "run_travel_agent",
                        lambda **kw: {"status": "ok", "message": "key is gsk_" + "z" * 32})
    r = _ask(client)
    assert r.status_code == 200 and "gsk_" not in r.text and "[REDACTED]" in r.text


# --------------------------------------------------------------------------------------------- OIDC
def test_oidc_validates_signature_audience_issuer_and_role(client, monkeypatch):
    jwt = pytest.importorskip("jwt")
    from cryptography.hazmat.primitives.asymmetric import rsa
    import time
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class FakeClient:
        def get_signing_key_from_jwt(self, token):
            return type("K", (), {"key": priv.public_key()})()

    monkeypatch.setattr(auth, "_jwks_client_factory", lambda url: FakeClient())
    auth._jwks_clients.clear()
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.setenv("OIDC_ISSUER", "https://idp.example")
    monkeypatch.setenv("OIDC_AUDIENCE", "travel-planner")
    monkeypatch.setenv("OIDC_JWKS_URL", "https://idp.example/jwks")

    def tok(**over):
        claims = {"iss": "https://idp.example", "aud": "travel-planner", "sub": "u-1", "roles": ["planner"],
                  "exp": int(time.time()) + 300, **over}
        return jwt.encode(claims, priv, algorithm="RS256")

    ok = lambda t: _ask(client, headers={"Authorization": f"Bearer {t}"}).status_code     # noqa: E731
    assert ok(tok()) == 200
    assert ok(tok(aud="someone-else")) == 401
    assert ok(tok(iss="https://evil.example")) == 401
    assert ok(tok(exp=int(time.time()) - 600)) == 401
    assert ok(tok(roles=["guest"])) == 403                                       # authenticated but no role
    assert ok(tok(roles=["viewer"])) == 403                                      # role too low
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode({"iss": "https://idp.example", "aud": "travel-planner", "sub": "x", "roles": ["admin"],
                         "exp": int(time.time()) + 300}, other, algorithm="RS256")
    assert ok(forged) == 401                                                     # wrong signing key
    assert _ask(client).status_code == 401                                       # no token
