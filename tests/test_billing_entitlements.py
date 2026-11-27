"""Billing + entitlement tests for the apex hub.

The apex had none until 2026-08-07, even though the SKU catalog, `covered()` and
`_recompute` are what every league's paywall ultimately rests on. These pin:

  * the purchase -> slug matrix (one league / football bundle / all-access),
  * that an unrecognised Stripe price can never silently revoke a customer,
  * that an upgrade replaces the old subscription instead of stacking onto it.

Stripe is stubbed throughout — these are logic tests, not integration tests.
Where an upgrade's proration credit lands (which invoice, if any, applies the
pending item the cancel leaves) still needs a real sandbox transaction; see
the upgrade-credit deploy gate in CLAUDE.md.
"""
from __future__ import annotations

import os
import sys
import types

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import billing  # noqa: E402
from api import entitlements as ent  # noqa: E402


# ── SKU → slug matrix (claims A / B / C) ─────────────────────────────────────

def _unlocks(slugs):
    """Mirror of every league's gate: `sport in slugs or "all" in slugs`."""
    held = set(slugs)
    return [s for s in ent.SPORT_SLUGS if s in held or ent.ALL_SLUG in held]


def test_one_league_unlocks_only_that_league():
    assert _unlocks(ent.SKUS["sport_cfl"]["slugs"]) == ["cfl"]
    assert _unlocks(ent.SKUS["sport_ncaaf"]["slugs"]) == ["ncaaf"]
    assert _unlocks(ent.SKUS["sport_golf"]["slugs"]) == ["golf"]
    assert _unlocks(ent.SKUS["sport_nba"]["slugs"]) == ["nba"]
    assert _unlocks(ent.SKUS["sport_nhl"]["slugs"]) == ["nhl"]


def test_nfl_package_unlocks_both_nfl_modules():
    # One slug, two products: /elomodel and /mockdrafts both check "nfl".
    assert ent.SKUS["sport_nfl"]["slugs"] == ["nfl"]
    assert _unlocks(["nfl"]) == ["nfl"]


def test_football_bundle_is_exactly_ncaaf_plus_nfl():
    got = _unlocks(ent.SKUS["bundle_football"]["slugs"])
    assert sorted(got) == ["ncaaf", "nfl"]


def test_all_access_unlocks_every_sport_including_unlaunched():
    got = _unlocks(ent.SKUS["all_access"]["slugs"])
    assert sorted(got) == sorted(ent.SPORT_SLUGS)
    # Sports with no product yet must be covered with no migration (NBA and
    # NHL were in this tuple until they got SKUs on 2026-10-14 — All-Access
    # holders gained both with no Firestore touch, which is the point).
    for future in ("soccer",):
        assert future in got


def test_covered_blocks_only_fully_redundant_buys():
    assert ent.covered({"all"}, ent.SKUS["sport_cfl"]["slugs"]) is True
    assert ent.covered({"ncaaf", "nfl"}, ent.SKUS["bundle_football"]["slugs"]) is True
    assert ent.covered({"cfl"}, ent.SKUS["sport_nfl"]["slugs"]) is False
    # Partial overlap is NOT "covered" — it's an upgrade, handled separately.
    assert ent.covered({"ncaaf"}, ent.SKUS["bundle_football"]["slugs"]) is False


# ── Price id resolution (B1) ─────────────────────────────────────────────────

def test_price_env_accepts_a_list_so_retired_ids_stay_resolvable(monkeypatch):
    # Stripe Prices are immutable: a new amount means a new id, and existing
    # subscriptions keep billing on the old one.
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_NEW, price_OLD")
    assert billing.price_ids_for_sku("sport_ncaaf") == ["price_NEW", "price_OLD"]
    # New checkouts use the first entry...
    assert billing.price_id_for_sku("sport_ncaaf") == "price_NEW"
    # ...but a legacy subscriber still resolves.
    assert billing.sku_for_price_id("price_OLD") == "sport_ncaaf"
    assert billing.sku_for_price_id("price_NEW") == "sport_ncaaf"


