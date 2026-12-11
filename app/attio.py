"""Reads companies and people from Attio and copies them into the app's database.

Attio holds contacts only. The app never writes deal or campaign data back to it.
"""
from datetime import datetime

import httpx
from sqlalchemy.orm import Session

from .models import Company, Person, SyncLog

API = "https://api.attio.com/v2"
PAGE = 500


class AttioClient:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=API,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=60,
            transport=transport,
        )

    def all_records(self, object_slug: str) -> list[dict]:
        out, offset = [], 0
        while True:
            r = self._http.post(
                f"/objects/{object_slug}/records/query", json={"limit": PAGE, "offset": offset}
            )
            r.raise_for_status()
            batch = r.json().get("data", [])
            out.extend(batch)
            if len(batch) < PAGE:
                return out
            offset += PAGE

    def get_record(self, object_slug: str, record_id: str) -> dict:
        r = self._http.get(f"/objects/{object_slug}/records/{record_id}")
        r.raise_for_status()
        return r.json().get("data", {})

    def assert_person(self, values: dict) -> str:
        """Create a person, or update the one already holding that email. Returns the record id."""
        r = self._http.put("/objects/people/records", params={"matching_attribute": "email_addresses"},
                           json={"data": {"values": values}})
        r.raise_for_status()
        return r.json()["data"]["id"]["record_id"]

    def update_record(self, object_slug: str, record_id: str, values: dict) -> None:
        r = self._http.patch(f"/objects/{object_slug}/records/{record_id}", json={"data": {"values": values}})
        r.raise_for_status()


# --- reading Attio's value shapes -------------------------------------------------

def _vals(record: dict, slug: str) -> list[dict]:
    return record.get("values", {}).get(slug) or []


def _first(record: dict, slug: str, key: str = "value"):
    v = _vals(record, slug)
    return v[0].get(key) if v else None


def _options(record: dict, slug: str) -> list[str]:
    return [v["option"]["title"] for v in _vals(record, slug) if v.get("option")]


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_company(rec: dict) -> dict:
    return dict(
        id=rec["id"]["record_id"],
        name=_first(rec, "name") or "",
        domains=[v["domain"] for v in _vals(rec, "domains") if v.get("domain")],
        asset_types=_options(rec, "asset_type"),
        capital_strategies=_options(rec, "capital_strategy"),
        target_locations=_options(rec, "target_location"),
        markets=_options(rec, "market"),
        check_min=_first(rec, "check_size_min"),
        check_max=_first(rec, "check_size_max"),
        lp_equity=_first(rec, "lp_equity"),
        pref_mezz=_first(rec, "pref_mezz"),
        ground_up=_first(rec, "ground_up"),
        existing_asset=_first(rec, "existing_asset"),
        do_not_contact=bool(_first(rec, "do_not_contact")),
        description=_first(rec, "description") or "",
        raw_notes=_first(rec, "notes_2") or "",
        ai_summary=_first(rec, "ai_summary") or "",
        deal_history=_first(rec, "deal_history") or "",
    )


def parse_person(rec: dict) -> dict:
    name = _vals(rec, "name")
    return dict(
        id=rec["id"]["record_id"],
        company_id=_first(rec, "company", "target_record_id"),
        name=(name[0].get("full_name") or "") if name else "",
        first_name=(name[0].get("first_name") or "") if name else "",
        emails=[v["email_address"] for v in _vals(rec, "email_addresses") if v.get("email_address")],
        phones=[v["phone_number"] for v in _vals(rec, "phone_numbers") if v.get("phone_number")],
        job_title=_first(rec, "job_title") or "",
        seniority_tier=(_options(rec, "seniority_tier") or [""])[0],
        function=(_options(rec, "function") or [""])[0],
        contact_source=(_options(rec, "contact_source") or [""])[0],
        last_email_at=_when(_first(rec, "last_email_interaction", "interacted_at")),
        do_not_contact=bool(_first(rec, "do_not_contact")),
    )


def sync(db: Session, client: AttioClient) -> tuple[int, int]:
    """Refresh the app's copy of Attio. Keeps the app-owned `no_escalate` toggle untouched."""
    companies = [parse_company(r) for r in client.all_records("companies")]
    people = [parse_person(r) for r in client.all_records("people")]
    known = {c["id"] for c in companies}
    for c in companies:
        row = db.get(Company, c["id"]) or Company(id=c["id"])
        for k, v in c.items():
            setattr(row, k, v)
        db.add(row)
    db.flush()
    for p in people:
        if p["company_id"] not in known:
            p["company_id"] = None
        row = db.get(Person, p["id"]) or Person(id=p["id"])
        for k, v in p.items():
            setattr(row, k, v)
        db.add(row)
    db.add(SyncLog(companies=len(companies), people=len(people)))
    db.commit()
    return len(companies), len(people)
