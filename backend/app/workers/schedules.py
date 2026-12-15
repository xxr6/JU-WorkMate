from uuid import UUID

import sqlalchemy as sa

from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.modules.audit.service import record
from app.modules.identity.service import Principal, active_member
from app.modules.knowledge.service import publish


async def process_schedules(database, tenant_id: UUID):
    async with database.transaction(tenant_id) as session:
        rows = (
            await session.execute(
                sa.select(t.scheduled_publications.c.id, t.versions.c.document_id)
                .join(t.versions, t.versions.c.id == t.scheduled_publications.c.version_id)
                .where(
                    t.scheduled_publications.c.status == "PENDING",
                    t.scheduled_publications.c.due_at <= await tenant_now(session),
                )
                .limit(20)
            )
        ).all()
    for schedule_id, document_id in rows:
        async with database.transaction(tenant_id) as session:
            # Same lock order as manual publish/withdraw: document, then schedule.
            await session.execute(
                sa.select(t.documents.c.id).where(t.documents.c.id == document_id).with_for_update()
            )
            schedule = (
                (
                    await session.execute(
                        sa.select(t.scheduled_publications)
                        .where(
                            t.scheduled_publications.c.id == schedule_id,
                            t.scheduled_publications.c.status == "PENDING",
                        )
                        .with_for_update(skip_locked=True)
                    )
                )
                .mappings()
                .first()
            )
            if schedule is None:
                continue
            member = await active_member(session, tenant_id, member_id=schedule["actor_id"])
            try:
                if not member:
                    raise SecurityError("SCHEDULE_ACTOR_DISABLED", 403)
                principal = Principal(
                    tenant_id,
                    member["id"],
                    member["user_id"],
                    None,
                    member["clearance_level"],
                    tuple(member["allowed_regions"]),
                )
                await publish(
                    session,
                    principal,
                    schedule["version_id"],
                    schedule["expected_current_version_id"],
                )
            except SecurityError as exc:
                await session.execute(
                    t.scheduled_publications.update()
                    .where(t.scheduled_publications.c.id == schedule_id)
                    .values(status="FAILED", error_code=exc.code)
                )
                await record(
                    session,
                    tenant_id,
                    schedule["actor_id"],
                    "schedule.failed",
                    "version",
                    schedule["version_id"],
                    outcome="DENIED",
                    reason_code=exc.code,
                )
            else:
                await session.execute(
                    t.scheduled_publications.update()
                    .where(t.scheduled_publications.c.id == schedule_id)
                    .values(status="SUCCEEDED")
                )