def test_unknown_price_resolves_nothing(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_NEW")
    assert billing.sku_for_price_id("price_GONE") is None


# ── _recompute must never silently revoke (B1) ───────────────────────────────

class _Sub(dict):
    """Minimal Stripe-like subscription; attribute access for id/status."""

    def __init__(self, sid, status, price_ids, meta=None):
        super().__init__({
            "items": {"data": [
                {"id": f"si_{i}", "price": {"id": p}} for i, p in enumerate(price_ids)
            ]},
            "metadata": meta or {},
            "status": status,
            "id": sid,
        })
        self.id = sid
        self.status = status


class _SubList:
    def __init__(self, subs):
        self._subs = subs

    def auto_paging_iter(self):
        return iter(self._subs)


def _fake_stripe(subs):
    mod = types.SimpleNamespace()
    mod.Subscription = types.SimpleNamespace(
        list=lambda **kw: _SubList(subs),
        modify=lambda *a, **k: None,
        delete=lambda *a, **k: None,
    )
    return mod


def test_recompute_writes_union_of_active_subscriptions(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_SPORT_CFL", "price_cfl")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_GOLF", "price_golf")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_cfl"]),
        _Sub("sub_2", "active", ["price_golf"]),
        _Sub("sub_3", "canceled", ["price_cfl"]),
    ]))
    written = {}
    monkeypatch.setattr(ent, "write_entitlements",
                        lambda uid, slugs, pkgs: written.update(slugs=sorted(set(slugs))))
    billing._recompute("uid1", "cus_1")
    assert written["slugs"] == ["cfl", "golf"]


def test_recompute_falls_back_to_subscription_metadata_after_a_price_change(monkeypatch):
    """The exact go-live failure: the price id was retired, so the lookup misses.
    The SKU stamped at checkout must keep the customer alive."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_NEW")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_RETIRED"], meta={"uid": "uid1", "sku": "sport_ncaaf"}),
    ]))
    written = {}
    monkeypatch.setattr(ent, "write_entitlements",
                        lambda uid, slugs, pkgs: written.update(slugs=sorted(set(slugs))))
    billing._recompute("uid1", "cus_1")
    assert written["slugs"] == ["ncaaf"], "a price change must not drop the customer"


def test_recompute_refuses_to_write_when_a_price_is_unresolvable(monkeypatch):
    """No metadata AND no matching price: writing would zero the doc and lock the
    customer out of every league. It must raise so Stripe retries instead."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_NEW")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_MYSTERY"]),
    ]))
    calls = []
    monkeypatch.setattr(ent, "write_entitlements",
                        lambda uid, slugs, pkgs: calls.append(slugs))
    with pytest.raises(HTTPException) as exc:
        billing._recompute("uid1", "cus_1")
    assert exc.value.status_code == 500
    assert not calls, "must not overwrite entitlements when an item is unresolved"


# ── Upgrades replace rather than stack (B3) ──────────────────────────────────

def test_superseded_detects_an_upgrade_but_not_a_downgrade(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_ncaaf")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_ncaaf"]),
    ]))
    # NCAAF -> Football Bundle replaces the NCAAF sub.
    up = billing._superseded("cus_1", "bundle_football")
    assert [s["sku"] for s in up] == ["sport_ncaaf"]
    # NCAAF -> Golf replaces nothing (they're independent).
    assert billing._superseded("cus_1", "sport_golf") == []


def test_all_access_supersedes_everything_held(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_SPORT_CFL", "price_cfl")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_GOLF", "price_golf")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_cfl"]),
        _Sub("sub_2", "active", ["price_golf"]),
    ]))
    up = billing._superseded("cus_1", "all_access")
    assert sorted(s["sku"] for s in up) == ["sport_cfl", "sport_golf"]


