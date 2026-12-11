"""The campaign engine: launching, sending the three emails, reading replies and bounces, escalating.

Safety rules this file keeps:
- In test mode (the default) every email goes to the app's own mailbox, never to the recipient.
- An enrollment is marked `claimed` before each send. If the app dies mid-send it is set aside as
  "stuck" for a person to look at, instead of risking the same email twice.
- Do Not Contact and opt-outs are checked immediately before every send.
"""
import re
import threading
from datetime import datetime, time, timedelta, timezone

import httpx
from sqlalchemy import func, select

from . import config, titles
from .calendar_rules import ET, aware, due_after, in_window
from .feedback import LABEL_TO_STATUS, log_attio_write, mark_opt_out, record_outcome
from .gmail import EMAIL_RE
from .models import Company, Deal, DealFirm, Enrollment, Notice, OptOut, Person, Sent, Setting, now as utcnow
from .selection import pick_email

CAP = 4  # people per firm per deal: the main contact plus three escalations
PER_TICK = 3  # sends per ten-minute tick, so a day's emails are spread over hours
DAEMON = re.compile(r"mailer-daemon|postmaster", re.I)
_tick_lock = threading.Lock()


def get_setting(s, key: str, default: str = "") -> str:
    row = s.get(Setting, key)
    return row.value if row else default


def set_setting(s, key: str, value: str) -> None:
    s.merge(Setting(key=key, value=value))
    s.commit()


def is_live(s) -> bool:
    return get_setting(s, "live_sending") == "1"


def notify(s, services, subject: str, body: str) -> None:
    s.add(Notice(subject=subject, body=body))
    s.commit()
    try:
        mail = services.gmail(s)
        if mail:
            mail.send(config.mailbox(), "Lykos Campaigns: " + subject, body)
    except Exception:
        pass  # the notice is still on the Activity page


def render(template: str, first_name: str, firm_name: str, deal_name: str) -> str:
    return (template or "").replace("{first_name}", first_name).replace("{firm}", firm_name).replace(
        "{deal}", deal_name)


def email_text(s, deal: Deal, first_name: str, firm_name: str, step: int) -> tuple[str, str]:
    subject = render(deal.email_subject, first_name, firm_name, deal.name)
    body = render(getattr(deal, f"email_body_{step}"), first_name, firm_name, deal.name).rstrip()
    signature = get_setting(s, "signature").strip()
    return (subject if step == 1 else "Re: " + subject), body + ("\n\n" + signature if signature else "")


def blocked(s, email: str, person_id: str | None, company: Company) -> str:
    """Why this address must not be emailed, or '' if it may be."""
    if company.do_not_contact:
        return "Firm is marked Do Not Contact"
    if s.get(OptOut, email.lower()):
        return "This address opted out"
    person = s.get(Person, person_id) if person_id else None
    if person and person.do_not_contact:
        return "Contact is marked Do Not Contact"
    return ""


def enroll(s, firm: DealFirm, *, person_id, name, first_name, email, source, due) -> Enrollment:
    e = Enrollment(deal_id=firm.deal_id, person_id=person_id, name=name, first_name=first_name or name.split(" ")[0],
                   email=email.lower(), source=source, position=len(firm.enrollments) + 1, next_due=due)
    firm.enrollments.append(e)
    s.commit()
    return e


def stop_firm(s, firm: DealFirm, replied: Enrollment | None = None) -> None:
    """A reply from anyone at a firm ends outreach to everyone at that firm on the deal."""
    for e in firm.enrollments:
        if e.state == "active":
            e.state = "replied" if e is replied else "stopped"
    s.commit()


def templates_ready(deal: Deal) -> bool:
    return all((getattr(deal, f) or "").strip() for f in ("email_subject", "email_body_1", "email_body_2", "email_body_3"))


