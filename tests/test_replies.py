import base64
from datetime import datetime
from unittest.mock import MagicMock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, Contact, ContactType, ContactStatus, Reply, ReplyClassification
from reply_detector import (
    parse_classification_label,
    is_bounce_message,
    extract_email_body_and_headers,
    sync_replies_for_contacts,
    classify_reply_text
)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


def test_parse_classification_label():
    # Strict LABEL: output
    assert parse_classification_label("LABEL: interested") == ReplyClassification.INTERESTED
    assert parse_classification_label("LABEL: declined") == ReplyClassification.DECLINED
    assert parse_classification_label("LABEL: redirected") == ReplyClassification.REDIRECTED
    assert parse_classification_label("LABEL: auto_reply") == ReplyClassification.AUTO_REPLY

    # Case variations and free text
    assert parse_classification_label("interested - we would love to chat") == ReplyClassification.INTERESTED
    assert parse_classification_label("Declined. Unfortunately we have no openings") == ReplyClassification.DECLINED
    assert parse_classification_label("Redirected: please reach out to recruiter@firm.com") == ReplyClassification.REDIRECTED
    assert parse_classification_label("auto_reply out of office") == ReplyClassification.AUTO_REPLY

    # Fallback default
    assert parse_classification_label("") == ReplyClassification.INTERESTED


def test_is_bounce_message():
    # Mailer daemon sender
    assert is_bounce_message("mailer-daemon@googlemail.com", "Delivery Status Notification (Failure)", "550 User unknown") is True
    assert is_bounce_message("postmaster@domain.com", "Undelivered Mail", "Address rejected") is True

    # Subject indicator
    assert is_bounce_message("system@server.com", "Mail delivery failed: returning message to sender", "Error") is True

    # Regular email
    assert is_bounce_message("professor@stanford.edu", "Re: Internship Inquiry", "Hello Sanskar, let's talk.") is False


def test_extract_email_body_and_headers():
    encoded_body = base64.urlsafe_b64encode(b"Hi Sanskar, let's set up an interview.").decode("utf-8")
    sample_payload = {
        "payload": {
            "headers": [
                {"name": "From", "value": "Prof Alan <alan@example.com>"},
                {"name": "Subject", "value": "Re: Internship Inquiry"},
                {"name": "Date", "value": "Tue, 17 Nov 2026 10:00:00 +0000"}
            ],
            "body": {
                "data": encoded_body
            }
        }
    }
    from_h, subj_h, body_text, rec_date = extract_email_body_and_headers(sample_payload)
    assert "alan@example.com" in from_h
    assert subj_h == "Re: Internship Inquiry"
    assert "set up an interview" in body_text
    assert isinstance(rec_date, datetime)


def test_sync_replies_detects_reply_and_classifies(db_session):
    contact = Contact(
        name="Elena Rostova",
        email="elena@example.com",
        type=ContactType.HR,
        status=ContactStatus.SENT,
        sent_at=datetime(2026, 11, 10, 10, 0, 0)
    )
    db_session.add(contact)
    db_session.commit()

    encoded_reply = base64.urlsafe_b64encode(b"Hi Sanskar, I would love to discuss an internship. When are you free?").decode("utf-8")

    # Mock Gmail API
    mock_gmail = MagicMock()
    # messages().list() returns 1 reply message id
    mock_gmail.users().messages().list().execute.side_effect = [
        {"messages": [{"id": "reply_msg_001"}]},  # from:elena@example.com
        {"messages": []}                          # bounce query
    ]
    # messages().get() returns message details
    mock_gmail.users().messages().get().execute.return_value = {
        "id": "reply_msg_001",
        "threadId": "thread_123",
        "snippet": "I would love to discuss an internship",
        "payload": {
            "headers": [
                {"name": "From", "value": "Elena Rostova <elena@example.com>"},
                {"name": "Subject", "value": "Re: Software Engineering Internship"},
                {"name": "Date", "value": "Tue, 17 Nov 2026 12:00:00 +0000"}
            ],
            "body": {"data": encoded_reply}
        }
    }

    # Mock LLM
    mock_llm = MagicMock()
    mock_llm.generate.return_value = "LABEL: interested"

    replied_count, bounced_count, skipped = sync_replies_for_contacts(
        session=db_session,
        gmail_service=mock_gmail,
        llm=mock_llm
    )

    assert replied_count == 1
    assert bounced_count == 0
    assert skipped == 0

    db_session.refresh(contact)
    assert contact.status == ContactStatus.REPLIED

    reply_entry = db_session.query(Reply).filter_by(message_id="reply_msg_001").first()
    assert reply_entry is not None
    assert reply_entry.contact_id == contact.id
    assert reply_entry.classification == ReplyClassification.INTERESTED
    assert "love to discuss" in reply_entry.body