def test_checkout_refuses_a_partial_overlap_and_points_at_the_upgrade(monkeypatch):
    """The double-billing bug: this used to create a SECOND subscription while
    the superseded one kept charging."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_ncaaf")
    monkeypatch.setenv("STRIPE_PRICE_BUNDLE_FOOTBALL", "price_bundle")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_ncaaf"]),
    ]))
    monkeypatch.setattr(ent, "get_entitlements", lambda uid: {"slugs": ["ncaaf"], "packages": []})
    monkeypatch.setattr(billing, "_get_or_create_customer", lambda user: "cus_1")
    with pytest.raises(HTTPException) as exc:
        billing.create_checkout_session({"uid": "uid1", "email": "a@b.c"}, "bundle_football")
    assert exc.value.status_code == 409
    detail = str(exc.value.detail)
    assert "upgrade" in detail.lower()
    # John, 2026-09-29: the upgrade is a new Checkout at the full price, and
    # the webhook cancels the replaced plan once it completes. /pricing shows
    # this detail verbatim if checkout 409s. No claim about credit for unused
    # time: whether the cancel's proration ever lands is unresolved (see
    # tests/test_upgrade_copy.py, which scans every 409 detail for one).
    assert ("you pay the new package price today, and your current plan is "
            "canceled once checkout completes") in detail


def test_checkout_success_url_names_the_sku_and_allowlisted_origin(monkeypatch):
    """E4 (2026-09-02): /account?checkout=success polls /api/me for the success
    URL's &sku= and deep-links the buyer's origin league via &sport=. The sport
    value lands in a URL, so anything outside SPORT_SLUGS must be dropped —
    never echoed."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_CFL", "price_cfl_m")
    sessions = []
    fake = _fake_stripe([])
    fake.checkout = types.SimpleNamespace(Session=types.SimpleNamespace(
        create=lambda **kw: sessions.append(kw) or types.SimpleNamespace(
            url="https://checkout.stripe.com/s")))
    monkeypatch.setattr(billing, "_stripe", lambda: fake)
    monkeypatch.setattr(billing, "_get_or_create_customer", lambda user: "cus_1")
    monkeypatch.setattr(ent, "get_entitlements", lambda uid: {"slugs": [], "packages": []})

    billing.create_checkout_session({"uid": "u", "email": "a@b.c"}, "sport_cfl",
                                    origin_sport="cfl")
    assert sessions[-1]["success_url"].endswith(
        "/account?checkout=success&sku=sport_cfl&sport=cfl")

    billing.create_checkout_session({"uid": "u", "email": "a@b.c"}, "sport_cfl",
                                    origin_sport="javascript:evil")
    assert sessions[-1]["success_url"].endswith(
        "/account?checkout=success&sku=sport_cfl")


# ── Terms: 6-month prices, term switches, and the downgrade block (2026-08-08) ─

def _six_sub(sid, status, price_id, meta=None):
    """A subscription whose one item bills every 6 months (interval_count=6)."""
    sub = _Sub(sid, status, [price_id], meta)
    sub["items"]["data"][0]["price"]["recurring"] = {
        "interval": "month", "interval_count": 6}
    return sub


def test_six_month_prices_resolve_to_the_same_sku(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NFL", "price_nfl_m")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NFL_6MO", "price_nfl_6")
    assert billing.price_id_for_sku("sport_nfl") == "price_nfl_m"
    assert billing.price_id_for_sku("sport_nfl", "6mo") == "price_nfl_6"
    # Both terms unlock the same slugs — the webhook must resolve either.
    assert billing.sku_for_price_id("price_nfl_6") == "sport_nfl"
    assert billing.sku_term_for_price_id("price_nfl_6") == ("sport_nfl", "6mo")
    assert billing.sku_term_for_price_id("price_nfl_m") == ("sport_nfl", "monthly")


def test_item_term_reads_the_billing_interval_not_the_env():
    assert billing._item_term({"price": {"id": "x"}}) == "monthly"
    assert billing._item_term(
        {"price": {"id": "x", "recurring": {"interval": "month", "interval_count": 6}}}
    ) == "6mo"


def test_monthly_to_six_month_same_sku_is_an_upgrade(monkeypatch):
    """John's ask: buying 6 months while already subscribed monthly prorates
    instead of stacking or being refused as a double-buy."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NFL", "price_nfl_m")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NFL_6MO", "price_nfl_6")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_nfl_m"]),
    ]))
    replaceable, blocked = billing._scan_changes("cus_1", "sport_nfl", "6mo")
    assert [(s["sku"], s["term"]) for s in replaceable] == [("sport_nfl", "monthly")]
    assert blocked == []


def test_term_policy_blocks_only_the_same_sku_downgrade(monkeypatch):
    """Same-SKU 6mo → monthly is a plain downgrade and stays blocked. A BIGGER
    package on monthly held against a 6-month plan is a real upgrade and now
    proceeds (2026-08-26): the Checkout flow cancels the old subscription with
    prorate=True after payment instead of swapping its price in place. This
    exact combination was the bug report — the old policy blocked it and the
    pricing page looked like it 'did nothing'."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF_6MO", "price_ncaaf_6")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _six_sub("sub_1", "active", "price_ncaaf_6"),
    ]))
    replaceable, blocked = billing._scan_changes("cus_1", "sport_ncaaf", "monthly")
    assert replaceable == [] and [b["sku"] for b in blocked] == ["sport_ncaaf"]
    # Cross-SKU upgrade on a lower term: replaceable now, not blocked.
    replaceable, blocked = billing._scan_changes("cus_1", "bundle_football", "monthly")
    assert [s["sku"] for s in replaceable] == ["sport_ncaaf"] and blocked == []
    replaceable, blocked = billing._scan_changes("cus_1", "bundle_football", "6mo")
    assert [s["sku"] for s in replaceable] == ["sport_ncaaf"] and blocked == []


