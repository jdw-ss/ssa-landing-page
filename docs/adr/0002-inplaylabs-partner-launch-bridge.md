# ADR-0002: inplayLABS partner-launch bridge

- **Status**: Accepted (built 2026-08-25; dormant until partner config lands)
  **[Amended 2026-09-29]** No longer dormant. The bridge was **ARMED on both
  lanes on 2026-08-26** (Cloud Run revision 00028): the prod and test
  issuer/JWKS pairs, `IPL_TOOL_MAP` and `IPL_SWEEP_TOKEN` are set, and the
  daily `ipl-entitlement-sweep` Cloud Scheduler job runs. See SESSION_LOG
  2026-08-26 "inplayLABS bridge ARMED"; the exact strings are in
  `docs/INPLAYLABS_ONBOARDING.md`.
  **[Amended 2026-11-30]** The sweep no longer uses `IPL_SWEEP_TOKEN`: see
  decision 4's amendment (built on branch `backlog-2026-11-30`; deployed
  2026-12-01 in Cloud Run revision `ssa-landing-00048-v4g`, which moved the
  scheduler job to OIDC in the same run).
  **[Amended 2026-12-03]** Decision 10: the launch no longer sets the
  session. It 303s through `GET /partner/inplaylabs/resume`, which keeps the
  browser's own SSA session when that session already covers the launched
  sport and sets the partner session otherwise; /signin and /pricing explain
  the way back (John: "Yes, add the hop", "Apex pages only"). Deployed
  2026-12-03 in Cloud Run revision `ssa-landing-00049-gsf` (John: "Yes, deploy it").
- **Project**: `ssa-landing-page` — the bridge lives ONLY on the apex hub
- **Driver**: jdw; decisions recorded 2026-08-25

## Context

inplayLABS sells access to externally hosted "Data Tools". A member buys an
SSA tool inside their platform, clicks Launch, and must arrive on our league
site already signed in and entitled. Their onboarding contract mandates a
server-side token bridge: a short-lived signed assertion POSTed to our launch
URL; we verify, create our own session, and redirect. They never receive SSA
credentials; we never receive theirs.

SSA already has the primitives: a parent-domain Firebase `__session` cookie
minted only by this hub, Firestore `entitlements/{uid}` read server-side by
every league gate (60s cache), and custom tokens signable for arbitrary uids.
The design question was how to graft a second acquisition channel on without
touching six league repos or the Stripe machinery.

## Decisions

1. **Per-sport tools** (John): `ssa-nfl-model` → slug `nfl`, etc. One
   tool_id per sport, mapped in `IPL_TOOL_MAP` env. Matches SSA's own
   packaging and their "precise entitlement code" rule.