def launch(s, deal: Deal) -> tuple[int, list[str]]:
    """Enrol every queued firm's main contact. Safe to run again after adding firms."""
    if not templates_ready(deal):
        return 0, ["Write the subject and all three emails first."]
    count, problems = 0, []
    for firm in deal.firms:
        if firm.status != "queued" or firm.enrollments:
            continue
        c, p = firm.company, firm.contact
        if c.do_not_contact:
            firm.status = "do_not_contact"
            continue
        if not p or not firm.contact_email:
            problems.append(f"{c.name}: no contact chosen")
            continue
        reason = blocked(s, firm.contact_email, p.id, c)
        if reason:
            problems.append(f"{c.name}: {reason}")
            continue
        enroll(s, firm, person_id=p.id, name=p.name, first_name=p.first_name, email=firm.contact_email,
               source="main", due=utcnow())
        firm.status, firm.status_source = "in_sequence", "auto"
        count += 1
    if count or deal.campaign_state is None:
        deal.campaign_state = deal.campaign_state or "live"
        deal.launched_at = deal.launched_at or utcnow()
    s.commit()
    return count, problems


# --- escalation ----------------------------------------------------------------------

def _call_list(firm: DealFirm, s) -> str:
    lines = []
    for e in firm.enrollments:
        person = s.get(Person, e.person_id) if e.person_id else None
        phones = ", ".join(person.phones) if person and person.phones else "no phone on file"
        lines.append(f"- {e.name} ({e.email}): {phones}")
    return "\n".join(lines)


def finish_no_response(s, services, firm: DealFirm, reason: str) -> None:
    firm.status, firm.status_source = "no_response", "auto"
    s.commit()
    notify(s, services, f"No response from {firm.company.name} on {firm.deal.name}",
           f"{reason}. Nobody replied, so this firm is on the call list.\n\nPeople emailed:\n{_call_list(firm, s)}")


def next_contact(s, services, firm: DealFirm) -> dict | None:
    """The next deal-level person at the firm: someone already in Attio first, then Apollo."""
    company = firm.company
    used = {e.email.lower() for e in firm.enrollments}
    people = [p for p in company.people if p.emails and not p.do_not_contact
              and titles.eligible(p.job_title, p.seniority_tier, p.function)]
    people.sort(key=lambda p: (titles.sort_key(p.job_title, p.seniority_tier),
                               -(aware(p.last_email_at).timestamp() if p.last_email_at else 0)))
    for p in people:
        email = pick_email(p, company)[0].lower()
        if email and email not in used and not blocked(s, email, p.id, company):
            return dict(person_id=p.id, name=p.name, first_name=p.first_name, email=email, source="attio")
    apollo = services.apollo()
    if not apollo or not company.domains:
        return None
    found = [c for c in apollo.search(company.domains[0]) if titles.eligible(c["title"])]
    found.sort(key=lambda c: titles.sort_key(c["title"]))
    for candidate in found[:5]:  # each reveal can cost an Apollo credit
        info = apollo.reveal(candidate["id"])
        if not info or not info["verified"] or info["email"] in used or blocked(s, info["email"], None, company):
            continue
        if any(info["email"] in [x.lower() for x in p.emails] for p in company.people):
            continue  # already in Attio, and passed over above for a reason
        tier, function = titles.tier(info["title"]), titles.function(info["title"])
        values = {"name": [{"first_name": info["first_name"], "last_name": info["last_name"], "full_name": info["name"]}],
                  "email_addresses": [info["email"]], "job_title": info["title"],
                  "company": [{"target_object": "companies", "target_record_id": company.id}],
                  "seniority_tier": tier, "function": function, "contact_source": "Apollo"}
        record_id = log_attio_write(s, services, f"{info['name']} ({company.name})", "New contact from Apollo",
                                    f"apollo:{info['email']}", lambda client: client.assert_person(values),
                                    f"{info['title']}, {info['email']}")
        person = Person(id=record_id or f"apollo:{candidate['id']}", company_id=company.id, name=info["name"],
                        first_name=info["first_name"], emails=[info["email"]], job_title=info["title"],
                        seniority_tier=tier or "", function=function or "", contact_source="Apollo")
        s.merge(person)
        s.commit()
        return dict(person_id=person.id, name=info["name"], first_name=info["first_name"], email=info["email"],
                    source="apollo")
    return None


