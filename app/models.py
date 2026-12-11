from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# One status per firm per deal. Nothing can sit outside these.
STATUSES = [
    ("queued", "Queued"),
    ("in_sequence", "In Sequence"),
    ("interested", "Interested"),
    ("pass", "Pass"),
    ("needs_review", "Needs Your Review"),
    ("no_response", "No Response"),
    ("do_not_contact", "Do Not Contact"),
]
STATUS_LABELS = dict(STATUSES)


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Company(Base):
    """Copy of an Attio company. Attio stays the source of truth; `no_escalate` is the app's own."""

    __tablename__ = "companies"
    id: Mapped[str] = mapped_column(String, primary_key=True)  # Attio record id
    name: Mapped[str] = mapped_column(String, default="")
    domains: Mapped[list] = mapped_column(JSON, default=list)
    asset_types: Mapped[list] = mapped_column(JSON, default=list)
    capital_strategies: Mapped[list] = mapped_column(JSON, default=list)
    target_locations: Mapped[list] = mapped_column(JSON, default=list)
    markets: Mapped[list] = mapped_column(JSON, default=list)
    check_min: Mapped[float | None] = mapped_column(Float, nullable=True)  # $MM, as in Attio
    check_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    lp_equity: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    pref_mezz: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ground_up: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    existing_asset: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    no_escalate: Mapped[bool] = mapped_column(Boolean, default=False)
    # Free text the ranking reads. Columns added after stage 1 are nullable so old rows stay valid.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    deal_history: Mapped[str | None] = mapped_column(Text, nullable=True)
    people: Mapped[list["Person"]] = relationship(back_populates="company")


