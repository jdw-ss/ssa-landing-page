"""inplayLABS partner-launch bridge (ADR-0002).

inplayLABS members buy an SSA tool inside the inplayLABS platform; clicking
Launch there POSTs a short-lived signed assertion (JWT) to
POST /partner/inplaylabs/launch on this hub. We verify it, burn its jti,
grant a time-boxed entitlement, mint the standard parent-domain __session
cookie for a SYNTHETIC Firebase uid, and redirect to the league site. From
that point every existing SSA mechanism — cookie SSO, require_entitlement,
the public paywall — works unchanged.

Load-bearing design facts (full rationale in docs/adr/0002):

- UID NAMESPACE ISOLATION. Partner uids are ``ipl_<sha256(sub)[:24]>``
  (test lane: ``ipltest_``); the prefixes and the one predicate
  (``is_partner_uid``) live in api/partner_uid.py. The standing "only the
  Stripe webhook writes entitlements/{uid}" ruling survives with one
  carve-out: this module is the ONLY other writer, and ONLY for partner
  uids. The guard in :func:`grant` enforces that at runtime. The other
  direction is enforced too, since 2026-09-29 (John: block partner members
  from Stripe): every billing path that could create or change Stripe
  objects 403s a partner uid (api/billing.py ``_refuse_partner``), so once
  that is deployed no new partner purchase should reach the webhook's
  full-overwrite ``_recompute``. A partner member who buys would have
  ``grants``/``source``/``expires_at`` dropped by ``_recompute`` and the
  Stripe slugs dropped by the next launch's :func:`grant` ``set()``. The
  webhook still writes a partner uid's doc if a Stripe event names one (a
  purchase, or a Checkout session opened, before the deploy that carries
  the guard, or a bypass), and logs a WARNING when it does.

- OPAQUE-ONLY. We request no email from the partner (John, 2026-08-25).
  The signed ``sub`` is the stable account key. The shared account widget
  keys on email, so it would render "Sign in" for a partner member. Since
  2026-08-26 static/js/account.js detects an email-less ``ipl_``/
  ``ipltest_`` uid and renders an inert "inplayLABS Member" chip instead
  (renderPartnerMember). That chip matters for more than looks: the "Sign
  in" link would Google-auth the member into a fresh, entitlement-less
  account that replaces their partner session. Paid tabs unlock either way,
  because data gating is pure server-side cookie.

- 7-DAY WINDOW (John, 2026-08-25). Session cookie AND entitlement expire
  ``WINDOW_DAYS`` after the most recent launch; every launch from the
  partner portal refreshes both. A cancelled subscriber is denied at next
  launch by the PARTNER (they check entitlement before signing) and coasts
  here at most the window. The sweep endpoint prunes lapsed docs so access
  dies server-side even without a next launch.

- REPLAY. ``jti`` is consumed with a Firestore transactional create in
  ``partner_jti``; a second launch with the same assertion loses the
  transaction and is rejected. Docs carry ``expire_at`` and are pruned by
  the sweep.

- RESUME HOP (2026-12-03, John). The launch no longer sets ``__session``
  itself: it issues a single-use ticket (:func:`issue_resume_ticket`, a
  2-minute ``partner_resume`` doc keyed by the ticket's hash) and 303s to
  ``GET /partner/inplaylabs/resume``, which redeems it
  (:func:`redeem_resume_ticket`). The launch POST is cross-site, and a
  SameSite=Lax cookie never rides a cross-site POST, so only that same-site
  GET can see a member's own SSA session. api/app.py keeps that session when
  it already covers the launched sport, and sets the partner session
  otherwise. Until then every launch replaced whatever session the browser
  held, a paying member's own included.

Configuration (env; ``./deploy.sh`` sets the two sweep keys itself, the
others are set by hand, see ``./deploy.sh bootstrap``):

- ``IPL_JWKS_URL`` / ``IPL_ISSUER``     — partner's JWKS + exact issuer.
- ``IPL_TOOL_MAP``  — JSON: tool_id -> {"slug": ..., "dest": ...}, e.g.
  {"ssa-nfl-model": {"slug": "nfl", "dest": "https://sportsbookscienceanalytics.com/nfl/elomodel/"}}
  Destinations are OUR config — a launch destination is never taken from
  the request (their contract, and ours: no open redirect).
- ``IPL_TEST_JWKS_URL`` / ``IPL_TEST_ISSUER`` — optional test lane; absent
  means the test endpoint 404s.
- ``IPL_SWEEP_AUDIENCE`` / ``IPL_SWEEP_INVOKER`` — the audience and the
  service-account email of the Google-signed OIDC ID token the Cloud
  Scheduler sweep presents (:func:`verify_sweep_caller`). Either unset means
  the sweep route 404s. Until 2026-11-30 the sweep presented a shared secret
  (``IPL_SWEEP_TOKEN`` in an ``x-ipl-sweep-token`` header); that path is gone.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import secrets
from dataclasses import dataclass
from typing import Optional

import jwt as pyjwt
import requests as _requests
from google.cloud import firestore

from api import entitlements as ent
from api import partner_uid

logger = logging.getLogger(__name__)

WINDOW_DAYS = int(os.environ.get("IPL_WINDOW_DAYS", "7"))
TEST_WINDOW_DAYS = 1
# Re-exported from the one predicate module so _lane() and uid_for_sub()
# mint exactly the namespace is_partner_uid() recognises.
UID_PREFIX = partner_uid.UID_PREFIX
TEST_UID_PREFIX = partner_uid.TEST_UID_PREFIX
# Asymmetric only. "none" and HMAC are rejected by omission — an HS256
# assertion "signed" with the public JWKS bytes must not verify.
ALLOWED_ALGS = ["RS256", "RS384", "RS512", "ES256", "ES384"]
CLOCK_SKEW_SECONDS = 30
# Their contract promises 60-120s assertions; anything longer is
# misconfiguration on the issuing side and gets rejected rather than trusted.
MAX_ASSERTION_LIFETIME_SECONDS = 300

_JTI_COLLECTION = "partner_jti"
_SOURCE = "inplaylabs"


class LaunchError(Exception):
    """Raise with a log-side reason; the browser only ever sees a generic
    message (their contract: detailed diagnostics to secure logs only)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class LaneConfig:
    jwks_url: str
    issuer: str
    uid_prefix: str
    window_days: int