def escalate(s, services, firm: DealFirm) -> None:
    """Called when a firm's current contact has gone quiet, bounced or been blocked."""
    if firm.status != "in_sequence" or any(e.state == "active" for e in firm.enrollments):
        return
    if firm.company.no_escalate or firm.deal.escalation_off:
        return finish_no_response(s, services, firm, "Escalation is switched off for this firm")
    if len(firm.enrollments) >= CAP:
        return finish_no_response(s, services, firm, f"{CAP} people were tried")
    try:
        nxt = next_contact(s, services, firm)
    except Exception as e:
        s.rollback()
        return finish_no_response(s, services, firm, f"Could not look up another contact ({type(e).__name__})")
    if not nxt:
        return finish_no_response(s, services, firm, "No further deal-level contact was found")
    enroll(s, firm, due=utcnow(), **nxt)


# --- replies and bounces ---------------------------------------------------------------

def inbound(thread: dict) -> list[dict]:
    """Messages in a thread written by someone else (not the app's mailbox, not a mail server)."""
    me = config.mailbox()
    return [m for m in thread["messages"] if me not in m["sender"].lower() and not DAEMON.search(m["sender"])]


def apply_reply(s, services, firm: DealFirm, thread: dict, enrollment: Enrollment | None, at: datetime) -> bool:
    """Sort one reply with Claude and act on it. Returns True when the firm's status changed."""
    llm, deal = services.llm(), firm.deal
    if not llm:
        return False
    result = llm.sort_reply(deal.brief or deal.notes or deal.name, deal.name, firm.company.name, thread["text"])
    label = result.get("label")
    feedback = (result.get("feedback") or "").strip()[:600]
    sender = inbound(thread)[-1]["sender"] if inbound(thread) else ""
    if label == "out_of_office":
        target = enrollment or next((e for e in firm.enrollments if e.state == "active"), None)
        if target and target.state == "active":
            try:
                back = datetime.combine(datetime.strptime(result.get("return_date", ""), "%Y-%m-%d").date(), time(12), ET)
                resume = due_after(back, 1, target.id)
            except ValueError:
                resume = due_after(at, 3, target.id)
            if not target.next_due or resume > aware(target.next_due):
                target.next_due = resume
            target.note = f"Out of office; resumes {resume.astimezone(ET):%b %d}"
            s.commit()
            notify(s, services, f"Out of office: {target.name} at {firm.company.name}",
                   f"The sequence for {deal.name} is paused and resumes {resume.astimezone(ET):%b %d}.")
        return False
    if label not in LABEL_TO_STATUS and label != "referral":
        return False  # unrelated, or nothing usable
    stop_firm(s, firm, replied=enrollment)
    if label == "opt_out":
        mark_opt_out(s, services, firm, sender)
    if label == "referral":
        email = (result.get("referral_email") or "").strip().lower()
        name = (result.get("referral_name") or "").strip() or email.split("@")[0]
        if (EMAIL_RE.match(email) and len(firm.enrollments) < CAP and not blocked(s, email, None, firm.company)
                and email not in {e.email for e in firm.enrollments}):
            enroll(s, firm, person_id=None, name=name, first_name=name.split(" ")[0], email=email,
                   source="referral", due=utcnow())
            firm.status, firm.status_source, firm.feedback = "in_sequence", "auto", feedback
            s.commit()
            notify(s, services, f"{firm.company.name} referred you to {name}",
                   f"{feedback}\n\nThe three emails for {deal.name} will now go to {name} ({email}).")
            return True
        label = "question"  # a referral we can't act on needs Henry
    firm.status, firm.status_source, firm.feedback = LABEL_TO_STATUS[label], "auto", feedback
    s.commit()
    record_outcome(s, services, firm)
    notify(s, services, f"Reply from {firm.company.name} on {deal.name}: {label.replace('_', ' ')}",
           f"{feedback}\n\nFrom: {sender}\nOutreach to this firm on {deal.name} has stopped.")
    return True


def check_threads(s, services, deal: Deal, at: datetime) -> None:
    """Look at every live email thread on a deal for a bounce or a reply."""
    mail = services.gmail(s)
    if not mail:
        return
    for e in [e for e in deal.enrollments if e.state == "active" and e.thread_id]:
        thread = mail.thread(e.thread_id)
        if any(DAEMON.search(m["sender"]) for m in thread["messages"]):
            e.state, e.note = "bounced", "The email bounced"
            s.commit()
            notify(s, services, f"Bounce: {e.name} at {e.firm.company.name}",
                   f"{e.email} bounced on {deal.name}. Escalating to the next contact now.")
            escalate(s, services, e.firm)
            continue
        replies = inbound(thread)
        if replies and replies[-1]["id"] != e.seen_key:
            e.seen_key = replies[-1]["id"]
            s.commit()
            apply_reply(s, services, e.firm, thread, e, at)


