"""Access control for the Travel Planner API: who is calling, and what role do they have.

AUTH_MODE (env)
  off     (default) no authentication: the public demo. Put the app behind an SSO proxy if it is not a demo.
  apikey  `X-API-Key: <key>` or `Authorization: Bearer <key>`. Keys are configured as SHA-256 hashes, never in clear:
            API_KEYS="alice:planner:<sha256hex>,ops:admin:<sha256hex>"
          Generate a key and its hash with:  python -m auth new-key
  oidc    `Authorization: Bearer <JWT>` issued by your identity provider (Okta, Entra ID, Auth0, Cognito, Google).
          Needs `pip install "PyJWT[crypto]"` (requirements-oidc.txt). Settings:
            OIDC_ISSUER, OIDC_AUDIENCE, OIDC_JWKS_URL (optional: discovered from the issuer),
            OIDC_ROLE_CLAIM (default "roles"; a list or a string), OIDC_ALGORITHMS (default RS256,ES256).

Roles are ordered viewer < planner < admin. /api/travel* needs `planner`. A token with no recognised role is
refused (403): least privilege means no role, no access. SSO for human users is best done at the edge (ALB OIDC
action, Cloud IAP, Container Apps/App Service authentication, oauth2-proxy); the app then validates the JWT again.

Nothing here stores or logs a key or a token; the audit log records the principal's NAME only.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sys
from dataclasses import dataclass
from typing import Any

ROLES = {"viewer": 1, "planner": 2, "admin": 3}


class AuthError(Exception):
    """Raised with an HTTP status and a safe message."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    method: str            # "off" | "apikey" | "oidc"

    def allows(self, needed: str) -> bool:
        return ROLES.get(self.role, 0) >= ROLES[needed]


ANONYMOUS = Principal("anonymous", "admin", "off")      # AUTH_MODE=off: everything is open, by explicit configuration


def mode() -> str:
    m = os.getenv("AUTH_MODE", "off").strip().lower()
    return m if m in {"off", "apikey", "oidc"} else "off"


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def parse_api_keys(spec: str) -> list[tuple[str, str, str]]:
    """'name:role:sha256hex,...' -> [(name, role, hash)]. Bad entries are ignored (and reported by config_problems)."""
    out = []
    for item in (spec or "").split(","):
        parts = [p.strip() for p in item.strip().split(":")]
        if len(parts) == 3 and parts[1] in ROLES and len(parts[2]) == 64:
            out.append((parts[0], parts[1], parts[2].lower()))
    return out


def _bearer_or_key(headers: Any) -> str:
    key = (headers.get("x-api-key") or "").strip()
    if key:
        return key
    auth = headers.get("authorization") or ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else ""


def _authenticate_apikey(headers: Any) -> Principal:
    supplied = _bearer_or_key(headers)
    if not supplied:
        raise AuthError(401, "Authentication required: send X-API-Key or Authorization: Bearer.")
    digest = hash_key(supplied)
    found: Principal | None = None
    for name, role, h in parse_api_keys(os.getenv("API_KEYS", "")):      # compare every entry: no early exit
        if hmac.compare_digest(digest, h) and found is None:
            found = Principal(name, role, "apikey")
    if found is None:
        raise AuthError(401, "Invalid API key.")
    return found


# ------------------------------------------------------------------------------------------------- OIDC
def _jwks_client_factory(jwks_url: str):                                  # replaced in tests
    import jwt
    return jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=3600)


_jwks_clients: dict[str, Any] = {}


def _jwks_url() -> str:
    explicit = os.getenv("OIDC_JWKS_URL", "").strip()
    if explicit:
        return explicit
    issuer = os.getenv("OIDC_ISSUER", "").strip().rstrip("/")
    if not issuer:
        raise AuthError(500, "OIDC is enabled but OIDC_ISSUER / OIDC_JWKS_URL is not configured.")
    import requests
    cfg = requests.get(f"{issuer}/.well-known/openid-configuration", timeout=5).json()
    return cfg["jwks_uri"]


