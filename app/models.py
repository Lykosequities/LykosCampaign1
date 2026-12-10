from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String, Text, UniqueConstraint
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
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    firms: Mapped[list["DealFirm"]] = relationship(back_populates="deal", cascade="all, delete-orphan")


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
    deal: Mapped[Deal] = relationship(back_populates="firms")
    company: Mapped[Company] = relationship()
    contact: Mapped[Person | None] = relationship()


class SyncLog(Base):
    __tablename__ = "sync_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    companies: Mapped[int] = mapped_column(default=0)
    people: Mapped[int] = mapped_column(default=0)
