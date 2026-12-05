"""Integration test: CVExtractor.normalize_skills against a real PostgreSQL skills table.

Uses its own throwaway database (`career_fit_cv_test`), never the app's
`career_fit`. When no Postgres is reachable the module skips cleanly (same
pattern as test_ingestion_db.py). Override the target with
TEST_POSTGRES_HOST / TEST_POSTGRES_PORT.
"""

import asyncio
import os
import socket
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.database import Base
from app.models.skill import Skill
from app.repositories.skill_repo import SkillRepository
from app.services.cv.extractor import CVExtractor

_DB_HOST = os.environ.get("TEST_POSTGRES_HOST", "localhost")
_DB_PORT = int(os.environ.get("TEST_POSTGRES_PORT", "5432"))
_TEST_DB_NAME = "career_fit_cv_test"
_ADMIN_URL = f"postgresql+asyncpg://postgres:postgres@{_DB_HOST}:{_DB_PORT}/postgres"
_TEST_DB_URL = f"postgresql+asyncpg://postgres:postgres@{_DB_HOST}:{_DB_PORT}/{_TEST_DB_NAME}"


def _postgres_reachable() -> bool:
    try:
        with socket.create_connection((_DB_HOST, _DB_PORT), timeout=1.5):
            return True
    except OSError:
        return False


if not _postgres_reachable():
    pytest.skip(
        f"No PostgreSQL reachable at {_DB_HOST}:{_DB_PORT} — these tests require "
        "the dockerized Postgres (docker compose up -d db)",
        allow_module_level=True,
    )


async def _create_test_database() -> None:
    admin = create_async_engine(_ADMIN_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {_TEST_DB_NAME} WITH (FORCE)"))
            await conn.execute(text(f"CREATE DATABASE {_TEST_DB_NAME}"))
    finally:
        await admin.dispose()

    engine = create_async_engine(_TEST_DB_URL, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            import app.models  # noqa: F401  (registers every model so relationships resolve)

            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


async def _drop_test_database() -> None:
    admin = create_async_engine(_ADMIN_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {_TEST_DB_NAME} WITH (FORCE)"))
    finally:
        await admin.dispose()


@pytest.fixture(scope="session")
def cv_test_db() -> Any:
    """Session-scoped sync fixture (own event loops via asyncio.run, loop-safe)."""
    asyncio.run(_create_test_database())
    yield _TEST_DB_URL
    asyncio.run(_drop_test_database())


@pytest_asyncio.fixture
async def skill_repo(cv_test_db: str) -> Any:
    """A SkillRepository over a freshly seeded skills table."""
    engine = create_async_engine(cv_test_db, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE skills RESTART IDENTITY CASCADE"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                Skill(name="Python", is_active=True),
                Skill(name="PostgreSQL", is_active=True),
                Skill(name="Docker", is_active=True),
                Skill(name="Fortran", is_active=False),  # inactive: must not match
            ]
        )
        await session.commit()
        yield SkillRepository(session)
    await engine.dispose()


async def test_list_active_names_excludes_inactive(skill_repo: SkillRepository) -> None:
    assert await skill_repo.list_active_names() == ["Docker", "PostgreSQL", "Python"]


async def test_normalize_skills_against_real_table(skill_repo: SkillRepository) -> None:
    extractor = CVExtractor(llm_client=object(), skill_repo=skill_repo)  # type: ignore[arg-type]

    skills = await extractor.normalize_skills(
        ["python", "POSTGRESQL", "Postgres SQL", "Fortran", "Rust", "docker"]
    )

    # exact (case-insensitive), fuzzy (merged with the exact PostgreSQL hit),
    # inactive skill treated as unknown, unknown kept raw.
    assert [s.name for s in skills] == ["Python", "PostgreSQL", "Fortran", "Rust", "Docker"]
