from contextlib import contextmanager
from typing import Generator
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker, Session
from config import settings
from models import Base

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in settings.DATABASE_URL else {},
    echo=False
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _migrate_contacts_columns(eng) -> None:
    """Safely add new Stage 9 columns to existing SQLite contacts table if missing."""
    inspector = inspect(eng)
    if "contacts" not in inspector.get_table_names():
        return
    existing_cols = {col["name"] for col in inspector.get_columns("contacts")}
    with eng.begin() as conn:
        if "variant" not in existing_cols:
            conn.execute(text("ALTER TABLE contacts ADD COLUMN variant VARCHAR(50)"))
        if "outcome" not in existing_cols:
            conn.execute(text("ALTER TABLE contacts ADD COLUMN outcome VARCHAR(50) NOT NULL DEFAULT 'no_reply'"))


def init_db(target_engine=None) -> None:
    """Initialize database schema."""
    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    _migrate_contacts_columns(eng)


@contextmanager
def get_session(custom_sessionmaker=None) -> Generator[Session, None, None]:
    """Provide a transactional database session."""
    factory = custom_sessionmaker or SessionLocal
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