def test_same_sku_term_downgrade_409s_say_how_to_reach_monthly(monkeypatch):
    """The only blocked change is 6-month X -> monthly X (_scan_changes). Both
    409 details used to be wrong for it: checkout told a 6-month holder to
    "choose the 6-month X instead" (the plan they already hold), and the
    preview said it "renews monthly automatically only if you cancel the
    6-month term first" (cancelling ends the plan at period end; nothing
    switches it to monthly). /pricing shows either detail verbatim."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF", "price_ncaaf_m")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF_6MO", "price_ncaaf_6")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _six_sub("sub_1", "active", "price_ncaaf_6"),
    ]))
    monkeypatch.setattr(ent, "get_entitlements",
                        lambda uid: {"slugs": ["ncaaf"], "packages": []})
    monkeypatch.setattr(ent, "get_customer",
                        lambda uid: {"stripe_customer_id": "cus_1"})
    monkeypatch.setattr(billing, "_get_or_create_customer", lambda user: "cus_1")
    user = {"uid": "u", "email": "a@b.c"}
    details = []
    for call in (lambda: billing.create_checkout_session(user, "sport_ncaaf"),
                 lambda: billing.plan_change_preview(user, "sport_ncaaf"),
                 lambda: billing.apply_plan_change(user, "sport_ncaaf")):
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == 409
        details.append(str(exc.value.detail))
    for detail in details:
        assert "NCAAF Package" in detail, detail
        assert ("To move to monthly, cancel it from your account and "
                "subscribe monthly once the paid term ends.") in detail, detail
        assert "choose the 6-month" not in detail, detail
        assert "renews monthly automatically" not in detail, detail


def test_overlapping_checkout_is_routed_to_the_upgrade_flow(monkeypatch):
    """Plain checkout of a package that supersedes a held one must refuse and
    point at the upgrade flow (which retires the old subscription), never
    quietly create a second, parallel-billing subscription."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NCAAF_6MO", "price_ncaaf_6")
    monkeypatch.setenv("STRIPE_PRICE_BUNDLE_FOOTBALL", "price_bundle_m")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _six_sub("sub_1", "active", "price_ncaaf_6"),
    ]))
    monkeypatch.setattr(ent, "get_entitlements", lambda uid: {"slugs": ["ncaaf"], "packages": []})
    monkeypatch.setattr(billing, "_get_or_create_customer", lambda user: "cus_1")
    with pytest.raises(HTTPException) as exc:
        billing.create_checkout_session({"uid": "u", "email": "a@b.c"}, "bundle_football")
    assert exc.value.status_code == 409
    assert "upgrade" in str(exc.value.detail).lower()


