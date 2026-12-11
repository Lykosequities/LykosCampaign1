from datetime import date, datetime, timezone

import httpx
from sqlalchemy import select

from app import engine
from app.calendar_rules import ET, add_business_days, due_after, in_window
from app.models import Company, Deal, DealFirm, Enrollment, Notice, OptOut, Person, Sent
from conftest import ATTIO_WRITES


def at(day, hour=21, minute=30):
    """A UTC time in December 2026. 21:30 UTC is 4:30pm Eastern, inside the sending window."""
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


def tick(client, moment):
    engine.tick(client.app.state.factory, client.app.state.services, moment)


def firm_of(s, company_id):
    return s.scalars(select(DealFirm).where(DealFirm.company_id == company_id)).one()


def setup(client, companies=("c1",), **templates):
    client.post("/sync")
    client.post("/deals", data={"name": "Metairie", "asset_type": "Multifamily"})
    client.post("/deals/1/select", data={"company": list(companies)})
    client.post("/settings", data={"signature": "Henry S. Chow\nLykos Equities"})
    client.post("/deals/1/campaign", data={"email_subject": "{deal} equity", "email_body_1": "Hi {first_name}, one for {firm}.",
                                           "email_body_2": "Following up, {first_name}.", "email_body_3": "Last note on {deal}.", **templates})


def test_business_days_skip_weekends_and_holidays():
    assert add_business_days(date(2026, 12, 18), 2) == date(2026, 12, 22)  # Fri -> Tue
    assert add_business_days(date(2026, 12, 23), 2) == date(2026, 12, 28)  # skips Christmas and the weekend
    assert in_window(at(14, 15)) and not in_window(at(14, 23)) and not in_window(at(12, 17)) and not in_window(at(25, 17))
    for seed in range(60):
        local = due_after(at(14), 2, seed).astimezone(ET)
        assert local.date() == date(2026, 12, 16) and 9 <= local.hour < 17


def test_launch_needs_emails_written_and_a_connected_mailbox(client, factory):
    client.post("/sync")
    client.post("/deals", data={"name": "Metairie"})
    client.post("/deals/1/select", data={"company": ["c1"]})
    assert "Write+the+subject" in client.post("/deals/1/launch").headers["location"].replace("%20", "+")
    assert factory().query(Enrollment).count() == 0


def test_three_emails_in_one_thread_in_test_mode(client, factory, fakes):
    setup(client)
    assert "TEST MODE" in client.post("/deals/1/launch").headers["location"].replace("%20", " ")
    out = fakes["gmail"].outbox
    tick(client, at(12, 17))  # Saturday: nothing sends
    tick(client, at(14, 2))  # Monday 9pm the night before: outside the window
    assert out == []
    tick(client, at(14, 15))
    assert len(out) == 1
    first = out[0]
    assert first["to"] == "henry@lykosequities.com"  # test mode never emails the recipient
    assert first["subject"] == "[TEST for bob@alpha.com] Metairie equity"
    assert first["body"] == "Hi Bob, one for Alpha Capital.\n\nHenry S. Chow\nLykos Equities"
    tick(client, at(15))  # one business day later: too early
    assert len(out) == 1
    tick(client, at(16))
    tick(client, at(16, 21, 40))  # a second pass the same day must not send again
    assert len(out) == 2 and out[1]["subject"].endswith("Re: Metairie equity")
    assert out[1]["thread_id"] == first["thread_id"] and out[1]["reply_to"] == "<rfc1@mail>"
    tick(client, at(18))
    assert len(out) == 3 and out[2]["body"].startswith("Last note on Metairie.")
    s = factory()
    assert [(x.step, x.intended_for, x.delivered_to, x.test) for x in s.scalars(select(Sent))] == [
        (n, "bob@alpha.com", "henry@lykosequities.com", True) for n in (1, 2, 3)]
    assert firm_of(s, "c1").status == "in_sequence"
    page = client.get("/deals/1/campaign").text
    assert "Test mode." in page and "Bob Recent" in page and "3 of 3" in page


def test_live_mode_needs_the_typed_confirmation_then_sends_to_the_recipient(client, factory, fakes):
    setup(client)
    client.post("/settings/mode", data={"mode": "live", "confirm": "yes"})
    assert not engine.is_live(factory())
    client.post("/settings/mode", data={"mode": "live", "confirm": "SEND LIVE"})
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    assert fakes["gmail"].outbox[0]["to"] == "bob@alpha.com" and fakes["gmail"].outbox[0]["subject"] == "Metairie equity"
    assert "Live sending is ON" in client.get("/deals/1/campaign").text


def test_daily_cap_and_spread(client, factory, fakes, monkeypatch):
    setup(client, companies=("c1", "c2"))
    monkeypatch.setenv("DAILY_CAP", "1")
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    tick(client, at(14, 16))
    assert len(fakes["gmail"].outbox) == 1  # cap reached; the second firm waits for tomorrow
    tick(client, at(15, 15))
    assert len(fakes["gmail"].outbox) == 2