class Person(Base):
    __tablename__ = "people"
    id: Mapped[str] = mapped_column(String, primary_key=True)  # Attio record id
    company_id: Mapped[str | None] = mapped_column(ForeignKey("companies.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String, default="")
    first_name: Mapped[str] = mapped_column(String, default="")
    emails: Mapped[list] = mapped_column(JSON, default=list)
    phones: Mapped[list] = mapped_column(JSON, default=list)
    job_title: Mapped[str] = mapped_column(String, default="")
    seniority_tier: Mapped[str] = mapped_column(String, default="")
    function: Mapped[str] = mapped_column(String, default="")
    contact_source: Mapped[str] = mapped_column(String, default="")
    last_email_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    company: Mapped[Company | None] = relationship(back_populates="people")


class Deal(Base):
    __tablename__ = "deals"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    asset_type: Mapped[str] = mapped_column(String, default="")
    check_size: Mapped[float | None] = mapped_column(Float, nullable=True)  # $MM
    location: Mapped[str] = mapped_column(String, default="")
    market: Mapped[str] = mapped_column(String, default="")
    capital_type: Mapped[str] = mapped_column(String, default="")  # "LP Equity" | "Pref/Mezz" | ""
    build_type: Mapped[str] = mapped_column(String, default="")  # "Ground Up" | "Existing Asset" | ""
    notes: Mapped[str] = mapped_column(Text, default="")  # the deal description
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    sponsor_email: Mapped[str | None] = mapped_column(String, nullable=True)
    sponsor_domain: Mapped[str | None] = mapped_column(String, nullable=True)
    granola_url: Mapped[str | None] = mapped_column(String, nullable=True)
    granola_note_id: Mapped[str | None] = mapped_column(String, nullable=True)  # Granola's own id, once found
    granola_title: Mapped[str | None] = mapped_column(String, nullable=True)
    granola_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_error: Mapped[str | None] = mapped_column(Text, nullable=True)  # last Granola/Gmail pull problem
    sources_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    brief: Mapped[str | None] = mapped_column(Text, nullable=True)  # Claude's summary of the deal
    materials_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ranked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rank_state: Mapped[str | None] = mapped_column(String, nullable=True)  # running | error | None
    rank_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The campaign: one subject and three emails, sent in a single thread per contact.
    email_subject: Mapped[str | None] = mapped_column(String, nullable=True)
    email_body_1: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_body_2: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_body_3: Mapped[str | None] = mapped_column(Text, nullable=True)
    campaign_state: Mapped[str | None] = mapped_column(String, nullable=True)  # live | paused | None
    escalation_off: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    launched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    firms: Mapped[list["DealFirm"]] = relationship(back_populates="deal", cascade="all, delete-orphan")
    enrollments: Mapped[list["Enrollment"]] = relationship(back_populates="deal", cascade="all, delete-orphan")
    documents: Mapped[list["Document"]] = relationship(back_populates="deal", cascade="all, delete-orphan")
    threads: Mapped[list["SponsorThread"]] = relationship(cascade="all, delete-orphan")
    rankings: Mapped[list["Ranking"]] = relationship(cascade="all, delete-orphan")

    @property
    def ranking_stale(self) -> bool:
        return bool(self.ranked_at and self.materials_at and self.materials_at > self.ranked_at)


class DealFirm(Base):
    """One company on one deal: its status, and who the app will email first."""

    __tablename__ = "deal_firms"
    __table_args__ = (UniqueConstraint("deal_id", "company_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deals.id"), index=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"), index=True)
    status: Mapped[str] = mapped_column(String, default="queued")
    contact_id: Mapped[str | None] = mapped_column(ForeignKey("people.id"), nullable=True)
    contact_email: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    feedback: Mapped[str | None] = mapped_column(Text, nullable=True)  # goes in the sponsor's status report
    status_source: Mapped[str | None] = mapped_column(String, nullable=True)  # "manual" | "auto"
    reply_key: Mapped[str | None] = mapped_column(String, nullable=True)  # last mailbox reply already sorted
    deal: Mapped[Deal] = relationship(back_populates="firms")
    company: Mapped[Company] = relationship()
    contact: Mapped[Person | None] = relationship()
    enrollments: Mapped[list["Enrollment"]] = relationship(back_populates="firm", cascade="all, delete-orphan",
                                                           order_by="Enrollment.position")


class SyncLog(Base):
    __tablename__ = "sync_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    companies: Mapped[int] = mapped_column(default=0)
    people: Mapped[int] = mapped_column(default=0)


class Document(Base):
    """A file uploaded to a deal. Kept in the database because Railway's disk does not persist."""

    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deals.id"), index=True)
    filename: Mapped[str] = mapped_column(String)
    size: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    text: Mapped[str] = mapped_column(Text, default="")
    warning: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    deal: Mapped[Deal] = relationship(back_populates="documents")


class SponsorThread(Base):
    """An email thread with the deal's sponsor, copied from the mailbox for the ranking to read."""

    __tablename__ = "sponsor_threads"
    __table_args__ = (UniqueConstraint("deal_id", "thread_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deals.id"), index=True)
    thread_id: Mapped[str] = mapped_column(String)
    subject: Mapped[str] = mapped_column(String, default="")
    last_key: Mapped[str] = mapped_column(String, default="")  # id of the newest message seen
    text: Mapped[str] = mapped_column(Text, default="")


class Ranking(Base):
    __tablename__ = "rankings"
    __table_args__ = (UniqueConstraint("deal_id", "company_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deals.id"), index=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"))
    tier: Mapped[str] = mapped_column(String)  # strong | possible | unlikely | unranked
    score: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(Text, default="")


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class AttioWrite(Base):
    """Every change the app makes in Attio, for the activity log and the daily email."""

    __tablename__ = "attio_writes"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    record_name: Mapped[str] = mapped_column(String, default="")
    field: Mapped[str] = mapped_column(String, default="")
    text: Mapped[str] = mapped_column(Text, default="")
    key: Mapped[str] = mapped_column(String, default="", index=True)  # stops the same outcome being written twice
    error: Mapped[str] = mapped_column(String, default="")
    notified: Mapped[bool] = mapped_column(Boolean, default=False)


class Enrollment(Base):
    """One person at one firm receiving a deal's three emails. A firm has up to four, one at a time."""

    __tablename__ = "enrollments"
    id: Mapped[int] = mapped_column(primary_key=True)
    deal_id: Mapped[int] = mapped_column(ForeignKey("deals.id"), index=True)
    firm_id: Mapped[int] = mapped_column(ForeignKey("deal_firms.id"), index=True)
    person_id: Mapped[str | None] = mapped_column(String, nullable=True)
    name: Mapped[str] = mapped_column(String, default="")
    first_name: Mapped[str] = mapped_column(String, default="")
    email: Mapped[str] = mapped_column(String, default="")
    source: Mapped[str] = mapped_column(String, default="main")  # main | attio | apollo | referral
    position: Mapped[int] = mapped_column(Integer, default=1)  # 1 = main contact, 2-4 = escalations
    # active: emails still going or waiting out the last one. Ends as replied, bounced, exhausted
    # (three emails, no reply), stopped (firm answered or was blocked) or stuck (needs a look).
    state: Mapped[str] = mapped_column(String, default="active", index=True)
    step_sent: Mapped[int] = mapped_column(Integer, default=0)
    next_due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    thread_id: Mapped[str | None] = mapped_column(String, nullable=True)
    rfc_id: Mapped[str | None] = mapped_column(String, nullable=True)  # Message-ID of email 1, for threading
    seen_key: Mapped[str | None] = mapped_column(String, nullable=True)  # last reply already handled
    claimed: Mapped[bool] = mapped_column(Boolean, default=False)  # set just before a send, cleared after
    note: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deal: Mapped[Deal] = relationship(back_populates="enrollments")
    firm: Mapped[DealFirm] = relationship(back_populates="enrollments")


class Sent(Base):
    """Every email the app has sent. Kept even if a deal is archived, for opt-outs and compliance."""

    __tablename__ = "sent"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    deal_id: Mapped[int] = mapped_column(Integer, index=True)
    enrollment_id: Mapped[int] = mapped_column(Integer)
    step: Mapped[int] = mapped_column(Integer)
    intended_for: Mapped[str] = mapped_column(String)
    delivered_to: Mapped[str] = mapped_column(String)  # differs from intended_for in test mode
    test: Mapped[bool] = mapped_column(Boolean, default=False)


class OptOut(Base):
    """Addresses that asked not to be contacted. Checked before every send, whatever Attio says."""

    __tablename__ = "opt_outs"
    email: Mapped[str] = mapped_column(String, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Notice(Base):
    """Things Henry is told about: replies, bounces, cap hits. Emailed and listed on the Activity page."""

    __tablename__ = "notices"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    subject: Mapped[str] = mapped_column(String, default="")
    body: Mapped[str] = mapped_column(Text, default="")


TIERS = [("strong", "Strong"), ("possible", "Possible"), ("unlikely", "Unlikely"), ("unranked", "Not ranked")]
TIER_ORDER = {k: i for i, (k, _) in enumerate(TIERS)}