def _lane(test: bool) -> Optional[LaneConfig]:
    if test:
        url = os.environ.get("IPL_TEST_JWKS_URL", "").strip()
        iss = os.environ.get("IPL_TEST_ISSUER", "").strip()
        if not url or not iss:
            return None
        return LaneConfig(url, iss, TEST_UID_PREFIX, TEST_WINDOW_DAYS)
    url = os.environ.get("IPL_JWKS_URL", "").strip()
    iss = os.environ.get("IPL_ISSUER", "").strip()
    if not url or not iss:
        return None
    return LaneConfig(url, iss, UID_PREFIX, WINDOW_DAYS)


def tool_map() -> dict:
    """tool_id -> {"slug": ..., "dest": ...}. Malformed config is a hard
    error at call time — better a 500 in logs than a silent empty map that
    403s every member."""
    raw = os.environ.get("IPL_TOOL_MAP", "").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    for tool_id, spec in parsed.items():
        if not isinstance(spec, dict) or "slug" not in spec or "dest" not in spec:
            raise ValueError(f"IPL_TOOL_MAP entry {tool_id!r} needs slug+dest")
    return parsed


# ── JWKS (cached per URL; PyJWKClient handles kid selection + rotation) ──────

_jwks_clients: dict[str, pyjwt.PyJWKClient] = {}


def _jwks_client(url: str) -> pyjwt.PyJWKClient:
    client = _jwks_clients.get(url)
    if client is None:
        client = pyjwt.PyJWKClient(url, cache_keys=True, lifespan=300)
        _jwks_clients[url] = client
    return client


# ── Verification ─────────────────────────────────────────────────────────────

