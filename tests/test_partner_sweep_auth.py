"""The inplayLABS sweep route's caller check (api/partner.py verify_sweep_caller,
2026-11-30; John: "Move sweep to OIDC first").

Cloud Scheduler used to send a shared secret in a plaintext x-ipl-sweep-token
header, and cloudscheduler.viewer on golf-data-projects shows every job's
headers to every holder (the pipeline auditor's C13 grant would have read it).
It now sends a Google-signed OIDC ID token minted for the dedicated invoker
service account, and the route accepts nothing else.

google-auth's real verification runs here with no network: a local RSA key
stands in for Google, and google.auth.transport.requests.Request is replaced by
a fake that serves its public half as Google's OAuth2 certs (and records the
URL). The claims-level tests stub the verification itself to pin the route's
own iss / aud checks, which repeat google-auth's on purpose.
"""

from __future__ import annotations

import json
import logging
import sys
import time

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth import crypt
from google.auth import jwt as google_jwt

ROUTE = "/partner/inplaylabs/sweep"
AUDIENCE = "https://sportsbookscienceanalytics.com/partner/inplaylabs/sweep"
INVOKER = "ipl-sweep-invoker@golf-data-projects.iam.gserviceaccount.com"
GOOGLE_OAUTH2_CERTS = "https://www.googleapis.com/oauth2/v1/certs"
KID = "test-kid-1"
SWEPT = {"entitlements_pruned": 0, "slugs_pruned": 0, "jti_pruned": 0}


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv, pub


@pytest.fixture(scope="module")
def google_key():
    return _keypair()


@pytest.fixture(scope="module")
def other_key():
    return _keypair()


def make_token(priv, *, kid=KID, **overrides) -> str:
    """The claims Google mints for a Cloud Scheduler OIDC token (a service
    account, an explicit audience), signed RS256 with `kid` like Google's.
    An override of None drops the claim."""
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": AUDIENCE, "azp": "1170000000000000000000",
              "sub": "1170000000000000000000", "email": INVOKER, "email_verified": True,
              "iat": now, "exp": now + 3600}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return google_jwt.encode(crypt.RSASigner.from_string(priv, kid), claims).decode()