def test_reply_stops_the_firm_and_sets_status(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    fakes["gmail"].reply("T1", "Bob <bob@alpha.com>", "Please send the package")
    tick(client, at(14, 16))
    s = factory()
    firm = firm_of(s, "c1")
    assert (firm.status, firm.feedback) == ("interested", "Asked for the package.")
    assert s.scalars(select(Enrollment)).one().state == "replied"
    tick(client, at(16))
    tick(client, at(18))
    assert len(fakes["gmail"].outbox) == 1  # no follow-ups after a reply
    assert any("Reply from Alpha Capital" in n.subject for n in s.scalars(select(Notice)))
    assert any("Reply from Alpha Capital" in subject for _, subject, _ in fakes["gmail"].sent)
    assert "Metairie: Interested. Asked for the package." in ATTIO_WRITES[-1][1]["deal_history"]


def test_bounce_escalates_at_once_in_seniority_order(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    fakes["gmail"].reply("T1", "Mail Delivery Subsystem <mailer-daemon@googlemail.com>", "Address not found")
    tick(client, at(14, 16))
    s = factory()
    rows = s.scalars(select(Enrollment).order_by(Enrollment.position)).all()
    assert [(e.name, e.state, e.source) for e in rows] == [("Bob Recent", "bounced", "main"), ("Ann Old", "active", "attio")]
    assert fakes["gmail"].outbox[-1]["subject"].startswith("[TEST for ann@alpha.com]")  # sent in the same pass, new thread
    assert fakes["gmail"].outbox[-1]["thread_id"] != "T1"
    assert firm_of(s, "c1").status == "in_sequence"


def run_silent_sequence(client, start_day):
    """Tick through the business days a full unanswered sequence takes. Returns the next free day."""
    days = [d for d in range(start_day, 32) if date(2026, 12, d).weekday() < 5 and d != 25]
    for d in days[:7]:
        tick(client, at(d))
    return days[7] if len(days) > 7 else None


def test_silence_escalates_through_attio_then_apollo_then_stops_at_the_cap(client, factory, fakes):
    fakes["apollo"].people = [
        dict(id="a1", first_name="Lee", name="Lee Law", title="Associate General Counsel", email="lee@alpha.com"),
        dict(id="a2", first_name="Uma", name="Uma Unverified", title="Director, Acquisitions", email="uma@alpha.com", verified=False),
        dict(id="a3", first_name="Val", name="Val Vp", title="Vice President, Investments", email="val@alpha.com"),
    ]
    setup(client)
    client.post("/deals/1/launch")
    from app import calendar_rules
    day = datetime(2026, 12, 14, 21, 30, tzinfo=timezone.utc)
    for _ in range(40):  # forty business days of silence
        engine.tick(client.app.state.factory, client.app.state.services, day)
        nxt = calendar_rules.add_business_days(day.astimezone(ET).date(), 1)
        day = datetime(nxt.year, nxt.month, nxt.day, 21, 30, tzinfo=timezone.utc)
    s = factory()
    rows = s.scalars(select(Enrollment).order_by(Enrollment.position)).all()
    # Director before Analyst; the lawyer and the Do Not Contact analyst are never chosen; Apollo fills slot four
    assert [(e.name, e.source, e.step_sent, e.state) for e in rows] == [
        ("Bob Recent", "main", 3, "exhausted"), ("Ann Old", "attio", 3, "exhausted"),
        ("Ivy Junior", "attio", 3, "exhausted"), ("Val Vp", "apollo", 3, "exhausted")]
    assert fakes["apollo"].revealed == ["a2", "a3"]  # the lawyer is never revealed; the unverified address is skipped
    assert len(fakes["gmail"].outbox) == 12
    path, values = next(w for w in ATTIO_WRITES if w[0].endswith("/objects/people/records"))
    assert values["email_addresses"] == ["val@alpha.com"] and values["contact_source"] == "Apollo"
    assert values["seniority_tier"] == "VP/SVP" and values["company"][0]["target_record_id"] == "c1"
    assert s.get(Person, "new-person").contact_source == "Apollo"
    assert firm_of(s, "c1").status == "no_response"
    notice = next(n for n in s.scalars(select(Notice)) if "No response from Alpha Capital" in n.subject)
    assert "4 people were tried" in notice.body and "Val Vp (val@alpha.com)" in notice.body
    assert "Call list" in client.get("/deals/1/campaign").text


def test_dont_escalate_toggle_holds_the_firm_to_one_contact(client, factory, fakes):
    setup(client)
    client.post("/deals/1/firms/1/no-escalate")
    client.post("/deals/1/launch")
    for d in (14, 16, 18, 22, 23):
        tick(client, at(d))
    s = factory()
    assert s.query(Enrollment).count() == 1 and len(fakes["gmail"].outbox) == 3
    assert firm_of(s, "c1").status == "no_response"
    assert "Escalation is switched off" in s.scalars(select(Notice)).all()[-1].body


def test_out_of_office_pauses_and_referral_moves_to_the_named_colleague(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    fakes["gmail"].reply("T1", "bob@alpha.com", "I am out of office until Dec 28")
    tick(client, at(14, 16))
    s = factory()
    e = s.scalars(select(Enrollment)).one()
    assert e.state == "active" and "Out of office" in e.note
    tick(client, at(16))
    tick(client, at(18))
    assert len(fakes["gmail"].outbox) == 1  # paused past the normal follow-up days
    tick(client, at(29))
    assert len(fakes["gmail"].outbox) == 2  # resumes the business day after the return date
    fakes["gmail"].reply("T1", "bob@alpha.com", "Not me, talk to Sam")
    tick(client, at(29, 21, 40))
    s = factory()
    rows = s.scalars(select(Enrollment).order_by(Enrollment.position)).all()
    assert [(x.name, x.email, x.source, x.state) for x in rows] == [
        ("Bob Recent", "bob@alpha.com", "main", "replied"), ("Sam Lee", "sam@alpha.com", "referral", "active")]
    assert firm_of(s, "c1").status == "in_sequence"


def test_opt_out_is_remembered_and_blocks_later_sends(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    fakes["gmail"].reply("T1", "Bob <bob@alpha.com>", "unsubscribe me")
    tick(client, at(14, 16))
    s = factory()
    assert s.get(OptOut, "bob@alpha.com") and s.get(Person, "p2").do_not_contact
    assert engine.blocked(s, "bob@alpha.com", None, s.get(Company, "c2")) == "This address opted out"
    client.post("/deals", data={"name": "Second"})
    client.post("/deals/2/select", data={"company": ["c1"]})
    assert s.scalars(select(DealFirm).where(DealFirm.deal_id == 2)).one().contact_id != "p2"  # never picked again


def test_a_send_that_may_have_gone_out_is_never_repeated(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    fakes["gmail"].fail = TimeoutError("network dropped")
    tick(client, at(14, 15))
    fakes["gmail"].fail = None
    tick(client, at(14, 16))
    s = factory()
    e = s.scalars(select(Enrollment)).one()
    assert e.state == "stuck" and fakes["gmail"].outbox == [] and "may or may not" in e.note
    client.post(f"/deals/1/enrollments/{e.id}/retry")
    tick(client, at(14, 17))
    assert len(fakes["gmail"].outbox) == 1


def test_gmail_refusal_retries_later_and_a_restart_mid_send_is_set_aside(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    fakes["gmail"].fail = httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://x"), response=httpx.Response(429))
    tick(client, at(14, 15))
    s = factory()
    e = s.scalars(select(Enrollment)).one()
    assert e.state == "active" and "Send failed (429)" in e.note
    fakes["gmail"].fail = None
    tick(client, at(14, 15, 10))  # too soon
    assert fakes["gmail"].outbox == []
    tick(client, at(14, 16))
    assert len(fakes["gmail"].outbox) == 1
    s = factory()
    e = s.scalars(select(Enrollment)).one()
    e.claimed = True  # as if the app died between claiming and sending
    s.commit()
    engine.recover_stuck(s)
    assert s.scalars(select(Enrollment)).one().state == "stuck"


def test_pause_manual_status_and_archive(client, factory, fakes):
    setup(client, companies=("c1", "c2"))
    client.post("/deals/1/launch")
    client.post("/deals/1/campaign-state", data={"state": "paused"})
    tick(client, at(14, 15))
    assert fakes["gmail"].outbox == []
    client.post("/deals/1/campaign-state", data={"state": "live"})
    tick(client, at(14, 15))
    assert len(fakes["gmail"].outbox) == 2
    s = factory()
    client.post(f"/deals/1/firms/{firm_of(s, 'c1').id}/status", data={"status": "pass"})  # answered by phone
    tick(client, at(16))
    assert [m["subject"] for m in fakes["gmail"].outbox[2:]] == ["[TEST for dan@beta.com] Re: Metairie equity"]
    assert "archived" in client.post("/deals/1/delete", data={"confirm": "Metairie"}).headers["location"]
    s = factory()
    assert s.get(Deal, 1).archived and s.query(Sent).count() == 3
    assert all(e.state != "active" for e in s.scalars(select(Enrollment)))
    assert "Metairie" not in client.get("/").text
    tick(client, at(18))
    assert len(fakes["gmail"].outbox) == 3


def test_do_not_contact_ticked_mid_campaign_stops_the_next_email(client, factory, fakes):
    setup(client)
    client.post("/deals/1/launch")
    tick(client, at(14, 15))
    s = factory()
    s.get(Company, "c1").do_not_contact = True
    s.commit()
    tick(client, at(16))
    s = factory()
    assert len(fakes["gmail"].outbox) == 1 and firm_of(s, "c1").status == "do_not_contact"
    assert s.query(Enrollment).count() == 1