def test_apply_plan_change_creates_checkout_and_touches_nothing(monkeypatch):
    """The upgrade path (2026-08-26) must be a pure Checkout-session create:
    no Subscription.modify, no Subscription.cancel, no charge — one misclick
    used to be a real charge on the stored card. The session must carry every
    superseded subscription id in metadata (the webhook's cancel list) and
    must NOT accept promotion codes: a code redeemed on a cheap plan riding
    onto All-Access was a working exploit."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_CFL", "price_cfl_m")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_GOLF", "price_golf_m")
    monkeypatch.setenv("STRIPE_PRICE_ALL_ACCESS_6MO", "price_all_6")
    forbidden = []
    sessions = []
    subs = [
        _Sub("sub_cfl", "active", ["price_cfl_m"]),
        _Sub("sub_golf", "active", ["price_golf_m"]),
    ]
    fake = _fake_stripe(subs)
    fake.Subscription.cancel = lambda *a, **k: forbidden.append("cancel")
    fake.Subscription.modify = lambda *a, **k: forbidden.append("modify")
    fake.checkout = types.SimpleNamespace(Session=types.SimpleNamespace(
        create=lambda **kw: sessions.append(kw) or types.SimpleNamespace(
            url="https://checkout.stripe.com/session_x")))
    monkeypatch.setattr(billing, "_stripe", lambda: fake)
    monkeypatch.setattr(ent, "get_customer",
                        lambda uid: {"stripe_customer_id": "cus_1"})
    monkeypatch.setattr(ent, "get_entitlements",
                        lambda uid: {"slugs": ["cfl", "golf"], "packages": []})

    result = billing.apply_plan_change({"uid": "u", "email": "a@b.c"},
                                       "all_access", "6mo")

    assert forbidden == [], "upgrade start must not modify or cancel anything"
    assert result["url"] == "https://checkout.stripe.com/session_x"
    assert len(sessions) == 1
    kw = sessions[0]
    assert kw["allow_promotion_codes"] is False
    replaced = set(kw["metadata"]["upgrade_replaces"].split(","))
    assert replaced == {"sub_cfl", "sub_golf"}
    assert kw["subscription_data"]["metadata"]["sku"] == "all_access"


class _StripeError(Exception):
    """Stand-in for a stripe.StripeError: carries the API error `code`."""

    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


def _upgrade_webhook(monkeypatch, cancel, retrieve, replaces="sub_gone,sub_old"):
    """Wire a checkout.session.completed upgrade event through handle_webhook
    with the given Subscription.cancel/retrieve fakes. Returns the recorded
    (set_customer, recompute) calls."""
    calls = {"set_customer": [], "recompute": []}
    fake = types.SimpleNamespace(
        Subscription=types.SimpleNamespace(cancel=cancel, retrieve=retrieve),
        Webhook=types.SimpleNamespace(construct_event=lambda p, sig, sec: {
            "type": "checkout.session.completed",
            "data": {"object": {
                "id": "cs_1",
                "client_reference_id": "uid_1",
                "customer": "cus_1",
                "customer_details": {"email": "A@B.C"},
                "metadata": {"upgrade_replaces": replaces},
            }},
        }),
    )
    monkeypatch.setattr(billing, "_stripe", lambda: fake)
    monkeypatch.setattr(ent, "set_customer",
                        lambda *a, **k: calls["set_customer"].append(a))
    monkeypatch.setattr(billing, "_recompute",
                        lambda uid, cid: calls["recompute"].append((uid, cid)))
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    return calls


def test_webhook_retires_replaced_subs_after_paid_upgrade(monkeypatch):
    """checkout.session.completed with upgrade_replaces metadata must cancel
    each listed subscription prorate=True BEFORE recomputing entitlements, and
    an already-cancelled subscription (webhook redelivery) is success, not an
    abort — the remaining ids must still be processed."""
    cancels = []

    def cancel(sid, **kw):
        if sid == "sub_gone":
            raise _StripeError("This subscription is already canceled")
        cancels.append((sid, kw.get("prorate")))

    calls = _upgrade_webhook(monkeypatch, cancel,
                             retrieve=lambda sid: {"id": sid, "status": "canceled"})

    out = billing.handle_webhook(b"{}", "sig")

    assert out["received"] is True
    assert cancels == [("sub_old", True)], "surviving sub cancelled prorated"
    assert calls["recompute"] == [("uid_1", "cus_1")]


def test_webhook_treats_a_missing_replaced_sub_as_retired(monkeypatch):
    def missing(sid, **kw):
        raise _StripeError(f"No such subscription: '{sid}'", code="resource_missing")

    calls = _upgrade_webhook(monkeypatch, cancel=missing, retrieve=missing,
                             replaces="sub_gone")

    assert billing.handle_webhook(b"{}", "sig")["received"] is True
    assert calls["recompute"] == [("uid_1", "cus_1")]


@pytest.mark.parametrize("retrieve", [
    lambda sid: {"id": sid, "status": "active"},
    lambda sid: (_ for _ in ()).throw(_StripeError("Request rate limit exceeded",
                                                   code="rate_limit")),
], ids=["still-active", "status-unreadable"])
def test_webhook_fails_the_event_when_a_replaced_sub_may_still_bill(
        monkeypatch, caplog, retrieve):
    """A transient error on the cancel (connection, rate limit, API error)
    used to be logged at INFO as "assuming already retired" and answered 200,
    so Stripe never redelivered: the replaced plan kept billing next to the
    new one and got no proration credit. Now the event 500s after the other
    cancels and the entitlement write, so Stripe redelivers and the retry
    (idempotent: an already-cancelled sub reads as retired) finishes it."""
    cancels = []

    def cancel(sid, **kw):
        if sid == "sub_flaky":
            raise _StripeError("Connection aborted")
        cancels.append(sid)

    calls = _upgrade_webhook(monkeypatch, cancel, retrieve,
                             replaces="sub_flaky,sub_old")
    with caplog.at_level("ERROR", logger=billing.logger.name):
        with pytest.raises(HTTPException) as exc:
            billing.handle_webhook(b"{}", "sig")

    assert exc.value.status_code == 500
    assert "sub_flaky" in str(exc.value.detail)
    assert cancels == ["sub_old"], "the other replaced sub is still retired"
    # The new plan's access is written before the retry is requested.
    assert calls["recompute"] == [("uid_1", "cus_1")]
    assert len(calls["set_customer"]) == 1
    assert any(r.levelname == "ERROR" and "sub_flaky" in r.getMessage()
               for r in caplog.records), [r.getMessage() for r in caplog.records]


def test_recompute_stamps_the_term_on_each_package(monkeypatch):
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NFL_6MO", "price_nfl_6")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_GOLF", "price_golf_m")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _six_sub("sub_1", "active", "price_nfl_6"),
        _Sub("sub_2", "active", ["price_golf_m"]),
    ]))
    written = {}
    monkeypatch.setattr(
        ent, "write_entitlements",
        lambda uid, slugs, pkgs: written.update(slugs=sorted(set(slugs)), pkgs=pkgs))
    billing._recompute("uid1", "cus_1")
    assert written["slugs"] == ["golf", "nfl"]
    terms = {p["sku"]: p["term"] for p in written["pkgs"]}
    assert terms == {"sport_nfl": "6mo", "sport_golf": "monthly"}


def test_display_ladder_is_the_decided_2026_08_08_numbers(monkeypatch):
    """Sports $99.99/mo; bundle $149.99 (25% off the pair); All-Access $299.99
    (John, 2026-10-14: unchanged when NBA + NHL joined, so now half the
    six-sport sum of $599.94); every 6-month price is John's rounded-up 50% of
    six monthly cycles. Envs override display without touching the table."""
    assert ent.display_cents("sport_nfl") == 9999
    assert ent.display_cents("sport_nfl", "6mo") == 29999
    assert ent.display_cents("sport_nba") == 9999
    assert ent.display_cents("sport_nba", "6mo") == 29999
    assert ent.display_cents("sport_nhl") == 9999
    assert ent.display_cents("sport_nhl", "6mo") == 29999
    assert ent.display_cents("bundle_football") == 14999
    assert ent.display_cents("bundle_football", "6mo") == 44999
    assert ent.display_cents("all_access") == 29999
    assert ent.display_cents("all_access", "6mo") == 89999
    # All-Access's "Save 50%" chip (static/pricing.html) must stay honest
    # against the live sport ladder: 1 − 299.99 / (6 × 99.99) = 49.997%.
    sport_sum = sum(ent.display_cents(s) for s in ent.SKUS
                    if ent.SKUS[s]["kind"] == "sport")
    assert 0.499 <= 1 - ent.display_cents("all_access") / sport_sum <= 0.501
    # Every 6-month price is an honest "save 50%" claim (49.99%+ of 6×monthly).
    for sku in ent.SKUS:
        six, monthly = ent.display_cents(sku, "6mo"), ent.display_cents(sku)
        assert 0.499 <= 1 - six / (monthly * 6) <= 0.501
    monkeypatch.setenv("PRICE_DISPLAY_ALL_ACCESS", "19999")
    assert ent.display_cents("all_access") == 19999
    item = next(i for i in ent.catalog() if i["sku"] == "all_access")
    assert (item["monthly_cents"], item["six_month_cents"]) == (19999, 89999)


def test_catalog_carries_a_feature_list_for_every_sku():
    """E7 (2026-09-02): the /pricing free-vs-paid checklist. Additive fields
    only — league lock cards read this payload. The free lists mirror each
    public shell's tab ladder ("Free" tags); bundle/All-Access summarise
    instead of repeating, so their free list is empty by design."""
    items = {i["sku"]: i for i in ent.catalog()}
    for sku, item in items.items():
        assert isinstance(item["free_features"], list), sku
        assert isinstance(item["paid_features"], list), sku
        assert item["paid_features"], f"{sku} must say what it unlocks"
    # Free tiers as shipped on the league public shells today.
    assert items["sport_cfl"]["free_features"] == ["Power rankings"]
    assert items["sport_ncaaf"]["free_features"] == ["Power rankings"]
    assert "Mock-draft consensus board" in items["sport_nfl"]["free_features"]
    assert items["sport_golf"]["free_features"] == [
        "Tournament preview", "Course analysis", "Player trends"]
    # NBA/NHL shells tag Margins & Totals "Free" too, but it renders an
    # in-development stub, so it is not advertised (integrator's call, 2026-10-14,
    # under John's go on the sale; add it when the keynumbers module ships).
    assert items["sport_nba"]["free_features"] == ["Power rankings"]
    assert items["sport_nhl"]["free_features"] == ["Power rankings"]
    # The NBA shell's sixth Subscribers tab, Late Game (live since 2026-11-03),
    # was missing from the paid list until 2026-11-27. Public copy: never "hack".
    nba_paid = items["sport_nba"]["paid_features"]
    assert len(nba_paid) == 5
    assert any(f.startswith("Late Game") for f in nba_paid)
    assert not any("hack" in f.lower() for f in nba_paid)
    assert items["bundle_football"]["free_features"] == []
    assert items["all_access"]["free_features"] == []


def test_recompute_resolves_the_new_sport_skus(monkeypatch):
    """The webhook resolves sport_nba / sport_nhl price ids by SKU name from
    the four STRIPE_PRICE_SPORT_NBA* / _NHL* envs (2026-10-14) — no billing.py
    change, so this pins that the generic path really covers them."""
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NBA", "price_nba_m")
    monkeypatch.setenv("STRIPE_PRICE_SPORT_NHL_6MO", "price_nhl_6")
    monkeypatch.setattr(billing, "_stripe", lambda: _fake_stripe([
        _Sub("sub_1", "active", ["price_nba_m"]),
        _six_sub("sub_2", "active", "price_nhl_6"),
    ]))
    written = {}
    monkeypatch.setattr(
        ent, "write_entitlements",
        lambda uid, slugs, pkgs: written.update(slugs=sorted(set(slugs)), pkgs=pkgs))
    billing._recompute("uid1", "cus_1")
    assert written["slugs"] == ["nba", "nhl"]
    terms = {p["sku"]: p["term"] for p in written["pkgs"]}
    assert terms == {"sport_nba": "monthly", "sport_nhl": "6mo"}


def test_sellable_sports_agree_with_skus_prices_and_status():
    """SELLABLE_SPORTS, the sport SKUs, LAUNCH_PRICE_CENTS and LEAGUE_STATUS
    are four hand-maintained tables that nothing in the app cross-checked
    (nothing reads SELLABLE_SPORTS at runtime). A sport sold without a price
    row 500s at checkout; one sold while marked coming-soon ships a Live
    package behind a Coming Soon homepage card."""
    sport_skus = {sku: spec["slugs"][0] for sku, spec in ent.SKUS.items()
                  if spec["kind"] == "sport"}
    assert sorted(sport_skus.values()) == sorted(ent.SELLABLE_SPORTS)
    for sku in ent.SKUS:
        for term in ("monthly", "6mo"):
            assert (sku, term) in ent.LAUNCH_PRICE_CENTS, (sku, term)
    for slug in ent.SELLABLE_SPORTS:
        assert ent.LEAGUE_STATUS[slug] == "live", f"{slug} is sold but marked coming-soon"
    assert set(ent.SELLABLE_SPORTS) <= set(ent.SPORT_SLUGS)
