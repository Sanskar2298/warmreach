import base64
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

import cli
from database import init_db
from drafter import build_draft_prompt
from experiments import (
    VARIANTS_PATH,
    assign_variant_for_contact,
    compute_variant_report,
    get_variant_counts,
    load_variants,
)
from models import Base, Contact, ContactOutcome, ContactStatus, ContactType


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


@pytest.fixture
def sample_variants():
    return {
        "A": {"name": "Short & Question-First", "prompt_instructions": "Lead with a question."},
        "B": {"name": "Project-First", "prompt_instructions": "Lead with a project."},
        "C": {"name": "Longer with Specific Ask", "prompt_instructions": "End with a 15-min call ask."},
    }


def test_load_variants_yaml():
    variants = load_variants(VARIANTS_PATH)
    assert set(variants.keys()) == {"A", "B", "C"}
    for key, cfg in variants.items():
        assert cfg.get("name")
        assert cfg.get("prompt_instructions")


def test_assign_variant_deterministic_and_sticky(sample_variants):
    c1 = Contact(name="Alice", email="alice@example.com", type=ContactType.HR, status=ContactStatus.NEW)
    c2 = Contact(name="Alice", email="ALICE@example.com", type=ContactType.HR, status=ContactStatus.NEW)

    chosen_1 = assign_variant_for_contact(c1, sample_variants, counts={"A": 0, "B": 0, "C": 0})
    chosen_2 = assign_variant_for_contact(c2, sample_variants, counts={"A": 0, "B": 0, "C": 0})
    assert chosen_1 == chosen_2
    assert chosen_1 in sample_variants

    # Sticky: once assigned on contact, subsequent calls with skewed counts never change it
    other_counts = {k: (100 if k == chosen_1 else 0) for k in sample_variants}
    assert assign_variant_for_contact(c1, sample_variants, counts=other_counts) == chosen_1


def test_assign_variant_balanced(db_session, sample_variants):
    contacts = [
        Contact(
            name=f"Person {i}",
            email=f"person{i}@example.com",
            type=ContactType.HR,
            status=ContactStatus.NEW,
        )
        for i in range(9)
    ]
    db_session.add_all(contacts)
    db_session.commit()

    counts = get_variant_counts(db_session, sample_variants.keys())
    for c in contacts:
        assign_variant_for_contact(c, sample_variants, session=db_session, counts=counts)
    db_session.commit()

    final_counts = get_variant_counts(db_session, sample_variants.keys())
    assert final_counts == {"A": 3, "B": 3, "C": 3}

    # Add 10th contact: remains balanced (diff <= 1)
    extra = Contact(
        name="Person 10",
        email="person10@example.com",
        type=ContactType.PROFESSOR,
        status=ContactStatus.NEW,
    )
    db_session.add(extra)
    assign_variant_for_contact(extra, sample_variants, session=db_session, counts=final_counts)
    db_session.commit()

    after_10 = get_variant_counts(db_session, sample_variants.keys())
    assert sum(after_10.values()) == 10
    assert max(after_10.values()) - min(after_10.values()) <= 1


def test_build_draft_prompt_with_variant(sample_variants):
    contact = Contact(
        name="Dr. Ada Lovelace",
        email="ada@example.com",
        organization="Analytical Engine Lab",
        type=ContactType.PROFESSOR,
        status=ContactStatus.NEW,
    )
    profile = {
        "name": "Sanskar",
        "degree": "B.Tech ECE",
        "skills": ["Python", "C++"],
        "projects": [{"name": "Warmreach", "description": "Outreach CLI"}],
        "internship_goal": "Summer Internship",
    }
    prompt = build_draft_prompt(contact, profile, variant_config=sample_variants["B"])
    assert "Variant Strategy (Project-First)" in prompt
    assert "Lead with a project." in prompt
    assert "130 words" in prompt


def test_mark_outcome_cli_command(db_session):
    contact = Contact(
        name="Bob",
        email="bob@example.com",
        type=ContactType.HR,
        status=ContactStatus.SENT,
        variant="A",
        sent_at=datetime(2026, 11, 10, 12, 0, 0),
    )
    db_session.add(contact)
    db_session.commit()

    @contextmanager
    def mock_get_session():
        yield db_session

    runner = CliRunner()
    with patch("cli.init_db"), patch("cli.get_session", mock_get_session):
        result = runner.invoke(cli.app, ["mark-outcome", "bob@example.com", "interview"])
        assert result.exit_code == 0
        assert "interview" in result.output.lower()

        db_session.refresh(contact)
        assert contact.outcome == ContactOutcome.INTERVIEW
        assert contact.status == ContactStatus.REPLIED

        bad_res = runner.invoke(cli.app, ["mark-outcome", "bob@example.com", "bogus"])
        assert bad_res.exit_code == 1


