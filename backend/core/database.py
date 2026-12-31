"""
Database session management for Nova Hub

Handles database initialization and provides session dependencies for FastAPI.
"""

from typing import Generator, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

# Database engine and session factory
engine = None
SessionLocal = None


def init_database(database_url: str) -> any:
    """
    Initialize database connection

    Args:
        database_url: SQLAlchemy database URL (e.g., "sqlite:////path/to/db.db")

    Returns:
        SQLAlchemy engine instance
    """
    global engine, SessionLocal

    connect_args = {}
    if "sqlite" in database_url:
        connect_args["check_same_thread"] = False

    engine = create_engine(database_url, connect_args=connect_args)
    if "sqlite" in database_url:
        event.listen(engine, "connect", sqlite_pragmas)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    return engine


def sqlite_pragmas(dbapi_connection, _record) -> None:
    """What SQLite leaves off on every new connection.

    foreign_keys: without it every REFERENCES and ON DELETE in the schema is
    decoration. WAL: readers (every client poll) no longer wait on a writer (a
    processing run, the retention pass). busy_timeout: a writer waits its turn
    rather than failing with "database is locked".

    Only the hub's own engine. Alembic makes its own, and must not have
    foreign keys on: a batch migration rebuilds a table by dropping it.
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


def get_db() -> Generator[Session, None, None]:
    """
    FastAPI dependency for database sessions

    Yields a database session and ensures it's closed after the request.

    Usage:
        @app.get("/items")
        def get_items(db: Session = Depends(get_db)):
            return db.query(Item).all()
    """
    if SessionLocal is None:
        raise RuntimeError("Database not initialized. Call init_database() first.")

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_session() -> Session:
    """
    Get a database session directly (for non-FastAPI usage)

    Remember to close the session when done!

    Usage:
        db = get_session()
        try:
            # do stuff
        finally:
            db.close()
    """
    if SessionLocal is None:
        raise RuntimeError("Database not initialized. Call init_database() first.")

    return SessionLocal()


# Rows ANALYZE reads per index. Bounded so the pass holds the write lock for a
# fraction of a second even on a DB that no longer fits in the page cache; 400
# rows already put the planner right on prod's 478k-row packets table (#186).
ANALYZE_LIMIT = 1000


def refresh_planner_stats(db: Session) -> None:
    """Give SQLite's query planner current statistics (sqlite_stat1).

    Without them SQLite guesses from the shape of each index, and on prod it
    guessed wrong: a three-column lookup went through a two-column index and
    read every packet a board had ever been sent (#186). The hub runs this at
    startup and daily, because the right plan moves as the tables grow.
    """
    if db.get_bind().dialect.name != "sqlite":
        return
    db.execute(text(f"PRAGMA analysis_limit={ANALYZE_LIMIT}"))
    db.execute(text("ANALYZE"))
    db.commit()


def read_snapshot(db: Session) -> None:
    """Read the rest of this session's work from one snapshot of the database.

    pysqlite issues no BEGIN before a SELECT, so each query sees the database
    as it is at that moment. A handler that reads in a worker thread, while
    uploads and downloads commit, can then count a waiting packet and fail to
    fetch it a moment later (#363). This opens the read transaction itself;
    under WAL, writers carry on meanwhile. The session's rollback or commit
    ends it. Other databases, and a session already in a transaction, are
    left as they are.
    """
    conn = db.connection()
    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN")