def test_sync_replies_is_idempotent(db_session):
    contact = Contact(
        name="Elena Rostova",
        email="elena@example.com",
        type=ContactType.HR,
        status=ContactStatus.SENT,
        sent_at=datetime(2026, 11, 10, 10, 0, 0)
    )
    db_session.add(contact)
    db_session.commit()

    encoded_reply = base64.urlsafe_b64encode(b"Hi Sanskar, unfortunately we have no openings.").decode("utf-8")
    mock_gmail = MagicMock()
    mock_gmail.users().messages().list().execute.return_value = {"messages": [{"id": "reply_msg_002"}]}
    mock_gmail.users().messages().get().execute.return_value = {
        "id": "reply_msg_002",
        "threadId": "thread_456",
        "payload": {
            "headers": [
                {"name": "From", "value": "Elena <elena@example.com>"},
                {"name": "Subject", "value": "Re: Opportunity"},
                {"name": "Date", "value": "Tue, 17 Nov 2026 12:00:00 +0000"}
            ],
            "body": {"data": encoded_reply}
        }
    }

    mock_llm = MagicMock()
    mock_llm.generate.return_value = "LABEL: declined"

    # First run
    r1, b1, s1 = sync_replies_for_contacts(db_session, mock_gmail, mock_llm)
    assert r1 == 1

    # Second run with same message in Gmail
    mock_gmail.users().messages().list().execute.return_value = {"messages": [{"id": "reply_msg_002"}]}
    r2, b2, s2 = sync_replies_for_contacts(db_session, mock_gmail, mock_llm)

    assert r2 == 0
    assert s2 == 1  # Exactly skipped because it was already recorded

    # Ensure no duplicate entries created in replies table
    all_replies = db_session.query(Reply).filter_by(message_id="reply_msg_002").all()
    assert len(all_replies) == 1
    assert all_replies[0].classification == ReplyClassification.DECLINED


def test_sync_replies_detects_bounce(db_session):
    contact = Contact(
        name="Invalid Contact",
        email="invalid@example.com",
        type=ContactType.HR,
        status=ContactStatus.SENT,
        sent_at=datetime(2026, 11, 10, 10, 0, 0)
    )
    db_session.add(contact)
    db_session.commit()

    encoded_bounce = base64.urlsafe_b64encode(b"550 5.1.1 The email account that you tried to reach does not exist.").decode("utf-8")

    mock_gmail = MagicMock()
    # messages().list() returns: no reply from user, but 1 bounce msg
    mock_gmail.users().messages().list().execute.side_effect = [
        {"messages": []},  # from:invalid@example.com
        {"messages": [{"id": "bounce_msg_999"}]}  # bounce search query
    ]
    mock_gmail.users().messages().get().execute.return_value = {
        "id": "bounce_msg_999",
        "payload": {
            "headers": [
                {"name": "From", "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
                {"name": "Subject", "value": "Delivery Status Notification (Failure)"},
                {"name": "Date", "value": "Tue, 17 Nov 2026 12:00:00 +0000"}
            ],
            "body": {"data": encoded_bounce}
        }
    }

    mock_llm = MagicMock()

    replied, bounced, skipped = sync_replies_for_contacts(db_session, mock_gmail, mock_llm)
    assert bounced == 1
    assert replied == 0

    db_session.refresh(contact)
    assert contact.status == ContactStatus.BOUNCED
