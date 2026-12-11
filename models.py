import enum
from datetime import datetime
from typing import Optional, List
from sqlalchemy import (
    String,
    Text,
    DateTime,
    Integer,
    ForeignKey,
    Enum as SAEnum,
    func
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class ContactType(str, enum.Enum):
    HR = "hr"
    PROFESSOR = "professor"


class ContactStatus(str, enum.Enum):
    NEW = "new"
    DRAFTED = "drafted"
    DRAFT_FAILED = "draft_failed"
    APPROVED = "approved"
    SENT = "sent"
    REPLIED = "replied"
    BOUNCED = "bounced"
    DO_NOT_CONTACT = "do_not_contact"


class ReplyClassification(str, enum.Enum):
    INTERESTED = "interested"
    DECLINED = "declined"
    REDIRECTED = "redirected"
    AUTO_REPLY = "auto_reply"


class ContactOutcome(str, enum.Enum):
    NO_REPLY = "no_reply"
    REPLIED = "replied"
    INTERESTED = "interested"
    INTERVIEW = "interview"


class Contact(Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    organization: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    role: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    type: Mapped[ContactType] = mapped_column(
        SAEnum(ContactType, native_enum=False, values_callable=lambda obj: [e.value for e in obj]),
        nullable=False
    )
    research_area_or_team: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    status: Mapped[ContactStatus] = mapped_column(
        SAEnum(ContactStatus, native_enum=False, values_callable=lambda obj: [e.value for e in obj]),
        default=ContactStatus.NEW,
        nullable=False,
        index=True
    )
    draft_subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    draft_body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    variant: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, index=True)
    outcome: Mapped[ContactOutcome] = mapped_column(
        SAEnum(ContactOutcome, native_enum=False, values_callable=lambda obj: [e.value for e in obj]),
        default=ContactOutcome.NO_REPLY,
        nullable=False
    )
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    followup_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False
    )

    replies: Mapped[List["Reply"]] = relationship("Reply", back_populates="contact", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Contact(id={self.id}, name='{self.name}', email='{self.email}', status='{self.status.value}')>"


class Reply(Base):
    __tablename__ = "replies"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    thread_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    sender: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    classification: Mapped[Optional[ReplyClassification]] = mapped_column(
        SAEnum(ReplyClassification, native_enum=False, values_callable=lambda obj: [e.value for e in obj]),
        nullable=True
    )
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    contact: Mapped["Contact"] = relationship("Contact", back_populates="replies")

    def __repr__(self) -> str:
        return f"<Reply(id={self.id}, contact_id={self.contact_id}, classification='{self.classification}')>"
