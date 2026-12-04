from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def normalise_url(url: str) -> str:
    """Accept the URL shape hosts hand you (`postgres://…`, or a plain
    `postgresql://…` from Neon/Render) and use the psycopg 3 driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _engine_for(url: str):
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        # Hosted Postgres (Neon/Render) drops idle connections: check them first
        # rather than handing a dead socket to a request.
        kwargs.update(pool_pre_ping=True, pool_recycle=300)
    return create_engine(url, **kwargs)


engine = _engine_for(normalise_url(get_settings().database_url))
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """For scripts/jobs: commit or rollback automatically."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def create_all() -> None:
    """Create tables directly (tests / first-run convenience). Production uses Alembic."""
    from app import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(bind=engine)