def verify_assertion(token: str, *, test: bool = False) -> dict:
    """Validate the partner assertion and return its claims.

    Enforces: known lane, allowlisted asymmetric alg, signature via the
    lane's JWKS, exact issuer, audience = a configured tool_id, exp/iat
    with bounded skew, bounded total lifetime, and presence of sub/jti/
    tool_id with tool_id == aud and entitlement == data_tool:<tool_id>.
    Raises LaunchError with a log-only reason.
    """
    lane = _lane(test)
    if lane is None:
        raise LaunchError("lane not configured")
    tools = tool_map()
    if not tools:
        raise LaunchError("IPL_TOOL_MAP empty")

    try:
        signing_key = _jwks_client(lane.jwks_url).get_signing_key_from_jwt(token)
    except Exception as exc:  # noqa: BLE001 — reason goes to logs only
        raise LaunchError(f"JWKS/kid resolution failed: {exc}") from exc

    try:
        claims = pyjwt.decode(
            token,
            signing_key.key,
            algorithms=ALLOWED_ALGS,
            issuer=lane.issuer,
            audience=list(tools.keys()),
            leeway=CLOCK_SKEW_SECONDS,
            options={
                "require": ["exp", "iat", "aud", "iss", "sub", "jti"],
            },
        )
    except pyjwt.PyJWTError as exc:
        # Name the offending claim in the log. A bare "Invalid issuer" costs a
        # partner round-trip to diagnose (it did on IPL's first live launch,
        # 2026-08-26): the signature had ALREADY verified, so the only fault
        # was one string, and neither side could see which. Re-read the claims
        # WITHOUT verification purely to describe the rejection — the token is
        # already refused, nothing here is trusted, and iss/aud/tool_id/kid are
        # public routing identifiers, never secrets. `sub` is deliberately
        # excluded (it is the partner's member key).
        detail = ""
        try:
            unverified = pyjwt.decode(token, options={"verify_signature": False})
            head = pyjwt.get_unverified_header(token)
            detail = (f" [received iss={unverified.get('iss')!r}"
                      f" aud={unverified.get('aud')!r}"
                      f" tool_id={unverified.get('tool_id')!r}"
                      f" kid={head.get('kid')!r}; expected iss={lane.issuer!r}"
                      f" aud one of {sorted(tools)}]")
        except Exception:  # noqa: BLE001 — diagnostics must never mask the reject
            pass
        raise LaunchError(
            f"JWT rejected: {type(exc).__name__}: {exc}{detail}") from exc

    lifetime = int(claims["exp"]) - int(claims["iat"])
    if lifetime <= 0 or lifetime > MAX_ASSERTION_LIFETIME_SECONDS:
        raise LaunchError(f"assertion lifetime {lifetime}s outside policy")

    tool_id = claims.get("tool_id")
    aud = claims["aud"]
    aud_value = aud if isinstance(aud, str) else (aud[0] if len(aud) == 1 else None)
    if tool_id is None or aud_value is None or tool_id != aud_value:
        raise LaunchError(f"tool_id/audience mismatch: {tool_id!r} vs {aud!r}")
    if tool_id not in tools:
        raise LaunchError(f"unknown tool_id {tool_id!r}")

    expected_ent = f"data_tool:{tool_id}"
    if claims.get("entitlement") != expected_ent:
        raise LaunchError(
            f"entitlement claim {claims.get('entitlement')!r} != {expected_ent!r}")

    sub = str(claims["sub"]).strip()
    if not sub:
        raise LaunchError("empty sub")
    if not str(claims["jti"]).strip():
        raise LaunchError("empty jti")

    return claims


# ── jti replay store ─────────────────────────────────────────────────────────

def consume_jti(jti: str, exp_epoch: int, db=None) -> None:
    """Burn the assertion id. First caller wins; everyone else is a replay.

    The doc id is a hash so an attacker-chosen jti can't be a path-hostile
    string; expire_at (exp + skew) lets the sweep prune the collection.
    """
    db = db or ent._firestore()
    doc_id = hashlib.sha256(jti.encode()).hexdigest()
    ref = db.collection(_JTI_COLLECTION).document(doc_id)
    expire_at = dt.datetime.fromtimestamp(
        exp_epoch + CLOCK_SKEW_SECONDS, tz=dt.timezone.utc)

    @firestore.transactional
    def _burn(txn):
        snap = ref.get(transaction=txn)
        if snap.exists:
            raise LaunchError(f"jti replayed: {doc_id[:16]}")
        txn.create(ref, {"expire_at": expire_at,
                         "consumed_at": dt.datetime.now(dt.timezone.utc)})

    _burn(db.transaction())


# ── Resume ticket (2026-12-03): the launch's same-site hop ──────────────────
#
# The browser carries the ticket in a host-only __Host- cookie set on the
# launch's 303, never in a URL (request logs keep URLs). The ticket names
# the pending partner session; nothing is minted until the resume GET has
# decided, so when the member's own session wins no partner credential
# exists at all. Single use: the redeeming transaction deletes the doc, and
# a doc that outlives its 2 minutes is refused and pruned by the sweep.

