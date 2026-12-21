import asyncio
from collections.abc import AsyncIterator

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from roleradar.config import get_settings
from roleradar.models import Base

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None
# SQLite allows one writer; bulk upserts take this so concurrent scrapes queue instead of timing out.
write_lock = asyncio.Lock()


def _enable_wal(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()


def init_engine(url: str | None = None) -> AsyncEngine:
    global _engine, _sessionmaker
    settings = get_settings()
    if url is None:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        url = f"sqlite+aiosqlite:///{settings.db_path}"
    _engine = create_async_engine(url)
    event.listen(_engine.sync_engine, "connect", _enable_wal)
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def _add_missing_nullable_columns(sync_conn) -> None:
    # create_all never alters existing tables; this upgrades older databases in place.
    existing_tables = set(inspect(sync_conn).get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        present = {col["name"] for col in inspect(sync_conn).get_columns(table.name)}
        for column in table.columns:
            if column.name not in present and column.nullable:
                column_type = column.type.compile(dialect=sync_conn.dialect)
                sync_conn.execute(
                    text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {column_type}')
                )


async def create_all() -> None:
    from roleradar.migrate import migrate_to_multiuser

    assert _engine is not None
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_nullable_columns)
    async with sessionmaker()() as session:
        await migrate_to_multiuser(session)


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        init_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    async with sessionmaker()() as session:
        yield session


async def dispose_engine() -> None:
    if _engine is not None:
        await _engine.dispose()
