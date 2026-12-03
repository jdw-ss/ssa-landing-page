"""Suite-wide guard: no test may construct a real Firestore client.

Added 2026-12-03 with the inplayLABS resume hop, which put a new Firestore
write (api/partner.py ``issue_resume_ticket``) on the launch route that the
route-level tests drive. A fixture that forgets to stub it would otherwise
build ``google.cloud.firestore.Client`` against the real ``ssa-auth-71d16``
project with this machine's ADC. The per-module socket tripwires
(test_head_requests.py, test_header_chrome.py, test_partner_resume.py) do not
cover that: Firestore talks gRPC, whose C core opens its own sockets.

Fails closed: constructing the client raises, and the test fails at teardown
even when the code under test swallows the raise (``/api/billing/catalog``
does, so /pricing renders through a Firestore outage).
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def no_real_firestore(monkeypatch):
    from google.cloud import firestore

    trips = []

    def _refuse(*args, **kwargs):
        trips.append(kwargs.get("project") or args[:1])
        raise RuntimeError("tests must not construct a real Firestore client")

    monkeypatch.setattr(firestore, "Client", _refuse)
    yield
    assert not trips, f"a test reached for real Firestore: {trips}"
