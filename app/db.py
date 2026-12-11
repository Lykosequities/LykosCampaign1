from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from . import config
from .models import Base


def add_missing_columns(engine) -> None:
    """create_all only makes new tables. This adds columns introduced since a table was first created."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    kind = col.type.compile(dialect=engine.dialect)
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {kind}'))


def make_session_factory(url: str | None = None):
    url = url or config.database_url()
    kwargs = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}
    engine = create_engine(url, **kwargs)
    add_missing_columns(engine)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
