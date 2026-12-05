"""Read the current business contact from the same settings edited by administrators."""
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import models as m
from app.modules.common import get


async def contact_phone(db: AsyncSession) -> str:
    entity = await get(db, m.SystemSetting, "global")
    return entity.contact_phone