# --- sending -----------------------------------------------------------------------------

def sent_today(s, at: datetime) -> int:
    start = datetime.combine(at.astimezone(ET).date(), time(0), ET).astimezone(timezone.utc)
    return s.scalar(select(func.count()).select_from(Sent).where(Sent.at >= start)) or 0


def send_due(s, services, at: datetime) -> int:
    """Send what is due, inside the window and under the daily cap. Returns emails sent."""
    if not in_window(at):
        return 0
    mail = services.gmail(s)
    if not mail:
        return 0
    remaining, sent = config.daily_cap() - sent_today(s, at), 0
    due = s.scalars(select(Enrollment).join(Deal).where(
        Enrollment.state == "active", Enrollment.claimed.is_(False), Enrollment.next_due <= at,
        Deal.campaign_state == "live").order_by(Enrollment.next_due)).all()
    for e in due:
        firm, deal = e.firm, e.deal
        if e.step_sent >= 3:  # all three sent and the wait is over with no reply
            e.state = "exhausted"
            s.commit()
            escalate(s, services, firm)
            continue
        reason = blocked(s, e.email, e.person_id, firm.company)
        if reason:
            e.state, e.note = "stopped", reason
            if firm.company.do_not_contact:
                firm.status, firm.status_source = "do_not_contact", "auto"
            s.commit()
            escalate(s, services, firm)
            continue
        if sent >= PER_TICK or remaining <= 0:
            continue
        step, live = e.step_sent + 1, is_live(s)
        subject, body = email_text(s, deal, e.first_name, firm.company.name, step)
        to = e.email if live else config.mailbox()
        e.claimed = True
        s.commit()
        try:
            result = mail.send_message(to, subject if live else f"[TEST for {e.email}] {subject}", body,
                                       thread_id=e.thread_id, reply_to=e.rfc_id)
        except httpx.HTTPStatusError as err:  # Gmail refused it, so nothing went out; try again later
            e.claimed, e.next_due = False, at + timedelta(minutes=30)
            first = not e.note.startswith("Send failed")
            e.note = f"Send failed ({err.response.status_code}); retrying"
            s.commit()
            if first:
                notify(s, services, "An email could not be sent",
                       f"Gmail refused email {step} to {e.name} ({err.response.status_code}). The app will retry.")
            continue
        except Exception as err:  # unknown whether it went out; never risk a duplicate
            e.claimed, e.state = False, "stuck"
            e.note = f"Email {step} may or may not have been sent ({type(err).__name__}). Check Sent mail."
            s.commit()
            notify(s, services, "An email needs checking", f"{e.name} at {firm.company.name}: {e.note}")
            continue
        e.thread_id, e.rfc_id = e.thread_id or result["thread_id"], e.rfc_id or result["rfc_id"]
        e.step_sent, e.last_sent_at, e.next_due, e.claimed, e.note = step, at, due_after(at, 2, e.id), False, ""
        s.add(Sent(deal_id=deal.id, enrollment_id=e.id, step=step, intended_for=e.email, delivered_to=to,
                   test=not live, at=at))
        s.commit()
        sent += 1
        remaining -= 1
    return sent


def recover_stuck(s) -> None:
    """After a restart, anything caught mid-send is set aside rather than resent."""
    for e in s.scalars(select(Enrollment).where(Enrollment.claimed.is_(True))):
        e.claimed, e.state = False, "stuck"
        e.note = "The app restarted during a send. Check Sent mail, then retry or stop."
    s.commit()


def tick(factory, services, at: datetime | None = None) -> None:
    """One pass of the engine. Runs every ten minutes; a pass never overlaps the previous one."""
    if not _tick_lock.acquire(blocking=False):
        return
    try:
        at = at or utcnow()
        with factory() as s:
            for deal_id in s.scalars(select(Deal.id).where(Deal.campaign_state == "live")).all():
                try:
                    check_threads(s, services, s.get(Deal, deal_id), at)
                except Exception:
                    s.rollback()
            try:
                send_due(s, services, at)
            except Exception:
                s.rollback()
    finally:
        _tick_lock.release()
