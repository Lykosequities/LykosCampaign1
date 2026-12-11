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
    person("p6", "c1", "Gil Counsel", ["gil@alpha.com"], "General Counsel"),
    person("p7", "c1", "Ivy Junior", ["ivy@alpha.com"], "Investment Analyst"),
]


ATTIO_WRITES = []  # (path, values) for every PATCH the app sends


def handler(request: httpx.Request) -> httpx.Response:
    import json
    path = request.url.path
    if request.method == "PUT":  # a new person from Apollo
        ATTIO_WRITES.append((path, json.loads(request.content)["data"]["values"]))
        return httpx.Response(200, json={"data": {"id": {"record_id": "new-person"}}})
    if request.method == "PATCH":
        ATTIO_WRITES.append((path, json.loads(request.content)["data"]["values"]))
        return httpx.Response(200, json={"data": {}})
    if request.method == "GET":  # one record, read just before a write
        return httpx.Response(200, json={"data": {"values": {"deal_history": [{"value": "Jan 2026, Old Deal: Passed."}]}}})
    data = COMPANIES if "/companies/" in path else PEOPLE
    return httpx.Response(200, json={"data": data})


class FakeLLM:
    def __init__(self):
        self.calls = []

    def brief(self, materials):
        self.calls.append(("brief", materials))
        return "BRIEF: multifamily in Metairie"

    def rank(self, brief, companies):
        self.calls.append(("rank", companies))
        table = {"c1": ("strong", 90, "Multifamily LP equity in range."), "c2": ("unlikely", 10, "Office only."),
                 "c4": ("possible", 50, "No criteria on file.")}
        return [dict(id=c["id"], tier=table[c["id"]][0], score=table[c["id"]][1], reason=table[c["id"]][2])
                for c in companies if c["id"] in table] + [dict(id="made-up", tier="strong", score=99, reason="x")]

    def sort_reply(self, brief, deal_name, firm, thread):
        self.calls.append(("reply", firm))
        if "unsubscribe me" in thread:
            return {"label": "opt_out", "feedback": "Asked not to be contacted."}
        if "talk to Sam" in thread:  # checked first: like Claude, the fake goes by the latest message
            return {"label": "referral", "feedback": "Referred to a colleague.", "referral_name": "Sam Lee",
                    "referral_email": "sam@alpha.com"}
        if "out of office" in thread:
            return {"label": "out_of_office", "feedback": "", "return_date": "2026-12-28"}
        if "send the package" in thread:
            return {"label": "interested", "feedback": "Asked for the package."}
        if "pass" in thread:
            return {"label": "pass", "feedback": "Not doing ground-up this year."}
        return {"label": "out_of_office", "feedback": ""}


class FakeGmail:
    """A pretend mailbox. Sent mail lands in `outbox`; `reply` adds an inbound message to a thread."""
    ME = "Henry <henry@lykosequities.com>"

    def __init__(self):
        self.threads, self.sent, self.outbox, self.fail = {}, [], [], None

    def address(self):
        return "henry@lykosequities.com"

    def search_threads(self, query, limit=50):
        return [tid for tid, t in self.threads.items() if any(term in query for term in t.get("match", []))]

    def thread(self, tid):
        t = self.threads[tid]
        msgs = t.get("msgs") or [dict(id=t["key"], sender=t["sender"], to="", date="", body=t["text"])]
        return dict(subject=t["subject"], last_key=msgs[-1]["id"], messages=msgs,
                    text="\n".join(m["body"] for m in msgs))

    def send_message(self, to, subject, body, thread_id=None, reply_to=None):
        if self.fail:
            raise self.fail
        n = len(self.outbox) + 1
        tid = thread_id or f"T{n}"
        self.outbox.append(dict(to=to, subject=subject, body=body, thread_id=tid, reply_to=reply_to))
        t = self.threads.setdefault(tid, dict(subject=subject, msgs=[]))
        t["msgs"].append(dict(id=f"m{n}", sender=self.ME, to=to, date="", body=body))
        return dict(id=f"m{n}", thread_id=tid, rfc_id=f"<rfc{n}@mail>")

    def reply(self, tid, sender, body):
        msgs = self.threads[tid]["msgs"]
        msgs.append(dict(id=f"in{len(msgs)}-{tid}", sender=sender, to="", date="", body=body))

    def send(self, to, subject, body):
        self.sent.append((to, subject, body))


class FakeApollo:
    def __init__(self):
        self.people, self.revealed = [], []

    def search(self, domain):
        return [dict(id=p["id"], first_name=p["first_name"], title=p["title"]) for p in self.people]

    def reveal(self, person_id):
        self.revealed.append(person_id)
        p = next(p for p in self.people if p["id"] == person_id)
        return dict(name=p["name"], first_name=p["first_name"], last_name=p["name"].split()[-1], title=p["title"],
                    email=p["email"], verified=p.get("verified", True)) if p.get("email") else None


class FakeGranola:
    def note(self, link, note_id=None, hints=None):
        self.seen = (note_id, hints)
        return "Sponsor intro call", "Meeting: Sponsor intro call\nSummary: 148 units, $12MM LP equity.", "not_1d3tmYTlCICgjy"


@pytest.fixture
def fakes():
    ATTIO_WRITES.clear()
    return dict(llm=FakeLLM(), gmail=FakeGmail(), granola=FakeGranola(), apollo=FakeApollo())


@pytest.fixture
def factory(tmp_path):
    return make_session_factory(f"sqlite:///{tmp_path}/t.db")


@pytest.fixture
def attio_client():
    return AttioClient("k", transport=httpx.MockTransport(handler))


@pytest.fixture
def services(fakes):
    from app.services import Services
    return Services(gmail=lambda s: fakes["gmail"], granola=lambda: fakes["granola"], llm=lambda: fakes["llm"],
                    apollo=lambda: fakes["apollo"], background=False)


@pytest.fixture
def client(factory, attio_client, services):
    c = TestClient(create_app(factory, attio_client, services), follow_redirects=False)
    assert c.post("/login", data={"password": "test-password"}).status_code == 303
    return c
