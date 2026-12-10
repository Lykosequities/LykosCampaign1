import os

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ.update(APP_PASSWORD="test-password", SESSION_SECRET="test-secret")

from app.attio import AttioClient  # noqa: E402
from app.db import make_session_factory  # noqa: E402
from app.main import create_app  # noqa: E402


def rid(x):
    return {"record_id": x}


def opts(*titles):
    return [{"option": {"title": t}} for t in titles]


def person(pid, company, name, emails, title="", last=None, dnc=False):
    return {"id": rid(pid), "values": {
        "name": [{"full_name": name, "first_name": name.split()[0]}],
        "email_addresses": [{"email_address": e} for e in emails],
        "job_title": [{"value": title}] if title else [],
        "company": [{"target_record_id": company}] if company else [],
        "last_email_interaction": [{"interaction_type": "email", "interacted_at": last}] if last else [],
        "do_not_contact": [{"value": True}] if dnc else [],
    }}


COMPANIES = [
    {"id": rid("c1"), "values": {"name": [{"value": "Alpha Capital"}], "domains": [{"domain": "alpha.com"}],
        "asset_type": opts("Multifamily", "BTR"), "target_location": opts("Sunbelt"),
        "check_size_min": [{"value": 10}], "check_size_max": [{"value": 50}], "lp_equity": [{"value": True}]}},
    {"id": rid("c2"), "values": {"name": [{"value": "Beta Partners"}], "domains": [{"domain": "beta.com"}],
        "asset_type": opts("Office"), "check_size_min": [{"value": 40}], "pref_mezz": [{"value": True}],
        "lp_equity": [{"value": False}]}},
    {"id": rid("c3"), "values": {"name": [{"value": "Gamma Blocked"}], "do_not_contact": [{"value": True}]}},
    {"id": rid("c4"), "values": {"name": [{"value": "Delta Empty"}]}},
]
PEOPLE = [
    person("p1", "c1", "Ann Old", ["ann@alpha.com"], "Director", "2025-01-05T10:00:00.000Z"),
    person("p2", "c1", "Bob Recent", ["bob@gmail.com", "bob@alpha.com"], "VP", "2026-11-01T10:00:00.000Z"),
    person("p3", "c1", "Cat Blocked", ["cat@alpha.com"], "Analyst", "2026-12-01T10:00:00.000Z", dnc=True),
    person("p4", "c2", "Dan Cold", ["dan@beta.com"]),
    person("p5", "c4", "Eve NoEmail", []),
]


def handler(request: httpx.Request) -> httpx.Response:
    data = COMPANIES if "/companies/" in request.url.path else PEOPLE
    return httpx.Response(200, json={"data": data})


@pytest.fixture
def factory(tmp_path):
    return make_session_factory(f"sqlite:///{tmp_path}/t.db")


@pytest.fixture
def attio_client():
    return AttioClient("k", transport=httpx.MockTransport(handler))


@pytest.fixture
def client(factory, attio_client):
    c = TestClient(create_app(factory, attio_client), follow_redirects=False)
    assert c.post("/login", data={"password": "test-password"}).status_code == 303
    return c
