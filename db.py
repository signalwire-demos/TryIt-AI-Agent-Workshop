from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

SessionLocal: sessionmaker | None = None


def normalize_url(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


def init_db(database_url: str) -> sessionmaker:
    global SessionLocal
    from models import Base
    url = normalize_url(database_url)
    is_sqlite = database_url.startswith("sqlite")
    # pool_pre_ping: managed Postgres drops idle connections; a long-lived
    # Reserved VM must detect and replace stale ones instead of erroring.
    kwargs = ({"connect_args": {"check_same_thread": False}} if is_sqlite
              else {"pool_pre_ping": True, "pool_recycle": 300})
    engine = create_engine(url, **kwargs)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    return SessionLocal
