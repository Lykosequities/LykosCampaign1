import io
import re
import secrets
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from . import attio, config, gmail
from .db import make_session_factory
from .extract import KINDS, MAX_BYTES, extract
from .feedback import record_outcome, sort_replies
from .models import (STATUS_LABELS, STATUSES, TIER_ORDER, TIERS, AttioWrite, Company, Deal, DealFirm, Document,
                     Person, Ranking, Setting, SyncLog, now)
from .ranking import refresh_sources, start_ranking
from .selection import fit_issues, pick_email, pick_main_contact
from .services import Services

HERE = Path(__file__).parent

# The choices Attio offers on the matching company fields.
ASSET_TYPES = ["Multifamily", "BTR", "Condo", "Retail", "Hospitality", "Office", "Land", "Mixed Use",
               "Non Assisted Senior Living", "Assisted Senior Living", "Industrial", "Self Storage",
               "Student Housing"]
LOCATIONS = ["Sunbelt", "East Coast", "West Coast", "Mountain West", "Midwest"]
MARKETS = ["Primary Market", "Secondary Market", "Tertiary Market"]
CAPITAL_TYPES = ["LP Equity", "Pref/Mezz"]
BUILD_TYPES = ["Ground Up", "Existing Asset"]
# How each status reads in the report that goes to the sponsor.
REPORT_STATUS = {"queued": "Not yet contacted", "in_sequence": "Contacted, awaiting response",
                 "interested": "Interested", "pass": "Passed", "needs_review": "In discussion",
                 "no_response": "No response"}


def clean_sponsor(email: str, domain: str) -> tuple[str, str]:
    email, domain = email.strip(), domain.strip().lstrip("@").lower()
    if email and not gmail.EMAIL_RE.match(email):
        raise HTTPException(400, "Sponsor email is not a valid address")
    if domain and not gmail.DOMAIN_RE.match(domain):
        raise HTTPException(400, "Sponsor domain should look like example.com")
    return email, domain


