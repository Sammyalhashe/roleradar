from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from roleradar import db


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"


@pytest.fixture
async def db_session(tmp_path) -> AsyncIterator[AsyncSession]:
    engine = db.init_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await db.create_all()
    async with db.sessionmaker()() as session:
        yield session
    await engine.dispose()
