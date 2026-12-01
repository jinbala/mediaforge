from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from mediaforge.db.engine import get_session
from mediaforge.db.tables import ResearchWorkspaceEntryTable as Entry
from mediaforge.db.tables import now_utc


def _query(owner: tuple[UUID, UUID], kind: str):
    return select(Entry).where(Entry.tenant_id == owner[0], Entry.user_id == owner[1], Entry.kind == kind)


async def list_entries(owner: tuple[UUID, UUID], kind: str, offset: int) -> list[dict]:
    async with get_session() as session:
        entries = await session.scalars(_query(owner, kind).order_by(Entry.updated_at.desc(), Entry.key).offset(offset).limit(30))
        return [entry.data for entry in entries]


async def update_entry(
    owner: tuple[UUID, UUID], kind: str, key: str, change: Callable[[dict], dict], *, create: bool = False,
) -> dict | None:
    async with get_session() as session:
        if create:
            insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else postgres_insert
            await session.execute(insert(Entry).values(
                tenant_id=owner[0], user_id=owner[1], kind=kind, key=key, data={}, updated_at=now_utc(),
            ).on_conflict_do_nothing())
        row = await session.scalar(_query(owner, kind).where(Entry.key == key).with_for_update())
        if row is None:
            return None
        row.data = change(row.data)
        row.updated_at = now_utc()
        return row.data