RESUME_COOKIE_NAME = "__Host-inplaylabs-resume"
RESUME_TICKET_SECONDS = 120
_RESUME_COLLECTION = "partner_resume"
# token_urlsafe(32) is 43 characters; anything far longer is not ours.
_MAX_TICKET_LENGTH = 128


def _ticket_doc_id(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


def issue_resume_ticket(uid: str, *, tool_id: str, slug: str, dest: str,
                        window_days: int, jti: str, db=None) -> str:
    """Record a verified launch's pending partner session and return a fresh
    single-use ticket for the browser's resume cookie. Firestore keeps only
    sha256(ticket), so the collection alone redeems nothing. `dest` comes
    from IPL_TOOL_MAP (our config), never from the request.

    Partner uids only: a ticket mints a session for its uid, and this path
    must never mint one for a customer. A non-partner uid here is our
    defect, not a refused assertion, so it raises ValueError (the launch's
    500), not LaunchError (its 403)."""
    if not partner_uid.is_partner_uid(uid):
        raise ValueError(f"resume ticket refused for non-partner uid {uid!r}")
    db = db or ent._firestore()
    ticket = secrets.token_urlsafe(32)
    now = dt.datetime.now(dt.timezone.utc)
    db.collection(_RESUME_COLLECTION).document(_ticket_doc_id(ticket)).create({
        "uid": uid,
        "tool_id": tool_id,
        "slug": slug,
        "dest": dest,
        "window_days": window_days,
        "jti_hash": hashlib.sha256(jti.encode()).hexdigest()[:16],
        "created_at": now,
        "expire_at": now + dt.timedelta(seconds=RESUME_TICKET_SECONDS),
    })
    return ticket


def redeem_resume_ticket(ticket: Optional[str], db=None) -> dict:
    """Consume a resume ticket and return its pending launch (uid, tool_id,
    slug, dest, window_days, jti_hash). The first redemption wins: the same
    transaction that reads the doc deletes it.

    Raises LaunchError, with a log-only reason, for no ticket, a malformed or
    unknown one, one already used, and one past its expire_at (consumed
    anyway). A doc naming a non-partner uid raises ValueError: only
    issue_resume_ticket writes these docs and it refuses such a uid, so that
    is corruption or a defect, never something to mint a session for."""
    if not ticket:
        raise LaunchError("no resume ticket cookie")
    if len(ticket) > _MAX_TICKET_LENGTH:
        raise LaunchError("resume ticket malformed")
    db = db or ent._firestore()
    doc_id = _ticket_doc_id(ticket)
    ref = db.collection(_RESUME_COLLECTION).document(doc_id)

    @firestore.transactional
    def _take(txn):
        snap = ref.get(transaction=txn)
        if not snap.exists:
            raise LaunchError(f"resume ticket unknown or already used: {doc_id[:16]}")
        txn.delete(ref)
        return snap.to_dict() or {}

    data = _take(db.transaction())
    expire_at = data.get("expire_at")
    if expire_at is None or expire_at <= dt.datetime.now(dt.timezone.utc):
        raise LaunchError(f"resume ticket expired: {doc_id[:16]}")
    if not partner_uid.is_partner_uid(data.get("uid")):
        raise ValueError(f"resume ticket {doc_id[:16]} names a non-partner uid")
    return data


# ── Identity + entitlement ───────────────────────────────────────────────────

def uid_for_sub(sub: str, *, prefix: str = UID_PREFIX) -> str:
    """Deterministic synthetic Firebase uid for a partner member. Hashed:
    uids are capped at 128 chars and appear in logs, so the partner's raw
    member id never rides in either."""
    return prefix + hashlib.sha256(sub.encode()).hexdigest()[:24]


def grant(uid: str, slug: str, tool_id: str, *, window_days: int, db=None) -> None:
    """Write the time-boxed partner entitlement, MERGING with any sports this
    member already holds.

    A member who bought two tools launches them separately — one assertion
    names one tool_id. The first cut wrote ``{"slugs": [slug]}`` with a plain
    Firestore ``set()``, so launching NCAAF silently revoked the NFL access
    granted minutes earlier (their still-open NFL tab started 402ing). Nothing
    caught it because every member to date owns exactly one tool.

    So expiry has to live PER SLUG, not per document: each launch refreshes
    only its own sport's window and leaves the others running on theirs.
    ``grants`` is the authority; ``slugs`` is the flattened view the league
    gates already read (they know nothing about partners), rebuilt here from
    the unexpired entries so a lapsed sport disappears from it even before the
    daily sweep runs.

    HARD GUARD: refuses any uid outside the partner namespaces. This module
    is the single non-Stripe writer to entitlements/{uid}, and only for its
    own prefixes — a bug that reached a real customer's doc would be
    clobber-fodder for the webhook recompute AND a rule violation.
    """
    if not partner_uid.is_partner_uid(uid):
        raise LaunchError(f"grant refused for non-partner uid {uid!r}")
    db = db or ent._firestore()
    now = dt.datetime.now(dt.timezone.utc)
    expires = now + dt.timedelta(days=window_days)

    ref = db.collection("entitlements").document(uid)
    snap = ref.get()
    existing = (snap.to_dict() or {}) if getattr(snap, "exists", False) else {}
    grants = dict(existing.get("grants") or {})

    grants[slug] = {
        "tool_id": tool_id,
        "expires_at": expires,
        "updated_at": now,
    }
    live = {sl: g for sl, g in grants.items()
            if (g.get("expires_at") or expires) > now}

    ref.set({
        "slugs": sorted(live),
        "grants": live,
        "packages": [{
            "sku": g["tool_id"],
            "label": f"inplayLABS: {g['tool_id']}",
            "status": "partner",
            "term": f"{window_days}d-launch-window",
        } for _, g in sorted(live.items())],
        "source": _SOURCE,
        # Doc-level expiry is the LATEST of the live windows, so the sweep
        # never deletes a doc that still has a running sport in it.
        "expires_at": max(g["expires_at"] for g in live.values()),
        "updated_at": now,
    })
    logger.info("ipl grant: uid=%s slug=%s tool=%s window=%dd (holds %s)",
                uid, slug, tool_id, window_days, ",".join(sorted(live)))


def sweep(db=None) -> dict:
    """Prune lapsed partner entitlements and expired jti docs.

    Filters source == inplaylabs client-side after a single-field query so
    no composite index is needed; partner docs number in the hundreds at
    most. Returns counts for the scheduler's logs.
    """
    db = db or ent._firestore()
    now = dt.datetime.now(dt.timezone.utc)
    removed = 0
    pruned_slugs = 0
    for snap in db.collection("entitlements").where("source", "==", _SOURCE).stream():
        data = snap.to_dict() or {}
        grants = data.get("grants") or {}
        if grants:
            # Per-slug expiry (multi-tool members): drop only the lapsed
            # sports, and delete the doc only once nothing is left running.
            live = {sl: g for sl, g in grants.items()
                    if (g.get("expires_at") is None or g["expires_at"] > now)}
            if len(live) == len(grants):
                continue
            if not live:
                snap.reference.delete()
                removed += 1
                continue
            snap.reference.set({
                **data,
                "slugs": sorted(live),
                "grants": live,
                "packages": [pk for pk in (data.get("packages") or [])
                             if pk.get("sku") in {g["tool_id"] for g in live.values()}],
                "expires_at": max(g["expires_at"] for g in live.values()),
            })
            pruned_slugs += len(grants) - len(live)
            continue
        expires = data.get("expires_at")
        if expires is not None and expires < now:
            snap.reference.delete()
            removed += 1
    jti_removed = 0
    for snap in db.collection(_JTI_COLLECTION).where("expire_at", "<", now).stream():
        snap.reference.delete()
        jti_removed += 1
    # Resume tickets a browser never redeemed (2026-12-03). The expiry is
    # re-checked here so a live ticket is never deleted mid-launch, whatever
    # the query returned.
    resume_removed = 0
    for snap in db.collection(_RESUME_COLLECTION).where("expire_at", "<", now).stream():
        expire_at = (snap.to_dict() or {}).get("expire_at")
        if expire_at is not None and expire_at >= now:
            continue
        snap.reference.delete()
        resume_removed += 1
    logger.info("ipl sweep: %d entitlements pruned, %d lapsed slugs dropped, "
                "%d jti pruned, %d resume tickets pruned",
                removed, pruned_slugs, jti_removed, resume_removed)
    return {"entitlements_pruned": removed, "slugs_pruned": pruned_slugs,
            "jti_pruned": jti_removed, "resume_pruned": resume_removed}


# ── Sweep caller: Cloud Scheduler OIDC (2026-11-30) ─────────────────────────
#
# The daily ipl-entitlement-sweep scheduler used to send a shared secret in a
# plaintext x-ipl-sweep-token header. Cloud Scheduler has no per-job IAM, so
# anyone holding cloudscheduler.viewer on golf-data-projects could read it,
# and the pipeline auditor's C13 grant would have (ssa-pipeline-audit
# ADR-0008). John, 2026-11-30: "Move sweep to OIDC first". The scheduler now
# sends a Google-signed OIDC ID token minted for a dedicated invoker service
# account that holds no project roles, so nothing secret lives in the job.

GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")


class SweepAuthError(Exception):
    """A refused sweep call. ``status`` is the HTTP answer: 401 for a missing,
    malformed, unverifiable, expired or wrong-audience/issuer token, 403 for a
    valid Google token minted for anyone but the invoker. ``reason`` goes to
    the logs only."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def sweep_auth_config() -> Optional[tuple[str, str]]:
    """(audience, invoker email) from IPL_SWEEP_AUDIENCE / IPL_SWEEP_INVOKER,
    or None while either is unset: the sweep route then 404s (dormant)."""
    audience = os.environ.get("IPL_SWEEP_AUDIENCE", "").strip()
    invoker = os.environ.get("IPL_SWEEP_INVOKER", "").strip()
    if not audience or not invoker:
        return None
    return audience, invoker


def _verify_google_id_token(token: str, audience: str) -> dict:
    """google-auth's own verification: the signature against Google's OAuth2
    certs (fetched over HTTPS, hence the route runs this off the event loop),
    iat/exp with the bridge's clock skew, aud == audience and a Google iss."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(
        token, google_requests.Request(), audience=audience,
        clock_skew_in_seconds=CLOCK_SKEW_SECONDS)