@pytest.fixture()
def sweep(monkeypatch, google_key):
    """A TestClient on a freshly imported app with the sweep configured, the
    Firestore sweep replaced by a counter and Google's cert endpoint faked."""
    for name in [m for m in list(sys.modules) if m == "api" or m.startswith("api.")]:
        del sys.modules[name]
    monkeypatch.setenv("IPL_SWEEP_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("IPL_SWEEP_INVOKER", INVOKER)
    monkeypatch.delenv("IPL_SWEEP_TOKEN", raising=False)

    import api.app as app_mod
    import api.partner as partner_mod
    from google.auth.transport import requests as google_requests

    state = {"swept": 0, "cert_urls": [], "certs_status": 200,
             "certs": {KID: google_key[1].decode()}}

    def _sweep(db=None):
        state["swept"] += 1
        return dict(SWEPT)

    monkeypatch.setattr(partner_mod, "sweep", _sweep)

    class _Response:
        def __init__(self, status, data):
            self.status, self.data, self.headers = status, data, {}

    class _FakeGoogleRequest:
        """google.auth.transport.requests.Request's call shape, no network."""

        def __init__(self, *args, **kwargs):
            pass

        def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
            state["cert_urls"].append(url)
            return _Response(state["certs_status"], json.dumps(state["certs"]).encode())

    monkeypatch.setattr(google_requests, "Request", _FakeGoogleRequest)

    from fastapi.testclient import TestClient
    return TestClient(app_mod.app, raise_server_exceptions=False), state


def post(client, token=None, headers=None):
    headers = dict(headers or {})
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(ROUTE, headers=headers)


# ── The scheduler's token sweeps ─────────────────────────────────────────────

@pytest.mark.parametrize("iss", ["https://accounts.google.com", "accounts.google.com"])
def test_the_invokers_google_token_sweeps(sweep, google_key, iss):
    client, state = sweep
    r = post(client, make_token(google_key[0], iss=iss))
    assert r.status_code == 200, r.text
    assert r.json() == SWEPT and state["swept"] == 1
    # verified against Google's OAuth2 certs (verify_oauth2_token), not Firebase's
    assert state["cert_urls"] == [GOOGLE_OAUTH2_CERTS]


# ── Anything else is refused, failing closed ─────────────────────────────────

@pytest.mark.parametrize("overrides, why", [
    ({"aud": "https://sportsbookscienceanalytics.com/"}, "another audience"),
    ({"aud": AUDIENCE + "/"}, "the audience plus a trailing slash"),
    ({"aud": None}, "no audience"),
    ({"iss": "https://evil.example.com"}, "an issuer that is not Google"),
    ({"iss": None}, "no issuer"),
    ({"iat": int(time.time()) - 7200, "exp": int(time.time()) - 3600}, "expired an hour ago"),
    ({"iat": int(time.time()) + 600, "exp": int(time.time()) + 4200}, "issued 10 min in the future"),
])
def test_a_token_that_fails_verification_is_401(sweep, google_key, overrides, why):
    client, state = sweep
    r = post(client, make_token(google_key[0], **overrides))
    assert r.status_code == 401, (why, r.status_code, r.text)
    assert r.headers["www-authenticate"] == "Bearer"
    assert state["swept"] == 0, why


def test_a_token_not_signed_by_google_is_401(sweep, other_key):
    client, state = sweep
    assert post(client, make_token(other_key[0])).status_code == 401                    # Google's kid, wrong key
    assert post(client, make_token(other_key[0], kid="unknown-kid")).status_code == 401  # a kid Google lacks
    now = int(time.time())
    hs256 = pyjwt.encode({"iss": "https://accounts.google.com", "aud": AUDIENCE, "email": INVOKER,
                          "email_verified": True, "iat": now, "exp": now + 3600},
                         "a-shared-secret-of-thirty-two-bytes!", algorithm="HS256", headers={"kid": KID})
    assert post(client, hs256).status_code == 401                                       # algorithm confusion
    assert state["swept"] == 0


@pytest.mark.parametrize("overrides, why", [
    ({"email": "golf-data-service-account@golf-data-projects.iam.gserviceaccount.com"}, "another account"),
    ({"email": "414719400214-compute@developer.gserviceaccount.com"}, "the service's own runtime account"),
    ({"email": None}, "no email claim"),
    ({"email_verified": False}, "email_verified false"),
    ({"email_verified": None}, "no email_verified claim"),
    ({"email_verified": "true"}, "a truthy string, not the boolean"),
])
def test_a_valid_google_token_for_anyone_but_the_invoker_is_403(sweep, google_key, overrides, why):
    client, state = sweep
    r = post(client, make_token(google_key[0], **overrides))
    assert r.status_code == 403, (why, r.status_code, r.text)
    assert state["swept"] == 0, why


@pytest.mark.parametrize("headers, why", [
    ({}, "no Authorization header"),
    ({"Authorization": "Bearer"}, "Bearer with no token"),
    ({"Authorization": "Bearer    "}, "Bearer with blanks"),
    ({"Authorization": "Basic aXBsOnN3ZWVw"}, "another scheme"),
    ({"Authorization": "Bearer not-a-jwt"}, "a token that is not a JWT"),
])
def test_no_usable_bearer_token_is_401(sweep, headers, why):
    client, state = sweep
    r = post(client, headers=headers)
    assert r.status_code == 401, (why, r.status_code)
    assert state["swept"] == 0


def test_a_valid_token_under_another_scheme_is_401(sweep, google_key):
    client, state = sweep
    r = post(client, headers={"Authorization": f"Basic {make_token(google_key[0])}"})
    assert r.status_code == 401 and state["swept"] == 0 and state["cert_urls"] == []


def test_the_retired_shared_secret_header_sweeps_nothing(sweep, monkeypatch):
    """The x-ipl-sweep-token path is gone: the old secret, even matching the
    old env var, is no credential."""
    client, state = sweep
    monkeypatch.setenv("IPL_SWEEP_TOKEN", "sweep-secret")
    r = post(client, headers={"x-ipl-sweep-token": "sweep-secret"})
    assert r.status_code == 401 and state["swept"] == 0


def test_unreachable_google_certs_refuse_the_sweep(sweep, google_key):
    client, state = sweep
    state["certs_status"] = 503
    r = post(client, make_token(google_key[0]))
    assert r.status_code == 401 and state["swept"] == 0
    assert state["cert_urls"] == [GOOGLE_OAUTH2_CERTS]


@pytest.mark.parametrize("unset", ["IPL_SWEEP_AUDIENCE", "IPL_SWEEP_INVOKER"])
def test_the_route_is_dormant_until_both_are_configured(sweep, google_key, monkeypatch, unset):
    client, state = sweep
    monkeypatch.delenv(unset)
    assert post(client, make_token(google_key[0])).status_code == 404
    monkeypatch.setenv("IPL_SWEEP_TOKEN", "sweep-secret")       # the retired secret configures nothing
    assert post(client, headers={"x-ipl-sweep-token": "sweep-secret"}).status_code == 404
    assert state["swept"] == 0 and state["cert_urls"] == []     # nothing verified, nothing fetched


def test_a_refusal_logs_the_reason_and_never_the_token(sweep, google_key, caplog):
    client, _ = sweep
    caplog.set_level(logging.WARNING)
    malformed = "not-a-jwt-but-a-string-to-spot"   # google-auth quotes a malformed token whole
    assert post(client, malformed).status_code == 401
    assert "ipl sweep refused (401): ID token rejected: MalformedError" in caplog.text
    assert malformed not in caplog.text
    wrong = make_token(google_key[0], email="someone@example.com")
    assert post(client, wrong).status_code == 403
    assert "ipl sweep refused (403): token for 'someone@example.com'" in caplog.text
    assert wrong not in caplog.text


# ── The route's own claim checks (verification stubbed) ─────────────────────

@pytest.mark.parametrize("claims, status", [
    ({"iss": "https://accounts.google.com", "aud": AUDIENCE, "email": INVOKER, "email_verified": True}, 200),
    ({"iss": "https://evil.example.com", "aud": AUDIENCE, "email": INVOKER, "email_verified": True}, 401),
    ({"aud": AUDIENCE, "email": INVOKER, "email_verified": True}, 401),
    ({"iss": "accounts.google.com", "aud": "https://other.example/", "email": INVOKER, "email_verified": True}, 401),
    ({"iss": "accounts.google.com", "aud": [AUDIENCE], "email": INVOKER, "email_verified": True}, 401),
])
def test_the_route_repeats_the_issuer_and_audience_checks(sweep, monkeypatch, claims, status):
    """google-auth checks both already (the tests above); the route checks them
    again so the rule does not rest on one library call's arguments."""
    client, state = sweep
    import api.partner as partner_mod
    seen = []
    monkeypatch.setattr(partner_mod, "_verify_google_id_token",
                        lambda token, audience: seen.append(audience) or dict(claims))
    r = post(client, "header.payload.signature")
    assert r.status_code == status, (claims, r.status_code)
    assert seen == [AUDIENCE]                       # the configured audience is what gets verified
    assert state["swept"] == (1 if status == 200 else 0)
