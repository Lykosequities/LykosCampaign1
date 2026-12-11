"""Reply sorting, the Deal History line written to Attio, and the daily notice of Attio writes."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from . import config
from .models import AttioWrite, Deal, DealFirm, Person, Setting, now

OUTCOMES = {"interested": "Interested", "pass": "Passed"}
LABEL_TO_STATUS = {"interested": "interested", "pass": "pass", "question": "needs_review",
                   "unclear": "needs_review", "opt_out": "needs_review"}
EASTERN = ZoneInfo("America/New_York")


def _attio_write(s, services, object_slug, record_id, record_name, field, key, make_values, text):
    """Make one change in Attio and log it. `make_values(client)` builds the values to send."""
    if s.scalars(select(AttioWrite).where(AttioWrite.key == key, AttioWrite.error == "")).first():
        return
    log = AttioWrite(record_name=record_name, field=field, text=text, key=key)
    client = services.attio()
    try:
        if not client:
            raise RuntimeError("No Attio key set")
        client.update_record(object_slug, record_id, make_values(client))
    except Exception as e:
        log.error = f"Not written to Attio: {type(e).__name__}"[:200]
        log.notified = True  # failures show in the activity log only
    s.add(log)
    s.commit()


def record_outcome(s, services, firm: DealFirm) -> None:
    """When a firm lands on Interested or Pass, append one dated line to its Deal History in Attio."""
    if firm.status not in OUTCOMES:
        return
    line = f"{now().astimezone(EASTERN):%b %Y}, {firm.deal.name}: {OUTCOMES[firm.status]}."
    if firm.feedback:
        line += " " + firm.feedback.strip()
    company = firm.company

    def values(client):
        # Read the live value first so lines added in Attio since the last sync are kept.
        current = client.get_record("companies", company.id).get("values", {}).get("deal_history") or []
        existing = (current[0].get("value") or "") if current else ""
        company.deal_history = (existing + "\n" + line).strip()
        return {"deal_history": company.deal_history}

    _attio_write(s, services, "companies", company.id, company.name, "Deal History",
                 f"outcome:{firm.deal_id}:{company.id}:{firm.status}", values, line)


def _mark_opt_out(s, services, firm: DealFirm, sender: str) -> None:
    address = (re.search(r"[\w.+\-]+@[\w.\-]+", sender) or [""])[0].lower()
    for p in s.scalars(select(Person).where(Person.company_id == firm.company_id)):
        if address and address in [e.lower() for e in p.emails]:
            p.do_not_contact = True
            _attio_write(s, services, "people", p.id, p.name, "Do Not Contact", f"optout:{p.id}",
                         lambda client: {"do_not_contact": True}, "Ticked after an opt-out reply")


def sort_replies(s, services, deal: Deal) -> int:
    """Read the mailbox for replies from each firm on the deal and set status and feedback. Returns firms updated."""
    mail, llm = services.gmail(s), services.llm()
    if not mail or not llm:
        return 0
    updated = 0
    for firm in deal.firms:
        if firm.status_source == "manual" or firm.status == "do_not_contact":
            continue  # never overrule a status Henry set by hand
        senders = [f"from:{firm.contact_email}"] if firm.contact_email else []
        senders += [f"from:{d}" for d in (firm.company.domains or []) if re.match(r"^[\w.\-]+\.[A-Za-z]{2,}$", d)]
        if not senders:
            continue
        query = "{" + " ".join(senders) + "}" + f" after:{firm.created_at:%Y/%m/%d}"
        threads = [mail.thread(t) for t in mail.search_threads(query, limit=5)]
        threads = [t for t in threads if t["messages"]]
        key = ",".join(t["last_key"] for t in threads)
        if not threads or key == (firm.reply_key or ""):
            continue
        firm.reply_key = key
        for t in threads:
            result = llm.sort_reply(deal.brief or deal.notes or deal.name, deal.name, firm.company.name, t["text"])
            label = result.get("label")
            if label == "opt_out":
                _mark_opt_out(s, services, firm, t["messages"][-1]["sender"])
            if label in LABEL_TO_STATUS:
                firm.status, firm.status_source = LABEL_TO_STATUS[label], "auto"
                firm.feedback = (result.get("feedback") or "").strip()[:600]
                updated += 1
                s.commit()
                record_outcome(s, services, firm)
                break
        s.commit()
    return updated


def send_digest(s, services) -> bool:
    """Once a day, after 5pm Eastern, email the list of Attio writes not yet reported."""
    pending = s.scalars(select(AttioWrite).where(AttioWrite.notified.is_(False)).order_by(AttioWrite.at)).all()
    today = f"{datetime.now(EASTERN):%Y-%m-%d}"
    last = s.get(Setting, "digest_sent_on")
    if not pending or datetime.now(EASTERN).hour < 17 or (last and last.value == today):
        return False
    mail = services.gmail(s)
    if not mail:
        return False
    lines = [f"- {w.record_name} ({w.field}): {w.text}" for w in pending]
    mail.send(config.mailbox(), f"Lykos Campaigns: {len(pending)} Attio update(s) today",
              "The campaign app made these changes in Attio:\n\n" + "\n".join(lines) +
              "\n\nThe full log is on the app's Activity page.")
    for w in pending:
        w.notified = True
    s.merge(Setting(key="digest_sent_on", value=today))
    s.commit()
    return True
