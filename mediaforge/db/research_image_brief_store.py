from uuid import UUID

from sqlalchemy import func, select

from mediaforge.db.engine import get_session
from mediaforge.db.tables import AmazonResearchRunTable as Run
from mediaforge.db.tables import ResearchImageBriefTable as Brief
from mediaforge.models.research_image_brief import ResearchImageBrief, ResearchImageBriefInput


async def create_brief(
    owner: tuple[UUID, UUID], run_id: UUID, inputs: ResearchImageBriefInput,
) -> ResearchImageBrief | None:
    async with get_session() as session:
        run = await session.scalar(
            select(Run).where(Run.id == run_id, Run.tenant_id == owner[0], Run.user_id == owner[1]).with_for_update()
        )
        if run is None:
            return None
        version = await session.scalar(select(func.max(Brief.version)).where(Brief.run_id == run_id))
        row = Brief(
            run_id=run.id, version=(version or 0) + 1, source_attempt=run.attempt,
            source=run.canonical_source, **inputs.model_dump(mode="json"),
        )
        session.add(row)
        await session.flush()
        return ResearchImageBrief.model_validate(row, from_attributes=True)


async def list_briefs(
    owner: tuple[UUID, UUID], *, brief_id: UUID | None = None, run_id: UUID | None = None,
    offset: int = 0, limit: int = 30,
) -> list[ResearchImageBrief]:
    statement = select(Brief).join(Run, Run.id == Brief.run_id).where(
        Run.tenant_id == owner[0], Run.user_id == owner[1],
    )
    if brief_id:
        statement = statement.where(Brief.id == brief_id)
    if run_id:
        statement = statement.where(Brief.run_id == run_id)
    async with get_session() as session:
        result = await session.scalars(
            statement.order_by(Brief.created_at.desc(), Brief.id.desc()).offset(offset).limit(limit)
        )
        return [ResearchImageBrief.model_validate(row, from_attributes=True) for row in result]