def _role_from_claims(claims: dict[str, Any]) -> str | None:
    claim = claims.get(os.getenv("OIDC_ROLE_CLAIM", "roles"))
    values = claim if isinstance(claim, (list, tuple)) else [claim] if isinstance(claim, str) else []
    ranked = [v for v in values if v in ROLES]
    return max(ranked, key=ROLES.get) if ranked else None


def _authenticate_oidc(headers: Any) -> Principal:
    auth = headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        raise AuthError(401, "Authentication required: send Authorization: Bearer <JWT>.")
    token = auth[7:].strip()
    try:
        import jwt
    except ImportError:
        raise AuthError(500, "AUTH_MODE=oidc needs PyJWT: pip install -r requirements-oidc.txt") from None
    issuer, audience = os.getenv("OIDC_ISSUER", "").strip(), os.getenv("OIDC_AUDIENCE", "").strip()
    if not issuer or not audience:
        raise AuthError(500, "OIDC_ISSUER and OIDC_AUDIENCE must both be set.")
    try:
        url = _jwks_url()
        client = _jwks_clients.get(url) or _jwks_clients.setdefault(url, _jwks_client_factory(url))
        key = client.get_signing_key_from_jwt(token).key
        algs = [a.strip() for a in os.getenv("OIDC_ALGORITHMS", "RS256,ES256").split(",") if a.strip()]
        claims = jwt.decode(token, key, algorithms=algs, audience=audience, issuer=issuer,
                            options={"require": ["exp", "iss", "aud", "sub"]}, leeway=30)
    except AuthError:
        raise
    except Exception:                                  # expired, bad signature, wrong issuer/audience, JWKS unreachable
        raise AuthError(401, "Invalid or expired token.") from None
    role = _role_from_claims(claims)
    if role is None:
        raise AuthError(403, "Your account has no role for this application.")
    return Principal(str(claims["sub"])[:64], role, "oidc")


# ---------------------------------------------------------------------------------------------- public API
def authenticate(headers: Any) -> Principal:
    """Return the caller's Principal, or raise AuthError (401 not authenticated, 403 no role, 500 misconfigured)."""
    m = mode()
    if m == "off":
        return ANONYMOUS
    if m == "apikey":
        return _authenticate_apikey(headers)
    return _authenticate_oidc(headers)


def require(headers: Any, role: str) -> Principal:
    principal = authenticate(headers)
    if not principal.allows(role):
        raise AuthError(403, f"Role '{principal.role}' is not allowed to do this (needs '{role}').")
    return principal


def config_problems() -> list[dict[str, str]]:
    """Auth misconfiguration that would silently lock everyone out or leave the API open (names only, no values)."""
    m, problems = mode(), []
    raw = os.getenv("AUTH_MODE", "off").strip().lower()
    if raw not in {"off", "apikey", "oidc"}:
        problems.append({"name": "AUTH_MODE", "problem": f"unknown value '{raw}' (falls back to off)"})
    if m == "apikey" and not parse_api_keys(os.getenv("API_KEYS", "")):
        problems.append({"name": "API_KEYS", "problem": "AUTH_MODE=apikey but no valid name:role:sha256 entries"})
    if m == "oidc":
        for name in ("OIDC_ISSUER", "OIDC_AUDIENCE"):
            if not os.getenv(name):
                problems.append({"name": name, "problem": "AUTH_MODE=oidc but not set"})
    return problems


def _new_key() -> None:                                                # python -m auth new-key
    key = secrets.token_urlsafe(32)
    print("API key (give to the caller; it is shown once and not stored):", key)
    print("Hash for API_KEYS (store this):", hash_key(key))


if __name__ == "__main__":
    if sys.argv[1:] == ["new-key"]:
        _new_key()
    else:
        print("usage: python -m auth new-key")