def create_app(session_factory=None, attio_client=None, services: Services | None = None) -> FastAPI:
    app = FastAPI(title="Lykos Campaigns", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=config.session_secret() or secrets.token_hex(32),
        https_only=config.database_url().startswith("postgresql"),
        same_site="lax",
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, STATUSES=STATUSES, TIERS=TIERS)
    factory = session_factory or make_session_factory()
    services = services or Services()
    if attio_client is not None:
        services.attio = lambda: attio_client
    app.state.factory, app.state.services = factory, services

    async def save_uploads(s: Session, deal: Deal, files: list[UploadFile]) -> list[str]:
        problems = []
        for f in files:
            if not f.filename:
                continue
            data = await f.read()
            if len(data) > MAX_BYTES:
                problems.append(f"{f.filename} is over 25 MB and was skipped")
                continue
            if not f.filename.lower().endswith(KINDS):
                problems.append(f"{f.filename} is not a PDF, Excel, Word or PowerPoint file and was skipped")
                continue
            text, warning = extract(f.filename, data)
            s.add(Document(deal_id=deal.id, filename=f.filename[:200], size=len(data), data=data, text=text,
                           warning=warning))
            deal.materials_at = now()
        s.commit()
        return problems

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
    async def create_deal(name: str = Form(...), asset_type: str = Form(""), check_size: str = Form(""),
                          location: str = Form(""), market: str = Form(""), capital_type: str = Form(""),
                          build_type: str = Form(""), notes: str = Form(""), sponsor_email: str = Form(""),
                          sponsor_domain: str = Form(""), granola_url: str = Form(""),
                          files: list[UploadFile] = File(default=[]), s: Session = Depends(db)):
        try:
            size = float(check_size) if check_size.strip() else None
        except ValueError:
            raise HTTPException(400, "Check size must be a number in $MM")
        email, domain = clean_sponsor(sponsor_email, sponsor_domain)
        deal = Deal(name=name.strip(), asset_type=asset_type, check_size=size, location=location, market=market,
                    capital_type=capital_type, build_type=build_type, notes=notes.strip(), sponsor_email=email,
                    sponsor_domain=domain, granola_url=granola_url.strip(), materials_at=now())
        s.add(deal)
        s.commit()
        problems = await save_uploads(s, deal, files)
        try:
            refresh_sources(s, services, deal)
        except Exception:
            s.rollback()
        return back(f"/deals/{deal.id}/materials" + (f"?m={quote('; '.join(problems))}" if problems else ""))

    # --- materials: description, documents, Granola note, sponsor emails, ranking ------------

    @app.get("/deals/{deal_id}/materials", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def materials(request: Request, deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        return page(request, "materials.html", deal=deal, message=request.query_params.get("m", ""),
                    can_rank=bool(services.llm()), companies=s.query(Company).count())

    @app.post("/deals/{deal_id}/materials", dependencies=[Depends(signed_in)])
    def save_materials(deal_id: int, notes: str = Form(""), sponsor_email: str = Form(""),
                       sponsor_domain: str = Form(""), granola_url: str = Form(""), s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        email, domain = clean_sponsor(sponsor_email, sponsor_domain)
        new = (notes.strip(), email, domain, granola_url.strip())
        if new != (deal.notes, deal.sponsor_email or "", deal.sponsor_domain or "", deal.granola_url or ""):
            if new[3] != (deal.granola_url or ""):
                deal.granola_text = deal.granola_title = deal.granola_note_id = None
            if new[1:3] != (deal.sponsor_email or "", deal.sponsor_domain or ""):
                deal.threads.clear()
            deal.notes, deal.sponsor_email, deal.sponsor_domain, deal.granola_url = new
            deal.materials_at = now()
            s.commit()
            refresh_sources(s, services, deal)
        return back(f"/deals/{deal_id}/materials?m=Saved.")

    @app.post("/deals/{deal_id}/documents", dependencies=[Depends(signed_in)])
    async def upload_documents(deal_id: int, files: list[UploadFile] = File(default=[]), s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        problems = await save_uploads(s, deal, files)
        return back(f"/deals/{deal_id}/materials" + (f"?m={quote('; '.join(problems))}" if problems else ""))

    def get_document(s: Session, deal_id: int, doc_id: int) -> Document:
        doc = s.get(Document, doc_id)
        if not doc or doc.deal_id != deal_id:
            raise HTTPException(404)
        return doc

    @app.get("/deals/{deal_id}/documents/{doc_id}", dependencies=[Depends(signed_in)])
    def download_document(deal_id: int, doc_id: int, s: Session = Depends(db)):
        doc = get_document(s, deal_id, doc_id)
        return Response(doc.data, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}",
            "X-Content-Type-Options": "nosniff"})

    @app.post("/deals/{deal_id}/documents/{doc_id}/delete", dependencies=[Depends(signed_in)])
    def delete_document(deal_id: int, doc_id: int, s: Session = Depends(db)):
        doc = get_document(s, deal_id, doc_id)
        doc.deal.materials_at = now()
        s.delete(doc)
        s.commit()
        return back(f"/deals/{deal_id}/materials")

    @app.post("/deals/{deal_id}/refresh", dependencies=[Depends(signed_in)])
    def refresh(deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        changed = refresh_sources(s, services, deal)
        return back(f"/deals/{deal_id}/materials?m=" + quote("New material pulled in." if changed else "Nothing new."))

    @app.post("/deals/{deal_id}/rank", dependencies=[Depends(signed_in)])
    def rank(deal_id: int, s: Session = Depends(db)):
        get_deal(s, deal_id)
        if not services.llm():
            return back(f"/deals/{deal_id}/materials?m=" + quote("Add ANTHROPIC_API_KEY in Railway first."))
        start_ranking(factory, services, deal_id)
        return back(f"/deals/{deal_id}/materials")

    @app.post("/deals/{deal_id}/delete", dependencies=[Depends(signed_in)])
    def delete_deal(deal_id: int, confirm: str = Form(""), s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        if confirm.strip() != deal.name:
            return back(f"/deals/{deal_id}/materials?m=" + quote("Type the deal name exactly to delete it."))
        # No emails can be sent yet. Once sending exists, deals that have sent mail will be archived instead.
        s.delete(deal)
        s.commit()
        return back("/?m=" + quote(f"Deleted {deal.name}."))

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
        ranks = {r.company_id: r for r in deal.rankings}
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
            rows.append(dict(company=c, issues=issues, contact=contact, rank=ranks.get(c.id)))
        if ranks:  # best fit first; Do Not Contact and anything unranked at the bottom
            if q.get("tier"):
                rows = [r for r in rows if r["rank"] and r["rank"].tier == q["tier"]]
            rows.sort(key=lambda r: (r["company"].do_not_contact, TIER_ORDER.get(r["rank"].tier, 9) if r["rank"] else 9,
                                     -(r["rank"].score if r["rank"] else 0), r["company"].name.lower()))
        strategies = sorted({x for c in s.scalars(select(Company)).all() for x in c.capital_strategies})
        return page(request, "select.html", deal=deal, rows=rows, q=q, asset_types=ASSET_TYPES,
                    locations=LOCATIONS, markets=MARKETS, strategies=strategies, ranked=bool(ranks),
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
    def set_status(request: Request, deal_id: int, firm_id: int, status: str = Form(...), s: Session = Depends(db)):
        if status not in STATUS_LABELS:
            raise HTTPException(400)
        firm = get_firm(s, deal_id, firm_id)
        firm.status, firm.status_source = status, "manual"
        s.commit()
        record_outcome(s, services, firm)
        return back(request.query_params.get("to") == "report" and f"/deals/{deal_id}/report" or f"/deals/{deal_id}")

    # --- status report -------------------------------------------------------------

    def report_rows(deal: Deal):
        firms = [f for f in deal.firms if f.status != "do_not_contact"]
        return sorted(firms, key=lambda f: f.company.name.lower())

    @app.get("/deals/{deal_id}/report", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def report(request: Request, deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        return page(request, "report.html", deal=deal, firms=report_rows(deal), labels=REPORT_STATUS,
                    message=request.query_params.get("m", ""),
                    can_sort=bool(services.gmail(s) and services.llm()))

    @app.post("/deals/{deal_id}/firms/{firm_id}/feedback", dependencies=[Depends(signed_in)])
    def save_feedback(deal_id: int, firm_id: int, feedback: str = Form(""), s: Session = Depends(db)):
        get_firm(s, deal_id, firm_id).feedback = feedback.strip()[:1000]
        s.commit()
        return back(f"/deals/{deal_id}/report")

    @app.post("/deals/{deal_id}/sort-replies", dependencies=[Depends(signed_in)])
    def sort_now(deal_id: int, s: Session = Depends(db)):
        deal = get_deal(s, deal_id)
        try:
            n = sort_replies(s, services, deal)
            message = f"Updated {n} firm(s) from the mailbox." if n else "No new replies found."
        except Exception as e:
            s.rollback()
            message = f"Could not read replies: {type(e).__name__}"
        return back(f"/deals/{deal_id}/report?m=" + quote(message))

    @app.get("/deals/{deal_id}/report.xlsx", dependencies=[Depends(signed_in)])
    def report_excel(deal_id: int, s: Session = Depends(db)):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
        deal = get_deal(s, deal_id)
        wb = Workbook()
        ws = wb.active
        ws.title = "Status report"
        ws.append(["Company", "Status", "Feedback"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for f in report_rows(deal):
            ws.append([f.company.name, REPORT_STATUS.get(f.status, ""), f.feedback or ""])
        for col, width in (("A", 36), ("B", 30), ("C", 90)):
            ws.column_dimensions[col].width = width
        for row in ws.iter_rows(min_row=2):
            row[2].alignment = Alignment(wrap_text=True, vertical="top")
        buf = io.BytesIO()
        wb.save(buf)
        name = re.sub(r"[^A-Za-z0-9 ._-]", "", deal.name).strip() or "Deal"
        return Response(buf.getvalue(), headers={
            "Content-Disposition": f'attachment; filename="{name} status report {now():%Y-%m-%d}.xlsx"'},
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    # --- activity and connections ----------------------------------------------------

    @app.get("/activity", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def activity(request: Request, s: Session = Depends(db)):
        writes = s.scalars(select(AttioWrite).order_by(AttioWrite.at.desc()).limit(300)).all()
        return page(request, "activity.html", writes=writes)

    @app.get("/connections", response_class=HTMLResponse, dependencies=[Depends(signed_in)])
    def connections(request: Request, s: Session = Depends(db)):
        token = s.get(Setting, "google_refresh_token")
        return page(request, "connections.html", message=request.query_params.get("m", ""), mailbox=config.mailbox(),
                    google_ready=bool(config.google_client_id() and config.google_client_secret()),
                    google_connected=bool(token and token.value), attio=bool(config.attio_api_key()),
                    anthropic=bool(config.anthropic_api_key()), granola=bool(config.granola_api_key()),
                    callback=str(request.url_for("google_callback")))

    @app.get("/google/connect", dependencies=[Depends(signed_in)])
    def google_connect(request: Request):
        if not (config.google_client_id() and config.google_client_secret()):
            return back("/connections?m=" + quote("Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in Railway first."))
        request.session["oauth_state"] = secrets.token_urlsafe(24)
        return back(gmail.auth_url(str(request.url_for("google_callback")), request.session["oauth_state"]))

    @app.get("/google/callback", dependencies=[Depends(signed_in)])
    def google_callback(request: Request, code: str = "", state: str = "", s: Session = Depends(db)):
        expected = request.session.pop("oauth_state", None)
        if not code or not expected or not secrets.compare_digest(state, expected):
            return back("/connections?m=" + quote("Google sign-in was cancelled or expired. Try again."))
        def reason(e: Exception) -> str:
            """Google's own explanation, which says what to fix. Never includes the secret or tokens."""
            try:
                body = e.response.json()
                err = body.get("error")
                detail = body.get("error_description") or (err.get("message") if isinstance(err, dict) else err)
                return f"{e.response.status_code} {detail}"[:200]
            except Exception:
                return type(e).__name__

        try:
            token = gmail.exchange_code(code, str(request.url_for("google_callback")))
        except Exception as e:
            return back("/connections?m=" + quote(
                f"Google rejected the sign-in ({reason(e)}). This step usually fails when GOOGLE_CLIENT_SECRET "
                "in Railway is wrong."))
        try:
            address = gmail.Gmail(token).address()
        except Exception as e:
            return back("/connections?m=" + quote(
                f"Signed in, but Gmail refused access ({reason(e)}). This usually means the Gmail API is not "
                "enabled in the Google Cloud project, or a permission box was left unticked."))
        if address != config.mailbox():
            return back("/connections?m=" + quote(f"Signed in as {address}. Only {config.mailbox()} can be connected."))
        s.merge(Setting(key="google_refresh_token", value=token))
        s.commit()
        return back("/connections?m=" + quote(f"Connected {address}."))

    @app.post("/google/disconnect", dependencies=[Depends(signed_in)])
    def google_disconnect(s: Session = Depends(db)):
        s.merge(Setting(key="google_refresh_token", value=""))
        s.commit()
        return back("/connections?m=Mailbox+disconnected.")

    # --- Attio ---------------------------------------------------------------------

    @app.post("/sync", dependencies=[Depends(signed_in)])
    def sync_attio(s: Session = Depends(db)):
        client = services.attio()
        if client is None:
            return back("/?m=Add+ATTIO_API_KEY+in+Railway+before+syncing.")
        try:
            companies, people = attio.sync(s, client)
        except Exception as e:  # show the reason on the page instead of a blank error
            return back(f"/?m=Attio+sync+failed:+{type(e).__name__}")
        return back(f"/?m=Synced+{companies}+companies+and+{people}+people+from+Attio.")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app