2. **Synthetic uid namespace `ipl_<sha256(sub)[:24]>`** — the single
   load-bearing safety property. The Stripe webhook's `_recompute` does a
   FULL OVERWRITE of `entitlements/{uid}` from Stripe state; partner uids
   never enter Stripe checkout, so the two writers can never touch the same
   doc. The standing "only the Stripe webhook writes entitlements" ruling
   gains exactly one carve-out, enforced at runtime: `partner.grant()`
   refuses any uid outside `ipl_`/`ipltest_`.

   > **[Amended 2026-09-29]** "Partner uids never enter Stripe checkout" is
   > an expectation. No code enforces it. The `grant()` guard works in one
   > direction only: it keeps the partner writer off customer docs, but
   > nothing on the checkout path refuses an `ipl_*`/`ipltest_*` session.
   > `/api/billing/checkout` requires only a session user,
   > `create_checkout_session` has no uid-prefix check, and /pricing shows a
   > signed-in partner member Subscribe buttons. If a partner member buys,
   > the webhook's full-overwrite `_recompute` rewrites their doc and drops
   > `grants`, `source` and `expires_at`. The next launch's `grant()`
   > `set()` then drops the Stripe slugs. The fix is an open issue for John
   > to decide. See ADR-0001 Amendment item 2 and the caveat on the
   > partner-writer gotcha in `CLAUDE.md`.

   > **[Amended 2026-09-29, later the same day] Decision 2 is now enforced
   > in code** (commit `21c791d` and its review-fix follow-up; live since
   > the 2026-09-29 deploy, `ssa-landing-00043-sr2`).
   > John decided to block partner members from Stripe. The prefix
   > literals and the one predicate, `is_partner_uid`, live in
   > `api/partner_uid.py`. `grant()` uses it for its existing guard, and
   > `api/billing.py::_refuse_partner` uses it to 403 a partner session
   > (the detail names inplayLABS) before any Stripe or Firestore call on
   > every billing path that could create or change Stripe objects:
   > checkout, change-preview, change (upgrade), the Customer Portal, and
   > `_get_or_create_customer` as the backstop. The catalog stays readable
   > and gains additive `partner_member` and `partner_skus` fields, so
   > /pricing replaces its purchase controls with an inplayLABS note and
   > each card says whether inplayLABS sells it (one tool per sport per
   > decision 1, so never Golf, the Football Bundle or All-Access). That UI
   > change is cosmetic. The webhook is deliberately NOT gated: a Stripe
   > event that resolves to a partner uid should only be a purchase made
   > before the deploy, a Checkout session opened before it and completed
   > within Stripe's 24h session lifetime, or a bypass such as a
   > subscription created in the Stripe Dashboard. It still recomputes, so
   > the doc keeps tracking Stripe (a cancellation still revokes), and logs a
   > WARNING naming the uid, for manual reconciliation. Pinned by
   > `tests/test_partner_billing_guard.py`.

   > **[Amended 2026-09-29, live check]** A read-only check of Firestore
   > `ssa-auth-71d16` found no partner purchase as of 2026-09-29 (checked before the guard's deploy). No partner uid has a Stripe
   > customer mapping (`customers/{uid}.stripe_customer_id`, written before
   > any Checkout session is created), so no partner account has reached
   > checkout. The 11
   > partner `entitlements` docs are all in partner shape (`source:
   > inplaylabs` plus `grants`), none overwritten by the webhook, and the one
   > partner `customers/{uid}` doc holds only the ToS stamp. Stripe itself
   > was not queried; the at-deploy sweep in `CLAUDE.md` (the partner-writer
   > gotcha) still covers anything opened before the deploy.

3. **Opaque-only** (John): no email requested from the partner. The signed
   `sub` is the account key; the raw value never appears in uids or logs
   (hashed). Known cosmetic cost: the shared account widget keys on email,
   so partner members see "Sign in" in the header while every paid tab
   unlocks correctly (league data gating is pure server-side cookie).

4. **7-day launch window** (John): each launch writes `expires_at = now+7d`
   on the entitlement AND mints the session cookie with a 7-day TTL (not the
   14-day customer default). The partner checks their own entitlement before
   signing an assertion, so a cancelled member is denied at next launch;
   between launches the coast is bounded by the window. A Cloud Scheduler
   sweep (`POST /partner/inplaylabs/sweep`, shared-secret header) prunes
   lapsed docs so server-side access dies even without a next launch —
   league gates notice within their 60s cache.

   > **[Amended 2026-11-30] The sweep authenticates with Cloud Scheduler OIDC,
   > not a shared secret** (John: "Move sweep to OIDC first"; built on branch
   > `backlog-2026-11-30`, deployed 2026-12-01 in `ssa-landing-00048-v4g`). The secret rode in a plaintext
   > `x-ipl-sweep-token` header on the `ipl-entitlement-sweep` job, and Cloud
   > Scheduler has no per-job IAM: `roles/cloudscheduler.viewer` on
   > `golf-data-projects` shows every job's headers, and the pipeline auditor's
   > C13 needs exactly that role (ssa-pipeline-audit ADR-0008). Now the job
   > sends a Google-signed OIDC ID token minted as
   > `ipl-sweep-invoker@golf-data-projects.iam.gserviceaccount.com`, an account
   > with no role, for the audience
   > `https://sportsbookscienceanalytics.com/partner/inplaylabs/sweep`, and
   > `partner.verify_sweep_caller` accepts only that: google-auth's
   > `verify_oauth2_token` (signature against Google's OAuth2 certs, exp/iat,
   > audience, issuer) and then its own checks of issuer (`accounts.google.com`
   > or `https://accounts.google.com`), audience (`IPL_SWEEP_AUDIENCE`), email
   > (`IPL_SWEEP_INVOKER`) and `email_verified` (the boolean `true`). Anything
   > else is 401 or 403 and never sweeps; either env var unset is 404. Nothing
   > secret lives in the scheduler, so the viewer role shows nothing that can
   > call the route. `./deploy.sh` creates the account if missing (no grant),
   > sets both env vars and removes the `IPL_SWEEP_TOKEN` binding in the same
   > deploy, moves the job to OIDC with `--clear-headers`, and fails if the
   > header is still there afterwards. The Secret Manager secret
   > `ipl-sweep-token` was deleted 2026-12-02 (John: "Delete the token if it's
   > not needed"); the first scheduled OIDC run, 2026-12-02 09:20Z, answered
   > 200. Rejected: a longer or
   > rotated secret (still readable by every viewer), and IAM-gating the route
   > at Cloud Run (the service is public; the apex serves customers).

5. **Replay**: `jti` burned via Firestore transactional create in
   `partner_jti` (doc id = sha256(jti)); losers of the race get the generic
   403. Assertion lifetime is additionally capped at 300s regardless of
   claimed exp.

6. **Session mint path**: `create_session_cookie` requires an ID token, so
   the bridge goes custom token → identitytoolkit `signInWithCustomToken`
   (server-side, `FIREBASE_API_KEY`) → ID token → session cookie. First
   launch auto-creates the Firebase user — that IS provisioning. The launch
   response also sets `ssa_auth=1`: auth.js treats a stored `0` (a previous
   family-wide sign-out on this browser) as a veto on session recovery,
   which would otherwise leave a freshly launched member header-signed-out.

   > **[Amended 2026-12-03]** The mint and `ssa_auth=1` moved from the launch
   > POST to the resume GET (decision 10). The GET skips the mint when the
   > browser's own member session already covers the sport, and sets
   > `ssa_auth=1` either way.

7. **No league-repo changes.** Rejected alternative: expiry enforcement in
   the six vendored `entitlements.py` gates. The sweep achieves the same
   revocation bound with zero synced-file burden.

8. **Destinations are our config.** `IPL_TOOL_MAP` carries the redirect
   target per tool; nothing in the request chooses a URL (no open redirect).

9. **Entitlements accumulate PER SLUG, with per-slug expiry** (2026-08-26).
   One assertion names one `tool_id`, so a member who bought two tools
   launches them separately. `grant()` originally wrote
   `{"slugs": [slug]}` with a plain Firestore `set()`, which meant the
   second launch silently revoked the first sport — invisible while every
   member owned exactly one tool. `grants` is now the authority
   (`{slug: {tool_id, expires_at, updated_at}}`) and `slugs` is the
   flattened view the league gates already read, rebuilt from the unexpired
   entries. Each launch refreshes ONLY its own sport's window, so the
   7-day revocation bound still holds per sport rather than being extended
   by an unrelated launch. The sweep prunes lapsed SLUGS and deletes the
   document only once nothing is left running.

10. **A launch keeps the member's own SSA session when it already covers the
    sport, and never replaces it** (2026-12-03, John: "Yes, add the hop" and
    "Apex pages only"; deployed 2026-12-03 in `ssa-landing-00049-gsf`).

    *The problem.* The launch set the partner uid's `__session` on the
    parent domain, with the same name, domain and path as a member's own
    Google session, so it replaced that session. The launch is a cross-site
    form POST from inplayLABS' Data Tools page, and a SameSite=Lax cookie
    never rides a cross-site POST, so the launch could not even see the
    member's session. A paying member who also bought the tool on inplayLABS
    was silently switched to the partner uid for the 7-day window. John's
    own All-Access account was switched by the production NCAAF launch at
    2026-12-02 20:24Z. Every page's `auth.js` then exchanged the partner
    cookie, and the header showed the inert "inplayLABS Member" chip, with
    no way back but a Google sign-in nothing pointed to.

    *The hop.* `POST /launch` (and `/launch-test`) still verifies the
    assertion, burns the jti and writes the grant. It then issues a one-time
    resume ticket and answers 303 to `/partner/inplaylabs/resume`, setting
    no session. The ticket is 32 random bytes in a
    `__Host-inplaylabs-resume` cookie (Secure, HttpOnly, SameSite=Lax,
    Path=/, no Domain, 120 s); the URL carries nothing. Firestore keeps
    `partner_resume/{sha256(ticket)}` with the partner uid, tool, slug,
    dest, window, a hash of the jti and an `expire_at` 120 s out; the sweep
    prunes lapsed ones. `GET /resume` redeems the ticket in a transaction
    that reads and deletes it, so it works once; a missing, unknown, used
    or expired ticket gets the launch's generic 403. Then:
    - if the browser's `__session` verifies as a customer uid (never a
      partner uid) whose `entitlements` hold the launched slug or `all`,
      it keeps that session and mints nothing (`ipl resume: kept member
      session uid=…`);
    - otherwise (no session, an expired or forged one, a member whose plan
      lacks the sport, another partner's session, or a failed entitlement
      read) it mints the partner session as before (`ipl resume: partner
      session set uid=…`).

    Both branches set `ssa_auth=1`, clear the ticket cookie and 303 to the
    tool. Coverage is the league gates' rule (`sport in slugs or "all" in
    slugs`), without their `ADMIN_EMAILS` bypass, which the hub does not
    have. `canonicalize_www` lets `/partner/` through, so a launch that
    reaches the hub on www resumes on www, where its host-only ticket is.
    In production none does: the front door 301s every www path and method
    to the apex before the hub (measured 2026-12-03). HEAD on the resume route
    is 405 like every `/partner` route, so it never redeems a ticket.

    *Measured* (Chromium, 2026-12-03, a cross-site form POST from a local
    stand-in): the POST carried no cookie; the 303'd GET carried the
    member's cookies and the Lax ticket set on the 303; the clears on the
    GET's answer took. A real-browser preview of the worktree app (Firebase,
    Firestore and the partner JWKS faked) kept an All-Access member's
    session on an NFL launch and set the partner session for an NBA-only
    member.

    *The way back* (apex pages only). For a browser on a partner session,
    /signin shows a note above the Google button: continuing switches the
    browser to the member's own SSA account and ends the inplayLABS session
    there, and a launch from inplayLABS brings it back. /pricing's partner
    note links to /signin with the same cost. The header chip stays inert,
    and no league repo changes.

    *Rejected*: a chip menu with a sign-in item across the fleet (nine repos
    redeploy the vendored `account.js`, and a one-click Google sign-in on
    every page reopens the trap the inert chip closed); a stateless pending
    cookie carrying the minted 7-day session (a bearer credential for the
    whole window that nothing can revoke, where the ticket is one-use and
    lives 120 s); the ticket in the resume URL (request logs and browser
    history keep URLs); reading the member's session on the POST (Lax
    cookies never ride it).

    *Residuals*: only Chromium was measured (Safari and Firefox follow the
    same Lax rule). A member whose plan lacks the launched sport is still
    switched to the partner session, by design: the launch must land them
    entitled to the tool, and the notes are their way back. The hub does
    not see the league `ADMIN_EMAILS` bypass (John's entitlements hold
    `all`, so he is kept). The partner grant is still written at launch
    when the member's session is kept; it is the partner uid's own doc,
    used by any browser that launches without a member session, and the
    sweep prunes it. A refused resume shows the bare JSON detail, like a
    refused launch. inplayLABS now sees a 303 to `/partner/inplaylabs/resume`
    rather than to the tool; the status codes are unchanged and they need
    no change. Pinned by `tests/test_partner_resume.py`.

## Open items

- **ToS**: partner members never click SSA's clickwrap; their contract is
  with inplayLABS. Whether the partnership agreement needs SSA terms flowed
  through their checkout is a legal question for the deal, not code. We do
  NOT stamp `tos_accepted` for `ipl_` uids.
- **Revocation webhook**: if inplayLABS offers signed cancellation webhooks,
  add an endpoint to delete the entitlement immediately instead of coasting
  to `expires_at`. The sweep remains as backstop either way.
- ~~Header identity polish~~ **DONE 2026-08-26**: `account.js` renders an
  inert "inplayLABS Member" chip for `ipl_`/`ipltest_` uids instead of
  "Sign in" — which was more than cosmetic: the sign-in link would have
  Google-authed a partner member into a fresh entitlement-less account,
  replacing their partner session. Synced to all 8 vendored copies;
  prefix consistency pinned by `tests/test_partner_launch.py`.
  **[Amended 2026-12-03]** The chip stays inert. The reverse trap, a launch
  replacing a member's own session, is decision 10; the way back from a
  partner session is explained on /signin and /pricing only (John: "Apex
  pages only").

## Rejected

- Sharing the Supabase-side handoff, iframes, email/uid-in-query-string:
  prohibited by their contract and ours.
- Custom-claims entitlements: already rejected in ADR-0001 (frozen for the
  cookie's life); doubly wrong for a 7-day-window design.
- Merging partner members with direct SSA Google accounts (email linking):
  reintroduces the recompute clobber and PII for no v1 benefit.
