from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import trace_id_var
from app.infrastructure.tables import audit_events


async def record(
    session: AsyncSession,
    tenant_id: UUID,
    actor_id: UUID | None,
    action: str,
    resource_type: str,
    resource_id: UUID | None = None,
    outcome="SUCCESS",
    reason_code=None,
):
    await session.execute(
        audit_events.insert().values(
            tenant_id=tenant_id,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            reason_code=reason_code,
            trace_id=trace_id_var.get(),
        )
    )
