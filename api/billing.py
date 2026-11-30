"""
Stripe billing for the SSA paywall: Checkout, Customer Portal, and the webhook
that keeps Firestore entitlements in sync.

Model (John's decisions, 2026-07-30; terms added 2026-08-08):
  - Recurring subscriptions via Stripe Checkout, in one of two TERMS: monthly,
    or a 6-month prepaid cycle (interval_count=6) at 50% off six monthly
    cycles. A term changes what a subscription costs and how often it renews —
    never what it unlocks, so entitlement slugs are term-blind.
  - Stackable à la carte: EACH purchase is its own Stripe subscription; a
    customer's access is the union of slugs across active subscriptions.
  - Bundles/All-Access are just SKUs whose price covers multiple slugs.
  - Upgrades (sport → bundle/all-access, and monthly → 6-month) replace the
    superseded subscriptions instead of stacking a second one. Since
    2026-08-26 an upgrade is a NEW Checkout for the target plan
    (apply_plan_change); the webhook cancels the replaced subscriptions with
    prorate=True only after checkout.session.completed. Stripe turns their
    unused time into a PENDING proration invoice item on the customer (linked
    to no subscription) that the new plan's first renewal applies once
    (measured 2026-11-30 on Managed Payments; CLAUDE.md). The in-place prorated price swap
    of 2026-08-07 is retired.
  - No free trials. Promotion codes allowed at checkout; the friend codes are
    100%-off-forever, single-use each (scripts/stripe_bootstrap_live.py).

Configuration (all env):
  STRIPE_SECRET_KEY        — sk_test_… / sk_live_…  (Secret Manager in prod)
  STRIPE_WEBHOOK_SECRET    — whsec_…                (Secret Manager in prod)
  STRIPE_PRICE_<SKU>       — the MONTHLY Stripe Price id for each catalog SKU,
                             e.g. STRIPE_PRICE_SPORT_CFL,
                             STRIPE_PRICE_BUNDLE_FOOTBALL,
                             STRIPE_PRICE_ALL_ACCESS.
  STRIPE_PRICE_<SKU>_6MO   — the 6-MONTH-term Price id for the same SKU. A
                             (SKU, term) with no price id configured 503s at
                             checkout but still displays.
  STRIPE_PORTAL_CONFIG     — optional billing-portal Configuration id (bpc_…)
                             created by the live bootstrap: cancel at period
                             end, no portal-side plan switches. Unset = the
                             account's default portal configuration.
  PUBLIC_BASE_URL          — absolute origin for success/cancel URLs
                             (default https://sportsbookscienceanalytics.com)

entitlements/{uid} has two writers, in disjoint uid namespaces. This webhook
writes the customers' docs. On every subscription event it re-lists the
customer's subscriptions from Stripe and rewrites the doc from scratch — a
FULL OVERWRITE that is idempotent, order-insensitive, and self-healing if an
event is missed (any later event repairs the doc). The other writer is the
inplayLABS partner bridge (api/partner.py, ADR-0002, armed 2026-08-26). It
writes only synthetic ipl_*/ipltest_* uids and merges per sport, and
partner.grant() refuses any other uid. The reverse direction is enforced
here since 2026-09-29 (John: block partner members from Stripe): every
function below that could create or change a Stripe object for the session
uid calls _refuse_partner first, which 403s a partner uid before any Stripe
or Firestore call. Both sides share api/partner_uid.is_partner_uid.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from fastapi import HTTPException

from api import entitlements as ent
from api import partner_uid

logger = logging.getLogger(__name__)

# Subscription statuses that grant access. past_due keeps access during
# Stripe's dunning window; canceled/unpaid/incomplete do not.
ACTIVE_STATUSES = {"active", "trialing", "past_due"}


def field(obj, key: str, default=None):
    """Safe field access for Stripe SDK objects: they support obj[key] but NOT
    dict-style .get() (attribute lookup raises instead — found 2026-07-30).
    Works on plain dicts too. None values fall back to the default."""
    try:
        val = obj[key]
    except (KeyError, TypeError, IndexError):
        return default
    return default if val is None else val


# Billing terms. Order matters: later entries outrank earlier ones, and a plan
# change may only hold or raise the term — a 6-month subscriber "switching" to
# monthly would strand months of prepaid credit against a cheaper price, so
# that path is blocked (cancel at period end and rebuy monthly instead).
TERMS = ("monthly", "6mo")
_TERM_RANK = {t: i for i, t in enumerate(TERMS)}
_TERM_NOUN = {"monthly": "monthly", "6mo": "6-month"}


def _validate_term(term: str) -> str:
    if term not in TERMS:
        raise HTTPException(404, f"Unknown billing term: {term}")
    return term


def _price_env(sku: str, term: str = "monthly") -> str:
    base = f"STRIPE_PRICE_{sku.upper()}"
    return base if term == "monthly" else f"{base}_6MO"


def price_ids_for_sku(sku: str, term: str = "monthly") -> list[str]:
    """Every price id that maps to this (SKU, term) — current first, then
    retired ones.

    Stripe Prices are IMMUTABLE: changing an amount mints a NEW price id while
    existing subscriptions keep billing on the old one. With a single id per SKU
    there is no configuration that serves new checkouts at the new price AND
    still recognises existing subscribers — the next webhook for a legacy
    customer would resolve to no SKU and zero their entitlements.

    So `STRIPE_PRICE_<SKU>` (and `…_6MO`) may be a comma-separated list. The
    FIRST entry is what new checkouts use; the rest stay resolvable forever.
    When you change a price, prepend the new id rather than replacing the old
    one.
    """
    raw = os.environ.get(_price_env(sku, term), "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def price_id_for_sku(sku: str, term: str = "monthly") -> str:
    """The price id NEW checkouts should use (first entry)."""
    ids = price_ids_for_sku(sku, term)
    return ids[0] if ids else ""


def sku_term_for_price_id(price_id: str) -> Optional[tuple[str, str]]:
    if not price_id:
        return None
    for sku in ent.SKUS:
        for term in TERMS:
            if price_id in price_ids_for_sku(sku, term):
                return sku, term
    return None


def sku_for_price_id(price_id: str) -> Optional[str]:
    hit = sku_term_for_price_id(price_id)
    return hit[0] if hit else None


def _item_term(item) -> str:
    """A subscription item's term, read off the price's own billing interval —
    authoritative even when the price id is unrecognised (e.g. an item resolved
    via subscription metadata after a repricing)."""
    rec = field(field(item, "price", {}), "recurring", {}) or {}
    if field(rec, "interval") == "month" and field(rec, "interval_count", 1) == 6:
        return "6mo"
    return "monthly"


def configured() -> bool:
    return bool(os.environ.get("STRIPE_SECRET_KEY"))


def show_prices() -> bool:
    """Launch gate (John, 2026-07-30): public pages show NO dollar amounts
    until Stripe is deliberately configured with final prices. The
    SHOW_PREVIEW_PRICES env is the local-dev override so pricing exploration
    still renders the ladder — never set it on Cloud Run."""
    if configured():
        return True
    return os.environ.get("SHOW_PREVIEW_PRICES", "").strip().lower() in {"1", "true", "yes"}


def _stripe():
    """Lazy import + key setup. Raises a friendly 503 when unconfigured so the
    UI can say 'billing not live yet' instead of stack-tracing."""
    if not configured():
        raise HTTPException(503, "Billing is not configured yet")
    import stripe

    stripe.api_key = os.environ["STRIPE_SECRET_KEY"]
    return stripe


# ── Partner members never enter Stripe (John, 2026-09-29) ────────────────────
# inplayLABS members (ADR-0002) get their access, and pay for it, on
# inplayLABS. If one bought here, the webhook's full-overwrite _recompute
# would drop their partner grants/source/expires_at, and the next launch's
# partner.grant() set() would drop the Stripe slugs, so a paying member could
# lose paid access. Refusal is server-side on every path that could create or
# change Stripe objects (and so, via the webhook, entitlements) for the
# session uid. /pricing hides the controls for a partner session too, but
# that is cosmetic; this is the control.

# inplayLABS sells one tool per sport (the IPL_TOOL_MAP tools), not Golf, the
# Football Bundle or All-Access, so this must not send a member there for
# everything (/pricing's partner cards carry the per-package truth).
PARTNER_BILLING_DETAIL = (
    "You're signed in through inplayLABS, so SSA packages can't be bought, "
    "upgraded or managed on an inplayLABS sign-in. The SSA models "
    "inplayLABS offers are added or changed in your inplayLABS account."
)


def _refuse_partner(user: dict, action: str) -> None:
    """403 a partner session before anything touches Stripe or Firestore."""
    uid = (user or {}).get("uid")
    if partner_uid.is_partner_uid(uid):
        logger.warning("Billing %s refused for inplayLABS partner uid %s "
                       "(partner members never enter Stripe)", action, uid)
        raise HTTPException(403, PARTNER_BILLING_DETAIL)


# ── Checkout ─────────────────────────────────────────────────────────────────

def _base_url() -> str:
    return os.environ.get("PUBLIC_BASE_URL", "https://sportsbookscienceanalytics.com").rstrip("/")


def _get_or_create_customer(user: dict) -> str:
    """Stripe customer id for this Firebase uid, creating (and persisting the
    mapping) on first checkout. Refuses a partner uid itself, as the last line
    of defence: every public caller already did, but a new caller that forgets
    must still never mint a Stripe customer for an ipl_*/ipltest_* uid."""
    _refuse_partner(user, "customer creation")
    stripe = _stripe()
    uid = user["uid"]
    email = (user.get("email") or "").lower()

    existing = ent.get_customer(uid)
    if existing and existing.get("stripe_customer_id"):
        return existing["stripe_customer_id"]

    customer = stripe.Customer.create(email=email or None, metadata={"uid": uid})
    ent.set_customer(uid, email, customer.id)
    logger.info("Created Stripe customer %s for uid %s", customer.id, uid)
    return customer.id


def create_checkout_session(user: dict, sku: str, term: str = "monthly",
                            origin_sport: str = "") -> str:
    """Create a subscription Checkout session for one (SKU, term); returns the
    URL. `origin_sport` is the league the buyer came from (the ?sport= deep
    link) — allow-listed and echoed on the success URL so /account can point
    its post-checkout banner at the right dashboard."""
    _refuse_partner(user, "checkout")
    _validate_term(term)
    if sku not in ent.SKUS:
        raise HTTPException(404, f"Unknown package: {sku}")

    price_id = price_id_for_sku(sku, term)
    if not price_id:
        raise HTTPException(
            503, f"Package {sku} has no {_TERM_NOUN[term]} Stripe price configured yet")

    stripe = _stripe()
    customer_id = _get_or_create_customer(user)

    # PARTIAL overlap is an upgrade, not a second purchase. Holding NCAAF and
    # checking out the Football Bundle here would leave BOTH billing — the
    # customer paying for what the bundle alone grants, with the redundant one
    # hidden behind "✓ Included". Same for buying the 6-month term of a package
    # already held monthly. Send them through the upgrade flow instead
    # (apply_plan_change: a new Checkout, then the webhook retires the
    # replaced subscriptions with proration once it completes).
    replaceable, blocked = _scan_changes(customer_id, sku, term)
    if blocked:
        _raise_blocked(blocked, sku)
    if replaceable:
        raise HTTPException(
            409,
            "That package replaces one you already have — use the upgrade flow "
            "instead: you pay the new package price today, and your current "
            "plan is canceled once checkout completes "
            "(POST /api/billing/change)",
        )

    # Refuse pointless double-buys: everything this SKU grants is already held
    # (and, per the scan above, not by anything this purchase would replace).
    held = set(ent.get_entitlements(user["uid"])["slugs"])
    if ent.covered(held, ent.SKUS[sku]["slugs"]):
        raise HTTPException(409, "Your current packages already include this")

    # The success URL names the SKU so /account can poll /api/me until this
    # exact purchase lands, plus the buyer's origin league when the pricing
    # page was reached via a ?sport= deep link. Allow-listed values only —
    # both land in a URL (sku was validated against ent.SKUS above).
    success_url = f"{_base_url()}/account?checkout=success&sku={sku}"
    if origin_sport in ent.SPORT_SLUGS:
        success_url += f"&sport={origin_sport}"

    session = stripe.checkout.Session.create(
        mode="subscription",
        customer=customer_id,
        line_items=[{"price": price_id, "quantity": 1}],
        allow_promotion_codes=True,
        # The friend codes are 100%-off-forever: a $0-forever subscription needs
        # no card, and Stripe only skips collection when nothing will ever be
        # due — paying customers are still asked for one.
        payment_method_collection="if_required",
        client_reference_id=user["uid"],
        subscription_data={"metadata": {"uid": user["uid"], "sku": sku, "term": term}},
        integration_identifier="ssa-paywall-checkout-kvqhmwrz",
        success_url=success_url,
        cancel_url=f"{_base_url()}/pricing?checkout=canceled",
    )
    return session.url


# ── Plan changes (upgrade) ───────────────────────────────────────────────────
# John's call, 2026-08-07. Buying a SKU that supersedes something you already
# hold used to create a SECOND subscription and leave the first one billing —
# e.g. NCAAF + Football Bundle both charging for what the bundle alone grants,
# and the redundant card then renders "✓ Included in All-Access" so the
# still-charging subscription becomes invisible on the pricing page.
#
# The 2026-08-07 fix CHANGED the existing subscription's price in place
# (Subscription.modify, prorated), and terms (2026-08-08) rode the same swap.
# That mechanism was retired on 2026-08-26 (see apply_plan_change): an upgrade
# is now a NEW Checkout for the target (SKU, term), and only after
# checkout.session.completed does the webhook cancel the replaced
# subscriptions with prorate=True, so the new plan's full price is due at
# checkout. Stripe records the replaced plans' unused time as a pending
# proration invoice item on the customer (linked to no subscription), which
# the new plan's first renewal applies once (measured 2026-11-30). The same
# flow covers monthly → 6-month on the SAME SKU. The one asymmetry left: a
# change may never LOWER the term on the same SKU (6-month NCAAF → monthly
# NCAAF); that attempt is BLOCKED (_raise_blocked). A bigger
# package on monthly against a held 6-month one is an ordinary upgrade now
# (see _scan_changes).


def _scan_changes(customer_id: str, target_sku: str,
                  term: str = "monthly") -> tuple[list[dict], list[dict]]:
    """Classify the customer's active subscription items against a proposed
    (SKU, term) purchase: (replaceable, blocked).

    replaceable — items the purchase fully supersedes, either because every
    slug they grant is also granted by the target (NCAAF → Football Bundle,
    anything → All-Access) or because it's the same SKU moving up a term
    (monthly → 6-month). These are retired with prorate=True once the upgrade
    checkout is PAID; their unused time becomes a pending proration credit
    item (see apply_plan_change).

    blocked — ONLY the same-SKU term downgrade (6mo NCAAF → monthly NCAAF):
    that is not an upgrade at all, just a worse term. Until 2026-08-26 any
    lower-term target was blocked — including a BIGGER package on monthly held
    against a 6-month sport/bundle — because the old in-place price swap would
    have stranded the prepaid remainder. The Checkout flow cancels it with
    proration instead, so that combination now simply works (it was
    the bug report: 'upgrading to a larger package on monthly from a 6-month
    plan does nothing').
    """
    stripe = _stripe()
    target_slugs = set(ent.SKUS[target_sku]["slugs"])
    covers_everything = ent.ALL_SLUG in target_slugs
    replaceable: list[dict] = []
    blocked: list[dict] = []
    subs = stripe.Subscription.list(customer=customer_id, status="all", limit=100)
    for sub in subs.auto_paging_iter():
        if sub.status not in ACTIVE_STATUSES:
            continue
        for item in sub["items"]["data"]:
            held_sku = sku_for_price_id(item["price"]["id"]) or field(
                field(sub, "metadata", {}), "sku")
            if held_sku not in ent.SKUS:
                continue
            held_term = _item_term(item)
            held_slugs = set(ent.SKUS[held_sku]["slugs"])
            same_sku = held_sku == target_sku
            slug_subset = covers_everything or held_slugs <= target_slugs
            if same_sku and held_term == term:
                continue  # identical purchase — covered() answers this one
            if not same_sku and not slug_subset:
                continue  # independent packages; they stack
            entry = {
                "subscription_id": sub.id,
                "item_id": item["id"],
                "sku": held_sku,
                "term": held_term,
                "label": ent.SKUS[held_sku]["label"],
            }
            if same_sku and _TERM_RANK[term] < _TERM_RANK[held_term]:
                blocked.append(entry)
            else:
                replaceable.append(entry)
    # Same-SKU term switches first: when one exists it is the natural primary
    # (the subscription being re-termed), ahead of slug-superseded extras.
    replaceable.sort(key=lambda e: (e["sku"] != target_sku, e["label"]))
    return replaceable, blocked


def _superseded(customer_id: str, target_sku: str, term: str = "monthly") -> list[dict]:
    """Back-compat shim: just the replaceable half of _scan_changes."""
    return _scan_changes(customer_id, target_sku, term)[0]


def _raise_blocked(blocked: list[dict], sku: str) -> None:
    # Only reachable for the same-SKU term downgrade now (see _scan_changes).
    raise HTTPException(
        409,
        "You're prepaid on the 6-month term for " +
        ", ".join(b["label"] for b in blocked) +
        " — switching it to monthly isn't an upgrade. To move to monthly, "
        "cancel it from your account and subscribe monthly once the paid "
        "term ends.",
    )


def plan_change_preview(user: dict, sku: str, term: str = "monthly") -> dict:
    """What buying (`sku`, `term`) would actually do, WITHOUT doing it.

    Returns `kind: "new"` when nothing is superseded (ordinary Checkout), or
    `kind: "upgrade"` with the labels of the subscriptions it replaces. Since
    2026-08-26 the upgrade quote is the target's plain package price
    (`ent.display_cents`, returned as both `due_now_cents` and `then_cents`),
    not a Stripe proration preview: the upgrade is a new Checkout, and the
    replaced subscriptions' unused time becomes a pending proration credit
    item once the webhook cancels them (see apply_plan_change).

    Refuses a partner uid: when a customer mapping exists this lists the
    customer's Stripe subscriptions, and it is step one of both the checkout
    and the upgrade flows on /pricing, so the refusal surfaces here first.
    """
    _refuse_partner(user, "change-preview")
    _validate_term(term)
    if sku not in ent.SKUS:
        raise HTTPException(404, f"Unknown package: {sku}")
    price_id = price_id_for_sku(sku, term)
    if not price_id:
        raise HTTPException(
            503, f"Package {sku} has no {_TERM_NOUN[term]} Stripe price configured yet")

    existing = ent.get_customer(user["uid"])
    customer_id = existing.get("stripe_customer_id") if existing else None

    replaceable: list[dict] = []
    if customer_id:
        replaceable, blocked = _scan_changes(customer_id, sku, term)
        if blocked:
            _raise_blocked(blocked, sku)

    if not replaceable:
        held = set(ent.get_entitlements(user["uid"])["slugs"])
        if ent.covered(held, ent.SKUS[sku]["slugs"]):
            raise HTTPException(409, "Your current packages already include this")
        return {"kind": "new", "sku": sku, "term": term, "replaces": []}

    # Upgrades now settle through Checkout (John, 2026-08-26 — see
    # apply_plan_change), so the quote is the plain package price: the member
    # pays the new plan at checkout, and every replaced subscription is
    # cancelled WITH proration: a pending credit item for its unused time,
    # not customer-balance credit (see apply_plan_change). No preview call —
    # the old create_preview was also a 503 source when Stripe balked.
    then_cents = ent.display_cents(sku, term)
    return {
        "kind": "upgrade",
        "sku": sku,
        "term": term,
        "label": ent.SKUS[sku]["label"],
        "replaces": [s["label"] for s in replaceable],
        "credited": [s["label"] for s in replaceable],
        "due_now_cents": then_cents,
        "then_cents": then_cents,
        "renews_every": _TERM_NOUN[term],
    }


def apply_plan_change(user: dict, sku: str, term: str = "monthly") -> dict:
    """Start an upgrade: a NEW Checkout session for (`sku`, `term`) that, once
    PAID, retires every superseded subscription (John, 2026-08-26).

    This replaces the in-place `Subscription.modify` price swap, which had two
    live defects its design could not patch around:

    - It charged the stored card the moment the button was clicked — one
      misclick was a real charge with no confirmation screen.
    - Stripe discounts ride the SUBSCRIPTION, not the price, so a promo code
      redeemed on a cheap single-sport plan silently carried onto the swapped-in
      All-Access price — a working exploit, and exactly how one customer got a
      sport-level code applied to the whole site.

    Checkout closes both: the member confirms card and price explicitly, and
    the new subscription starts with NO inherited discount
    (`allow_promotion_codes` is off for upgrade sessions — codes are for new
    purchases). The replaced subscriptions are NOT touched here: the session
    carries their ids in metadata, and the webhook cancels them with
    `prorate=True` only after `checkout.session.completed`, so an abandoned
    checkout changes nothing.

    What that proration does is NOT verified end to end. Stripe documents
    `prorate` as generating "a proration invoice item that credits remaining
    unused time": a PENDING invoice item tied to the cancelled subscription,
    not customer-balance credit. Invoice items set to one subscription are
    ignored by other subscriptions' scheduled invoices, and Stripe's cancel
    guide says items left by an immediate cancel "won't be processed unless
    you specifically generate an invoice that includes them" (while also
    warning another active subscription might bill them). So whether the
    new plan's renewals ever apply the credit is open, so customer copy makes
    no claim about it (John, 2026-09-29). `invoice_now=True` would
    finalize a negative invoice and move the credit onto the balance, which
    Stripe applies to the next finalized invoice. That is a billing change,
    John's call after the sandbox check in CLAUDE.md.
    """
    _refuse_partner(user, "plan change")
    plan = plan_change_preview(user, sku, term)
    if plan["kind"] != "upgrade":
        raise HTTPException(409, "Nothing to upgrade — use checkout instead")

    existing = ent.get_customer(user["uid"])
    customer_id = existing["stripe_customer_id"]
    replaceable, blocked = _scan_changes(customer_id, sku, term)
    if blocked:
        _raise_blocked(blocked, sku)
    if not replaceable:
        raise HTTPException(409, "Nothing to upgrade — use checkout instead")
    price_id = price_id_for_sku(sku, term)
    stripe = _stripe()

    replaced_ids = sorted({s["subscription_id"] for s in replaceable})
    session = stripe.checkout.Session.create(
        mode="subscription",
        customer=customer_id,
        line_items=[{"price": price_id, "quantity": 1}],
        # No promo codes on upgrades — see the docstring. The discount attached
        # to the OLD subscription dies with it at cancellation.
        allow_promotion_codes=False,
        payment_method_collection="if_required",
        client_reference_id=user["uid"],
        metadata={"upgrade_replaces": ",".join(replaced_ids)},
        subscription_data={"metadata": {"uid": user["uid"], "sku": sku, "term": term}},
        integration_identifier="ssa-paywall-checkout-kvqhmwrz",
        success_url=f"{_base_url()}/account?upgrade=success",
        cancel_url=f"{_base_url()}/pricing?upgrade=canceled",
    )
    logger.info("Upgrade checkout for %s: %s/%s replaces %s", user["uid"], sku,
                term, replaced_ids)
    return {"url": session.url, "sku": sku, "term": term,
            "replaced": [s["label"] for s in replaceable]}


def create_portal_session(user: dict) -> str:
    """Stripe Customer Portal (cancel / payment method / invoices).

    STRIPE_PORTAL_CONFIG pins the bootstrap-created configuration: cancel takes
    effect at period end (access runs out the paid-for time, John 2026-08-08),
    and portal-side plan switches are off — upgrades go through
    apply_plan_change so SKU metadata and proration behave.

    Refuses a partner uid: the portal can cancel or change subscriptions,
    which the webhook turns into entitlement writes. A partner uid holding a
    pre-2026-09-29 subscription is handled by an operator in the Stripe
    Dashboard, not here (and /account never renders for an email-less
    partner session anyway).
    """
    _refuse_partner(user, "portal")
    stripe = _stripe()
    existing = ent.get_customer(user["uid"])
    if not existing or not existing.get("stripe_customer_id"):
        raise HTTPException(404, "No billing profile yet — subscribe to a package first")
    kwargs = {}
    portal_config = os.environ.get("STRIPE_PORTAL_CONFIG", "").strip()
    if portal_config:
        kwargs["configuration"] = portal_config
    session = stripe.billing_portal.Session.create(
        customer=existing["stripe_customer_id"],
        return_url=f"{_base_url()}/account",
        **kwargs,
    )
    return session.url


# ── Webhook → entitlements sync ──────────────────────────────────────────────

def _warn_if_partner(uid: str, etype: str, customer_id: str) -> None:
    """Make a Stripe event for a partner uid LOUD, without changing what the
    webhook does with it.

    Checkout refuses partner uids in code since 2026-09-29 (live from the
    deploy that carries it), so an event that resolves to one should be a
    purchase made before that deploy, a Checkout session opened before it
    and completed afterwards (Stripe keeps a session open up to 24h), or a
    bypass such as a subscription created in the Stripe Dashboard. Either way
    the webhook still recomputes, deliberately: skipping the write would leave
    the doc out of step with Stripe (a cancellation would never revoke, a new
    subscription would never grant), and refusing with a non-2xx only makes
    Stripe retry the same event for days. The cost is known: _recompute
    overwrites the partner doc (grants/source/expires_at dropped), and the
    member's next launch rewrites it partner-only for the launched sport,
    dropping the Stripe slugs. The WARNING names the uid so an operator can
    reconcile by hand (cancel or refund the subscription in the Stripe
    Dashboard, then let the member relaunch from inplayLABS).
    """
    if partner_uid.is_partner_uid(uid):
        logger.warning(
            "Stripe %s resolved to inplayLABS partner uid %s (customer %s): "
            "entitlements/%s will be overwritten from Stripe state, dropping "
            "its partner grants; reconcile by hand (ADR-0002 decision 2)",
            etype, uid, customer_id, uid)


def _recompute(uid: str, stripe_customer_id: str) -> None:
    """Rewrite entitlements/{uid} as a pure function of the customer's current
    subscription list. Called on every relevant webhook event."""
    stripe = _stripe()
    subs = stripe.Subscription.list(
        customer=stripe_customer_id, status="all", limit=100
    )
    slugs: list[str] = []
    packages: list[dict] = []
    unresolved: list[str] = []
    for sub in subs.auto_paging_iter():
        if sub.status not in ACTIVE_STATUSES:
            continue
        for item in sub["items"]["data"]:
            sku = sku_for_price_id(item["price"]["id"])
            if sku is None:
                # Fall back to the SKU we stamped on the subscription at
                # checkout (see create_checkout_session's subscription_data).
                # This is what keeps a customer alive across a price change:
                # the price id they bought at may since have been retired, but
                # the subscription still carries what they actually bought.
                meta_sku = field(field(sub, "metadata", {}), "sku")
                if meta_sku in ent.SKUS:
                    logger.info("Subscription %s price %s unrecognised; resolved "
                                "via metadata to %s", sub.id, item["price"]["id"], meta_sku)
                    sku = meta_sku
            if sku is None:
                # Never silently drop an ACTIVE item — that would rewrite the
                # entitlement doc without it and revoke paid access. Collect and
                # abort below instead.
                logger.error("Subscription %s has unresolvable price %s",
                             sub.id, item["price"]["id"])
                unresolved.append(f"{sub.id}:{item['price']['id']}")
                continue
            spec = ent.SKUS[sku]
            slugs.extend(spec["slugs"])
            packages.append({
                "sku": sku,
                "label": spec["label"],
                "status": sub.status,
                "term": _item_term(item),
                "current_period_end": field(sub, "current_period_end")
                    or field(item, "current_period_end"),
                "subscription_id": sub.id,
            })
    if unresolved:
        # write_entitlements is a FULL overwrite with no merge, so writing now
        # would drop whatever these items grant and lock a paying customer out
        # of every league at once — silently, because the webhook would still
        # return 200. Raise instead: the doc keeps its previous value, Stripe
        # retries and surfaces the failure in the dashboard, and the operator
        # fixes it by adding the retired price id to STRIPE_PRICE_<SKU>.
        raise HTTPException(
            500,
            "Unresolvable subscription price(s); refusing to rewrite entitlements: "
            + ", ".join(unresolved),
        )
    ent.write_entitlements(uid, slugs, packages)


# Subscription states that never bill again; anything else may still charge.
_TERMINAL_STATUSES = {"canceled", "incomplete_expired"}


def _retire_superseded(session_id: str, sub_id: str) -> bool:
    """Cancel one subscription an upgrade replaced, with proration. True when
    it is retired: cancelled now, already in a terminal state (a webhook
    redelivery meeting its own earlier cancel), or unknown to Stripe. False
    when it may still be billing, e.g. a connection error or rate limit on
    the cancel: the webhook then fails the event so Stripe redelivers it.
    Until 2026-09-29 every exception here was read as "already retired" and
    answered 200, which left the old plan billing beside the new one."""
    stripe = _stripe()
    try:
        stripe.Subscription.cancel(sub_id, prorate=True)
        logger.info("Upgrade %s: cancelled superseded %s", session_id, sub_id)
        return True
    except Exception as exc:  # noqa: BLE001 — classified by the read below
        cancel_error = exc
    try:
        status = field(stripe.Subscription.retrieve(sub_id), "status")
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "code", None) == "resource_missing":
            logger.info("Upgrade %s: superseded %s does not exist (%s)",
                        session_id, sub_id, cancel_error)
            return True
        logger.error("Upgrade %s: cancelling superseded %s failed (%s) and its "
                     "status could not be read (%s); it may still be billing",
                     session_id, sub_id, cancel_error, exc)
        return False
    if status in _TERMINAL_STATUSES:
        logger.info("Upgrade %s: superseded %s already %s", session_id, sub_id,
                    status)
        return True
    logger.error("Upgrade %s: cancelling superseded %s failed (%s) and it is "
                 "still %s; it may still be billing", session_id, sub_id,
                 cancel_error, status)
    return False


def handle_webhook(payload: bytes, sig_header: Optional[str]) -> dict:
    """Verify + dispatch a Stripe webhook event. Always returns 200-shaped
    data for events we deliberately ignore, so Stripe doesn't retry them."""
    stripe = _stripe()
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "Webhook secret not configured")
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, secret)
    except Exception as exc:
        logger.warning("Webhook signature rejected: %s", exc)
        raise HTTPException(400, "Bad signature") from None

    etype = event["type"]
    obj = event["data"]["object"]

    if etype == "checkout.session.completed":
        uid = field(obj, "client_reference_id")
        customer_id = field(obj, "customer")
        if uid and customer_id:
            _warn_if_partner(uid, etype, customer_id)
            # Upgrade sessions carry the superseded subscription ids; retire
            # them only now — after payment — so an abandoned checkout leaves
            # the customer exactly where they were. prorate=True leaves a
            # pending proration credit item for each one's unused time (not
            # balance credit; see apply_plan_change). Idempotent:
            # webhook redelivery meets already-cancelled subscriptions, which
            # is success, not an error. Cancel BEFORE recompute so the
            # entitlement write reflects the post-upgrade state in one pass.
            replaces = field(field(obj, "metadata", {}) or {}, "upgrade_replaces", "") or ""
            not_retired = [
                sub_id for sub_id in [x for x in replaces.split(",") if x]
                if not _retire_superseded(field(obj, "id"), sub_id)]
            email = field(field(obj, "customer_details", {}), "email", "") or ""
            ent.set_customer(uid, email.lower(), customer_id)
            _recompute(uid, customer_id)
            if not_retired:
                # After the entitlement write, so the new plan's access is
                # live; the non-2xx makes Stripe redeliver this event, and the
                # retry retires what is left (see _retire_superseded).
                raise HTTPException(
                    500,
                    f"Upgrade {field(obj, 'id')}: superseded subscription(s) "
                    f"not cancelled: {', '.join(not_retired)}",
                )
        else:
            logger.error("checkout.session.completed missing uid/customer: %s",
                         field(obj, "id"))

    elif etype in {
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    }:
        customer_id = field(obj, "customer")
        uid = field(field(obj, "metadata", {}), "uid") or (
            ent.uid_for_stripe_customer(customer_id) if customer_id else None
        )
        if uid and customer_id:
            _warn_if_partner(uid, etype, customer_id)
            _recompute(uid, customer_id)
        else:
            logger.error("Subscription event %s: cannot resolve uid (customer=%s)",
                         etype, customer_id)

    return {"received": True, "type": etype}