def test_sync_replies_updates_outcome(db_session):
    from reply_detector import sync_replies_for_contacts

    c_interested = Contact(
        name="Alice",
        email="alice@example.com",
        type=ContactType.HR,
        status=ContactStatus.SENT,
        variant="A",
        sent_at=datetime(2026, 11, 10, 10, 0, 0),
    )
    c_declined = Contact(
        name="Carl",
        email="carl@example.com",
        type=ContactType.HR,
        status=ContactStatus.SENT,
        variant="B",
        sent_at=datetime(2026, 11, 10, 10, 0, 0),
    )
    db_session.add_all([c_interested, c_declined])
    db_session.commit()

    body_1 = base64.urlsafe_b64encode(b"Let's chat next week!").decode("utf-8")
    body_2 = base64.urlsafe_b64encode(b"Sorry, no openings right now.").decode("utf-8")

    mock_gmail = MagicMock()
    mock_gmail.users().messages().list().execute.side_effect = [
        {"messages": [{"id": "m1"}]},
        {"messages": []},
        {"messages": [{"id": "m2"}]},
        {"messages": []},
    ]
    mock_gmail.users().messages().get().execute.side_effect = [
        {
            "id": "m1",
            "threadId": "t1",
            "payload": {
                "headers": [{"name": "From", "value": "alice@example.com"}],
                "body": {"data": body_1},
            },
        },
        {
            "id": "m2",
            "threadId": "t2",
            "payload": {
                "headers": [{"name": "From", "value": "carl@example.com"}],
                "body": {"data": body_2},
            },
        },
    ]

    mock_llm = MagicMock()
    mock_llm.generate.side_effect = ["LABEL: interested", "LABEL: declined"]

    replied, bounced, skipped = sync_replies_for_contacts(db_session, mock_gmail, mock_llm)
    assert (replied, bounced, skipped) == (2, 0, 0)
    db_session.refresh(c_interested)
    db_session.refresh(c_declined)
    assert c_interested.outcome == ContactOutcome.INTERESTED
    assert c_declined.outcome == ContactOutcome.REPLIED


def test_report_raw_counts_rates_and_small_sample_warning(db_session, sample_variants):
    # Variant A: 4 sent, 2 replies (1 interested, 1 interview -> 2 interested total, 1 interview) -> 50.0%
    # Variant B: 2 sent, 1 reply (declined/replied, 0 interested) -> 50.0%
    # Variant C: 1 sent, 0 replies -> 0.0%
    contacts = [
        Contact(name="A1", email="a1@ex.com", type=ContactType.HR, status=ContactStatus.REPLIED, variant="A", outcome=ContactOutcome.INTERESTED, sent_at=datetime.now()),
        Contact(name="A2", email="a2@ex.com", type=ContactType.HR, status=ContactStatus.REPLIED, variant="A", outcome=ContactOutcome.INTERVIEW, sent_at=datetime.now()),
        Contact(name="A3", email="a3@ex.com", type=ContactType.HR, status=ContactStatus.SENT, variant="A", outcome=ContactOutcome.NO_REPLY, sent_at=datetime.now()),
        Contact(name="A4", email="a4@ex.com", type=ContactType.HR, status=ContactStatus.SENT, variant="A", outcome=ContactOutcome.NO_REPLY, sent_at=datetime.now()),
        Contact(name="B1", email="b1@ex.com", type=ContactType.HR, status=ContactStatus.REPLIED, variant="B", outcome=ContactOutcome.REPLIED, sent_at=datetime.now()),
        Contact(name="B2", email="b2@ex.com", type=ContactType.HR, status=ContactStatus.SENT, variant="B", outcome=ContactOutcome.NO_REPLY, sent_at=datetime.now()),
        Contact(name="C1", email="c1@ex.com", type=ContactType.HR, status=ContactStatus.SENT, variant="C", outcome=ContactOutcome.NO_REPLY, sent_at=datetime.now()),
        # Drafted but never sent -> should NOT be counted in sent
        Contact(name="C2", email="c2@ex.com", type=ContactType.HR, status=ContactStatus.DRAFTED, variant="C", outcome=ContactOutcome.NO_REPLY),
    ]
    db_session.add_all(contacts)
    db_session.commit()

    rows, small = compute_variant_report(db_session, variants=sample_variants)
    assert small is True
    by_var = {r["variant"]: r for r in rows}

    assert by_var["A"]["sent"] == 4
    assert by_var["A"]["replies"] == 2
    assert by_var["A"]["reply_rate"] == pytest.approx(50.0)
    assert by_var["A"]["interested"] == 2
    assert by_var["A"]["interview"] == 1

    assert by_var["B"]["sent"] == 2
    assert by_var["B"]["replies"] == 1
    assert by_var["B"]["interested"] == 0

    assert by_var["C"]["sent"] == 1
    assert by_var["C"]["replies"] == 0

    @contextmanager
    def mock_get_session():
        yield db_session

    runner = CliRunner()
    with patch("cli.init_db"), patch("cli.get_session", mock_get_session):
        res = runner.invoke(cli.app, ["report"])
        assert res.exit_code == 0
        assert "sample too small to conclude anything." in res.output.lower()
        assert "statistically significant" not in res.output.lower()
        assert "50.0%" in res.output


def test_report_no_warning_when_all_variants_have_30_or_more(db_session, sample_variants):
    contacts = []
    for v in ("A", "B", "C"):
        for i in range(30):
            contacts.append(
                Contact(
                    name=f"{v}{i}",
                    email=f"{v.lower()}{i}@ex.com",
                    type=ContactType.HR,
                    status=ContactStatus.SENT,
                    variant=v,
                    outcome=ContactOutcome.NO_REPLY,
                    sent_at=datetime.now(),
                )
            )
    db_session.add_all(contacts)
    db_session.commit()

    rows, small = compute_variant_report(db_session, variants=sample_variants)
    assert small is False
    assert all(r["sent"] == 30 for r in rows)


def test_database_migration_adds_variant_and_outcome_columns():
    engine = create_engine("sqlite:///:memory:", echo=False)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name VARCHAR(255) NOT NULL,
                    email VARCHAR(255) NOT NULL UNIQUE,
                    type VARCHAR(50) NOT NULL,
                    status VARCHAR(50) NOT NULL
                )
                """
            )
        )
    init_db(target_engine=engine)
    cols = {col["name"] for col in inspect(engine).get_columns("contacts")}
    assert "variant" in cols
    assert "outcome" in cols
