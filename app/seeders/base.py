from typing import Any, cast
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.db import models as m

NAMESPACE = UUID("37ddf6cc-ce83-4488-a371-34bd51b17f62")


def identity(key: str) -> str:
    return str(uuid5(NAMESPACE, key))


async def ensure[T: m.Base](db: AsyncSession, key: str, model: type[T], values: dict[str, Any], lookup: Any = None) -> T:
    record = await db.get(m.SeedRecord, key)
    if record:
        entity = await db.get(model, record.resource_id)
        require(entity is not None, "SEED_RECORD_MISSING", f"Seeder yozuvi topilmadi: {key}")
        assert entity is not None
        return entity
    entity = await db.get(model, identity(key))
    if entity is None and lookup is not None:
        entity = await db.scalar(select(model).where(lookup).limit(1))
    if entity is None:
        entity = model(id=identity(key), **values)
        db.add(entity)
        await db.flush()
    db.add(m.SeedRecord(key=key, resource_id=cast(m.Entity, entity).id))
    await db.flush()
    return entity
