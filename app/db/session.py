from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

engine = create_async_engine(settings().database_url, pool_pre_ping=True, pool_size=10, max_overflow=10, hide_parameters=True)
SessionFactory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def database() -> AsyncIterator[AsyncSession]:
    async with SessionFactory() as session:
        async with session.begin():
            yield session
