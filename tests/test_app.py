from sqlalchemy import select

from app import attio
from app.models import Company, Deal, DealFirm, Person
from app.selection import fit_issues, pick_email, pick_main_contact


def synced(factory, attio_client):
    s = factory()
    attio.sync(s, attio_client)
    return s


def test_sync_reads_attio_shapes_and_keeps_no_escalate(factory, attio_client):
    s = synced(factory, attio_client)
    alpha = s.get(Company, "c1")
    assert alpha.asset_types == ["Multifamily", "BTR"] and alpha.check_min == 10 and alpha.lp_equity is True
    assert s.get(Company, "c3").do_not_contact is True
    assert s.get(Person, "p2").last_email_at.year == 2026
    alpha.no_escalate = True
    s.commit()
    attio.sync(s, attio_client)
    assert s.get(Company, "c1").no_escalate is True


def test_main_contact_is_most_recent_and_skips_do_not_contact(factory, attio_client):
    s = synced(factory, attio_client)
    person, warning = pick_main_contact(s.get(Company, "c1"))
    assert person.id == "p2" and warning == ""  # p3 is more recent but blocked
    person, warning = pick_main_contact(s.get(Company, "c2"))
    assert person.id == "p4" and "No email history" in warning
    assert pick_main_contact(s.get(Company, "c4"))[0] is None


def test_email_choice_prefers_company_domain(factory, attio_client):
    s = synced(factory, attio_client)
    assert pick_email(s.get(Person, "p2"), s.get(Company, "c1")) == ("bob@alpha.com", "")


def test_fit_flags_only_real_mismatches(factory, attio_client):
    s = synced(factory, attio_client)
    deal = Deal(name="D", asset_type="Multifamily", check_size=12, location="Sunbelt", capital_type="LP Equity")
    assert fit_issues(deal, s.get(Company, "c1")) == []
    issues = " | ".join(fit_issues(deal, s.get(Company, "c2")))
    assert "Asset type" in issues and "below" in issues and "LP Equity" in issues
    assert fit_issues(deal, s.get(Company, "c4")) == []  # blank Attio fields are not mismatches


def test_pages_need_sign_in(factory, attio_client):
    from fastapi.testclient import TestClient
    from app.main import create_app
    c = TestClient(create_app(factory, attio_client), follow_redirects=False)
    for path in ["/", "/deals/new", "/deals/1", "/deals/1/review"]:
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.post("/sync").status_code == 303 and c.post("/sync").headers["location"] == "/login"
    assert c.post("/login", data={"password": "nope"}).status_code == 200


def test_full_flow(client, factory):
    assert "Synced+4+companies" in client.post("/sync").headers["location"]
    r = client.post("/deals", data={"name": "Metairie", "asset_type": "Multifamily", "check_size": "12",
                                    "location": "Sunbelt", "capital_type": "LP Equity"})
    assert r.headers["location"] == "/deals/1/materials"
    page = client.get("/deals/1/select").text
    assert "Alpha Capital" in page and "Bob Recent" in page and "No usable contact" in page
    assert "Beta Partners" not in client.get("/deals/1/select?fits=1").text
    client.post("/deals/1/select", data={"company": ["c1", "c2", "c3", "c4"]})
    s = factory()
    firms = {f.company_id: f for f in s.scalars(select(DealFirm))}
    assert firms["c1"].contact_id == "p2" and firms["c1"].contact_email == "bob@alpha.com"
    assert firms["c3"].status == "do_not_contact" and firms["c4"].contact_id is None
    review = client.get("/deals/1/review").text
    assert "No email history with this contact" in review and "No usable contact at this firm" in review
    assert "1</strong> of 4" in review
    # swap the contact, and refuse a person from another firm
    f1 = firms["c1"].id
    assert client.post(f"/deals/1/firms/{f1}/contact", data={"choice": "p1|ann@alpha.com"}).status_code == 303
    assert client.post(f"/deals/1/firms/{f1}/contact", data={"choice": "p4|dan@beta.com"}).status_code == 400
    client.post(f"/deals/1/firms/{f1}/no-escalate")
    s = factory()
    assert s.get(DealFirm, f1).contact_id == "p1" and s.get(Company, "c1").no_escalate is True
    # manual status override shows on the board; emailed firms cannot be removed
    client.post(f"/deals/1/firms/{f1}/status", data={"status": "interested"})
    assert client.post(f"/deals/1/firms/{f1}/remove").status_code == 400
    assert client.post(f"/deals/1/firms/{firms['c4'].id}/remove").status_code == 303
    assert "Alpha Capital" in client.get("/deals/1").text
    assert client.post(f"/deals/1/firms/{f1}/status", data={"status": "bogus"}).status_code == 400
