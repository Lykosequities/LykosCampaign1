import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from . import attio, config
from .db import make_session_factory
from .models import STATUS_LABELS, STATUSES, Company, Deal, DealFirm, Person, SyncLog
from .selection import fit_issues, pick_email, pick_main_contact

HERE = Path(__file__).parent

# The choices Attio offers on the matching company fields.
ASSET_TYPES = ["Multifamily", "BTR", "Condo", "Retail", "Hospitality", "Office", "Land", "Mixed Use",
               "Non Assisted Senior Living", "Assisted Senior Living", "Industrial", "Self Storage",
               "Student Housing"]
LOCATIONS = ["Sunbelt", "East Coast", "West Coast", "Mountain West", "Midwest"]
MARKETS = ["Primary Market", "Secondary Market", "Tertiary Market"]
CAPITAL_TYPES = ["LP Equity", "Pref/Mezz"]
BUILD_TYPES = ["Ground Up", "Existing Asset"]


def create_app(session_factory=None, attio_client=None) -> FastAPI:
    app = FastAPI(title="Lykos Campaigns", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=config.session_secret() or secrets.token_hex(32),
        https_only=config.database_url().startswith("postgresql"),
        same_site="lax",
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, STATUSES=STATUSES)
    factory = session_factory or make_session_factory()

    def db():
        with factory() as s:
            yield s

    def signed_in(request: Request):
        if not request.session.get("ok"):
            raise HTTPException(303, headers={"Location": "/login"})

    def page(request, name, **ctx):
        return templates.TemplateResponse(request, name, ctx)

    def get_deal(s: Session, deal_id: int) -> Deal:
        deal = s.get(Deal, deal_id)
        if not deal:
            raise HTTPException(404)
        return deal

    def get_firm(s: Session, deal_id: int, firm_id: int) -> DealFirm:
        firm = s.get(DealFirm, firm_id)
        if not firm or firm.deal_id != deal_id:
            raise HTTPException(404)
        return firm

    def back(url: str):
        return RedirectResponse(url, 303)

    # --- sign in -------------------------------------------------------------------

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return page(request, "login.html", error="", configured=bool(config.app_password()))

    @app.post("/login")
    def login(request: Request, password: str = Form(...)):
        expected = config.app_password()
        if expected and secrets.compare_digest(password.encode(), expected.encode()):
            request.session["ok"] = True
            return back("/")
        return page(request, "login.html", error="Wrong password.", configured=bool(expected))

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return back("/login")

    # --- deals ---------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def deals(request: Request, s: Session = Depends(db)):
        rows = s.scalars(select(Deal).options(selectinload(Deal.firms)).order_by(Deal.created_at.desc())).all()
        last = s.scalars(select(SyncLog).order_by(SyncLog.at.desc())).first()
        return page(request, "deals.html", deals=rows, last_sync=last, message=request.query_params.get("m", ""))

    @app.get("/deals/new", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def new_deal(request: Request):
        return page(request, "deal_new.html", asset_types=ASSET_TYPES, locations=LOCATIONS, markets=MARKETS,
                    capital_types=CAPITAL_TYPES, build_types=BUILD_TYPES)

    @app.post("/deals", dependencies=[Depends(signed_in)])
    def create_deal(name: str = Form(...), asset_type: str = Form(""), check_size: str = Form(""),
                    location: str = Form(""), market: str = Form(""), capital_type: str = Form(""),
                    build_type: str = Form(""), notes: str = Form(""), s: Session = Depends(db)):
        try:
            size = float(check_size) if check_size.strip() else None
        except ValueError:
            raise HTTPException(400, "Check size must be a number in $MM")
        deal = Deal(name=name.strip(), asset_type=asset_type, check_size=size, location=location, market=market,
                    capital_type=capital_type, build_type=build_type, notes=notes.strip())
        s.add(deal)
        s.commit()
        return back(f"/deals/{deal.id}/select")

    @app.get("/deals/{deal_id}", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def board(request: Request, deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        columns = {key: [] for key, _ in STATUSES}
        for f in sorted(deal.firms, key=lambda f: f.company.name.lower()):
            columns.setdefault(f.status, []).append(f)
        return page(request, "board.html", deal=deal, columns=columns)

    # --- pick companies ------------------------------------------------------------

    @app.get("/deals/{deal_id}/select", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def select_companies(request: Request, deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        q = request.query_params
        chosen = {f.company_id for f in deal.firms}
        rows = []
        for c in s.scalars(select(Company).options(selectinload(Company.people)).order_by(Company.name)).all():
            if c.id in chosen:
                continue
            if q.get("q") and q["q"].lower() not in c.name.lower():
                continue
            if q.get("asset_type") and q["asset_type"] not in c.asset_types:
                continue
            if q.get("strategy") and q["strategy"] not in c.capital_strategies:
                continue
            if q.get("location") and q["location"] not in c.target_locations:
                continue
            if q.get("market") and q["market"] not in c.markets:
                continue
            if q.get("lp_equity") and not c.lp_equity:
                continue
            if q.get("pref_mezz") and not c.pref_mezz:
                continue
            issues = fit_issues(deal, c)
            if q.get("fits") and issues:
                continue
            contact, _ = pick_main_contact(c)
            rows.append(dict(company=c, issues=issues, contact=contact))
        strategies = sorted({x for c in s.scalars(select(Company)).all() for x in c.capital_strategies})
        return page(request, "select.html", deal=deal, rows=rows, q=q, asset_types=ASSET_TYPES,
                    locations=LOCATIONS, markets=MARKETS, strategies=strategies,
                    total=s.query(Company).count())

    @app.post("/deals/{deal_id}/select", dependencies=[Depends(signed_in)])
    async def add_companies(request: Request, deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        form = await request.form()
        have = {f.company_id for f in deal.firms}
        for cid in form.getlist("company"):
            c = s.get(Company, cid)
            if not c or cid in have:
                continue
            contact, _ = pick_main_contact(c)
            email = pick_email(contact, c)[0] if contact else ""
            s.add(DealFirm(deal_id=deal.id, company_id=cid, contact_id=contact.id if contact else None,
                           contact_email=email, status="do_not_contact" if c.do_not_contact else "queued"))
        s.commit()
        return back(f"/deals/{deal_id}/review")

    # --- review screen -------------------------------------------------------------

    @app.get("/deals/{deal_id}/review", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def review(request: Request, deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        busy = {
            f.contact_id: f.deal.name
            for f in s.scalars(select(DealFirm).where(DealFirm.status == "in_sequence", DealFirm.deal_id != deal_id))
            if f.contact_id
        }
        rows = []
        for f in sorted(deal.firms, key=lambda f: f.company.name.lower()):
            c, flags = f.company, []
            if c.do_not_contact:
                flags.append("Firm is marked Do Not Contact")
            if not f.contact:
                flags.append(pick_main_contact(c)[1] or "No contact chosen")
            else:
                if f.contact.do_not_contact:
                    flags.append("Contact is marked Do Not Contact")
                if not f.contact.last_email_at:
                    flags.append("No email history with this contact")
                if not f.contact_email:
                    flags.append("No email address on file")
                elif len(f.contact.emails) > 1 and pick_email(f.contact, c)[1]:
                    flags.append(pick_email(f.contact, c)[1])
                if f.contact_id in busy:
                    flags.append(f"Already in an active sequence on {busy[f.contact_id]}")
            options = sorted((p for p in c.people if p.emails), key=lambda p: p.name.lower())
            rows.append(dict(firm=f, flags=flags, issues=fit_issues(deal, c), options=options))
        ready = sum(1 for r in rows if not r["flags"] and r["firm"].status == "queued")
        return page(request, "review.html", deal=deal, rows=rows, ready=ready)

    @app.post("/deals/{deal_id}/firms/{firm_id}/contact", dependencies=[Depends(signed_in)])
    def set_contact(deal_id: int, firm_id: int, choice: str = Form(...), s: Session = Depends(db)):
        """`choice` is "<person id>|<email>" so one dropdown picks both the person and the address."""
        firm = get_firm(s, deal_id, firm_id)
        person_id, _, email = choice.partition("|")
        person = s.get(Person, person_id)
        if not person or person.company_id != firm.company_id or email not in person.emails:
            raise HTTPException(400, "That contact does not belong to this firm")
        firm.contact_id, firm.contact_email = person.id, email
        s.commit()
        return back(f"/deals/{deal_id}/review")

    @app.post("/deals/{deal_id}/firms/{firm_id}/no-escalate", dependencies=[Depends(signed_in)])
    def toggle_no_escalate(deal_id: int, firm_id: int, s: Session = Depends(db)):
        firm = get_firm(s, deal_id, firm_id)
        firm.company.no_escalate = not firm.company.no_escalate  # stays set for later deals
        s.commit()
        return back(f"/deals/{deal_id}/review")

    @app.post("/deals/{deal_id}/firms/{firm_id}/remove", dependencies=[Depends(signed_in)])
    def remove_firm(deal_id: int, firm_id: int, s: Session = Depends(db)):
        firm = get_firm(s, deal_id, firm_id)
        if firm.status != "queued" and firm.status != "do_not_contact":
            raise HTTPException(400, "Only firms that have not been emailed can be removed")
        s.delete(firm)
        s.commit()
        return back(f"/deals/{deal_id}/review")

    @app.post("/deals/{deal_id}/firms/{firm_id}/status", dependencies=[Depends(signed_in)])
    def set_status(deal_id: int, firm_id: int, status: str = Form(...), s: Session = Depends(db)):
        if status not in STATUS_LABELS:
            raise HTTPException(400)
        get_firm(s, deal_id, firm_id).status = status
        s.commit()
        return back(f"/deals/{deal_id}")

    # --- Attio ---------------------------------------------------------------------

    @app.post("/sync", dependencies=[Depends(signed_in)])
    def sync_attio(s: Session = Depends(db)):
        client = attio_client
        if client is None:
            if not config.attio_api_key():
                return back("/?m=Add+ATTIO_API_KEY+in+Railway+before+syncing.")
            client = attio.AttioClient(config.attio_api_key())
        try:
            companies, people = attio.sync(s, client)
        except Exception as e:  # show the reason on the page instead of a blank error
            return back(f"/?m=Attio+sync+failed:+{type(e).__name__}")
        return back(f"/?m=Synced+{companies}+companies+and+{people}+people+from+Attio.")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app


