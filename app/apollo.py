"""Finds people at a firm in Apollo and reveals a work email for the one chosen."""
import httpx

API = "https://api.apollo.io/api/v1"


class Apollo:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=API, timeout=60, transport=transport, headers={
            "X-Api-Key": api_key, "Content-Type": "application/json", "Cache-Control": "no-cache"})

    def search(self, domain: str) -> list[dict]:
        """People at a company, without emails. Costs no credits."""
        r = self._http.post("/mixed_people/api_search", json={"q_organization_domains_list": [domain], "per_page": 100})
        r.raise_for_status()
        return [dict(id=p.get("id"), first_name=p.get("first_name") or "", title=p.get("title") or "")
                for p in r.json().get("people") or [] if p.get("id")]

    def reveal(self, person_id: str) -> dict | None:
        """Full name and work email for one person. Costs a credit when an email comes back."""
        r = self._http.post("/people/match", json={"id": person_id, "reveal_personal_emails": False})
        r.raise_for_status()
        p = r.json().get("person") or {}
        if not p.get("email"):
            return None
        return dict(name=p.get("name") or f"{p.get('first_name', '')} {p.get('last_name', '')}".strip(),
                    first_name=p.get("first_name") or "", last_name=p.get("last_name") or "",
                    title=p.get("title") or "", email=p["email"].lower(), verified=p.get("email_status") == "verified")
