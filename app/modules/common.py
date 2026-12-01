from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.db.models import Audit, Base, User


async def get(db: AsyncSession, model: Any, identity: str, lock: bool = False) -> Any:
    stmt = select(model).where(model.id == identity)
    if lock:
        await db.flush()
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    result = await db.scalar(stmt)
    require(result is not None, "NOT_FOUND", "Ma’lumot topilmadi", 404)
    return result


def version(entity: Any, expected: int) -> None:
    require(entity.version == expected, "VERSION_CONFLICT", "Ma’lumot yangilangan, qayta yuklang", 409)
    entity.version += 1


def audit(db: AsyncSession, actor: User, action: str, entity: Base, **details: Any) -> None:
    db.add(Audit(actor_id=actor.id, action=action, resource_id=str(getattr(entity, "id", "system")), details=details))


async def paginate(db: AsyncSession, stmt: Any, page: int, page_size: int) -> dict[str, Any]:
    total = await db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    rows = (await db.scalars(stmt.offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": list(rows), "total": total or 0, "page": page, "page_size": page_size}
