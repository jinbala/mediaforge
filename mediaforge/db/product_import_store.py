from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.orm import aliased

from mediaforge.db.engine import get_session
from mediaforge.db.tables import ProductImportBatchTable as Batch
from mediaforge.db.tables import ProductImportRowTable as Row
from mediaforge.db.tables import TenantTable

FAILED = ("storage_failed", "index_failed")


async def create_batch(batch_id: UUID, tenant_id: UUID, rows: list[dict]) -> None:
    async with get_session() as session:
        session.add(Batch(id=batch_id, tenant_id=tenant_id))
        await session.flush()
        session.add_all([
            Row(
                batch_id=batch_id, sku=row["product_id"], row_number=row["_row_number"],
                inputs=row, stored_images={}, status="pending",
            )
            for row in rows
        ])


async def list_batches(tenant_id: UUID, offset: int = 0) -> list[dict]:
    async with get_session() as session:
        rows = await session.scalars(select(Batch).where(Batch.tenant_id == tenant_id)
                                     .order_by(Batch.created_at.desc(), Batch.id.desc()).offset(offset).limit(30))
        return [{"id": batch.id, "created_at": batch.created_at} for batch in rows]


async def get_batch(tenant_id: UUID, batch_id: UUID, offset: int = 0) -> dict | None:
    async with get_session() as session:
        batch = await session.scalar(select(Batch).where(Batch.tenant_id == tenant_id, Batch.id == batch_id))
        if batch is None:
            return None
        rows = list(await session.scalars(select(Row).where(Row.batch_id == batch_id)
                                          .order_by(Row.row_number).offset(offset).limit(101)))
        return {
            "id": batch.id, "created_at": batch.created_at, "has_next": len(rows) > 100,
            "rows": [{
                "sku": row.sku, "row_number": row.row_number, "status": row.status, "issue": row.issue,
                "saved_images": len(row.stored_images), "updated_at": row.updated_at,
            } for row in rows[:100]],
        }


async def retry_row(tenant_id: UUID, batch_id: UUID, sku: str) -> bool:
    now = datetime.now(UTC)
    async with get_session() as session:
        return bool(await session.scalar(update(Row).where(
            Row.batch_id == batch_id, Row.sku == sku, Row.status.in_(FAILED),
            select(Batch.id).where(Batch.id == batch_id, Batch.tenant_id == tenant_id).exists(),
        ).values(status="pending", issue=None, updated_at=now).returning(Row.batch_id)))


async def claim_row() -> dict | None:
    now = datetime.now(UTC)
    newer_row, newer_batch = aliased(Row), aliased(Batch)
    busy_sku = select(newer_row.batch_id).join(newer_batch, newer_batch.id == newer_row.batch_id).where(
        newer_batch.tenant_id == Batch.tenant_id, newer_row.sku == Row.sku,
        newer_row.batch_id != Row.batch_id, newer_row.status == "running", newer_row.lease_until > now,
    ).correlate(Row, Batch).exists()
    async with get_session() as session:
        claim = (await session.execute(
            select(Row, Batch).join(Batch, Batch.id == Row.batch_id)
            .where(~busy_sku, or_(Row.status == "pending", (Row.status == "running") & (Row.lease_until <= now)))
            .order_by(Batch.created_at, Row.row_number)
            .limit(1).with_for_update(of=Row, skip_locked=True)
        )).first()
        if claim is None:
            return None
        row, batch = claim
        await session.scalar(select(TenantTable.tenant_id).where(TenantTable.tenant_id == batch.tenant_id).with_for_update())
        active = await session.scalar(
            select(newer_row.batch_id).join(newer_batch, newer_batch.id == newer_row.batch_id).where(
                newer_batch.tenant_id == batch.tenant_id, newer_row.sku == row.sku,
                newer_row.batch_id != row.batch_id, newer_row.status == "running", newer_row.lease_until > now,
            ).limit(1)
        )
        if active is not None:
            return {}
        superseded = await session.scalar(
            select(newer_row.batch_id).join(newer_batch, newer_batch.id == newer_row.batch_id).where(
                newer_batch.tenant_id == batch.tenant_id, newer_row.sku == row.sku,
                newer_batch.created_at > batch.created_at,
            ).limit(1)
        )
        if superseded is not None:
            row.status, row.issue, row.updated_at = "superseded", "已有较新的商品导入", now
            return {}
        row.status, row.lease_token, row.updated_at = "running", uuid4(), now
        row.lease_until = now + timedelta(minutes=10)
        return {
            "batch_id": row.batch_id, "tenant_id": batch.tenant_id, "sku": row.sku,
            "token": row.lease_token, "inputs": row.inputs, "stored_images": row.stored_images,
        }


async def save_progress(
    claim: dict, images: dict[str, str], *, status: str = "running", issue: str | None = None,
) -> bool:
    now = datetime.now(UTC)
    async with get_session() as session:
        return bool(await session.scalar(update(Row).where(
            Row.batch_id == claim["batch_id"], Row.sku == claim["sku"],
            Row.status == "running", Row.lease_token == claim["token"],
        ).values(
            stored_images=images, status=status, issue=issue, updated_at=now,
            lease_token=claim["token"] if status == "running" else None,
            lease_until=now + timedelta(minutes=10) if status == "running" else None,
        ).returning(Row.batch_id)))