def verify_sweep_caller(authorization: str, *, audience: str, invoker: str) -> dict:
    """Accept the sweep call only from Cloud Scheduler's OIDC token for the
    invoker: ``Authorization: Bearer <Google-signed ID token>`` whose audience
    equals ``audience``, whose issuer is Google's (either spelling) and whose
    email is ``invoker`` with ``email_verified`` true (the boolean, not a
    truthy string). Fails closed: every exception from the verification is a
    refusal. The iss and aud checks repeat google-auth's on purpose, so this
    rule holds on its own. Returns the claims; raises SweepAuthError."""
    scheme, _, token = (authorization or "").strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise SweepAuthError(401, "no Bearer token")
    try:
        claims = _verify_google_id_token(token, audience)
    except Exception as exc:  # noqa: BLE001 — any failure refuses; none passes
        # google-auth quotes a malformed token whole in its message: keep the
        # diagnosis, never the token.
        detail = str(exc).replace(token, "<token>")[:200]
        raise SweepAuthError(
            401, f"ID token rejected: {type(exc).__name__}: {detail}") from exc
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise SweepAuthError(401, f"issuer {claims.get('iss')!r} is not Google")
    if claims.get("aud") != audience:
        raise SweepAuthError(
            401, f"audience {claims.get('aud')!r} is not the configured one")
    if claims.get("email") != invoker or claims.get("email_verified") is not True:
        raise SweepAuthError(
            403, f"token for {claims.get('email')!r} (email_verified="
                 f"{claims.get('email_verified')!r}) is not the sweep invoker")
    return claims


# ── Session mint (custom token → ID token → session cookie) ─────────────────

_IDENTITY_TOOLKIT = (
    "https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken"
)


def mint_id_token(uid: str) -> str:
    """create_session_cookie needs an ID token, not a uid (api/app.py mint
    path) — so exchange a custom token server-side via identitytoolkit.
    signInWithCustomToken auto-creates the Firebase user on first launch,
    which IS the partner-member provisioning step: no email, no password,
    no interactive flow."""
    from firebase_admin import auth as fb_auth  # after api.auth init

    custom = fb_auth.create_custom_token(uid)
    api_key = os.environ.get("FIREBASE_API_KEY", "")
    if not api_key:
        raise LaunchError("FIREBASE_API_KEY unset")
    resp = _requests.post(
        _IDENTITY_TOOLKIT,
        params={"key": api_key},
        json={"token": custom.decode() if isinstance(custom, bytes) else custom,
              "returnSecureToken": True},
        timeout=10,
    )
    if resp.status_code != 200:
        # The identitytoolkit error body names the key/SA problem precisely;
        # keep it out of the browser, put it in the logs.
        raise LaunchError(f"signInWithCustomToken {resp.status_code}: {resp.text[:200]}")
    return resp.json()["idToken"]
