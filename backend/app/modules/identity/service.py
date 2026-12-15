import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.modules.audit.service import record
from app.modules.identity.security import (
    DUMMY_HASH,
    access_token,
    decode_access,
    digest,
    verify_password,
)


@dataclass(frozen=True)
class Principal:
    tenant_id: UUID
    member_id: UUID
    user_id: UUID
    session_id: UUID | None
    clearance_level: int
    allowed_regions: tuple[str, ...]


async def active_member(session, tenant_id, *, member_id=None, user_id=None):
    query = (
        sa.select(
            t.members,
            t.users.c.status.label("user_status"),
            t.tenants.c.status.label("tenant_status"),
        )
        .select_from(
            t.members.join(t.users, t.users.c.id == t.members.c.user_id).join(
                t.tenants, t.tenants.c.id == t.members.c.tenant_id
            )
        )
        .where(t.members.c.tenant_id == tenant_id, t.members.c.deleted_at.is_(None))
    )
    query = (
        query.where(t.members.c.id == member_id)
        if member_id
        else query.where(t.members.c.user_id == user_id)
    )
    row = (await session.execute(query)).mappings().first()
    if row and all(row[key] == "ACTIVE" for key in ("status", "user_status", "tenant_status")):
        return row
    return None


async def authenticated(session, token, settings, selected_tenant):
    claims = decode_access(token, settings)
    if claims["tid"] != selected_tenant:
        raise SecurityError("UNAUTHENTICATED", 401)
    member = await active_member(session, selected_tenant, member_id=claims["mid"])
    now = await tenant_now(session)
    row = (
        (
            await session.execute(
                sa.select(t.sessions).where(
                    t.sessions.c.id == claims["sid"],
                    t.sessions.c.member_id == claims["mid"],
                    t.sessions.c.tenant_id == selected_tenant,
                )
            )
        )
        .mappings()
        .first()
    )
    if (
        not member
        or member["user_id"] != claims["sub"]
        or not row
        or row["revoked_at"]
        or row["expires_at"] <= now
        or row["token_version"] != claims["ver"]
    ):
        raise SecurityError("UNAUTHENTICATED", 401, tenant_id=selected_tenant)
    return Principal(
        selected_tenant,
        member["id"],
        member["user_id"],
        row["id"],
        member["clearance_level"],
        tuple(member["allowed_regions"]),
    )


async def throttle(session, key, now, limit):
    # Atomic PG upsert: all API processes share the same limiter, no process-local loophole.
    row = (
        await session.execute(
            insert(t.login_attempts)
            .values(
                key=key,
                attempts=1,
                window_start=now,
            )
            .on_conflict_do_update(
                index_elements=[t.login_attempts.c.key],
                set_={
                    "attempts": sa.case(
                        (t.login_attempts.c.window_start < now - timedelta(minutes=15), 1),
                        else_=t.login_attempts.c.attempts + 1,
                    ),
                    "window_start": sa.case(
                        (t.login_attempts.c.window_start < now - timedelta(minutes=15), now),
                        else_=t.login_attempts.c.window_start,
                    ),
                },
            )
            .returning(t.login_attempts.c.attempts)
        )
    ).scalar_one()
    return row <= limit


def token_pair(settings, member, tenant_id, sid, version, now, raw):
    return {
        "access_token": access_token(
            settings, member["user_id"], tenant_id, member["id"], sid, version, now
        ),
        "refresh_token": f"{tenant_id}.{sid}.{raw}",
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
    }


async def login(database, settings, tenant_id, login_name, password, remote_ip):
    result = None
    status = 401
    async with database.transaction(tenant_id) as session:
        now = await tenant_now(session)
        account_ok = await throttle(
            session,
            digest(f"account:{tenant_id}:{login_name}", settings),
            now,
            settings.login_attempt_limit,
        )
        ip_ok = await throttle(
            session, digest(f"ip:{remote_ip}", settings), now, settings.login_attempt_limit * 10
        )
        tenant_exists = await session.scalar(
            sa.select(t.tenants.c.id).where(t.tenants.c.id == tenant_id)
        )
        user = (
            (await session.execute(sa.select(t.users).where(t.users.c.login_name == login_name)))
            .mappings()
            .first()
        )
        valid = await run_in_threadpool(
            verify_password, password, user["password_hash"] if user else DUMMY_HASH
        )
        member = await active_member(session, tenant_id, user_id=user["id"]) if user else None
        if not account_ok or not ip_ok:
            status = 429
        elif valid and member:
            sid, raw = uuid4(), secrets.token_urlsafe(48)
            await session.execute(
                t.sessions.insert().values(
                    id=sid,
                    tenant_id=tenant_id,
                    member_id=member["id"],
                    refresh_token_hash=digest(raw, settings),
                    token_version=1,
                    expires_at=now + timedelta(days=settings.refresh_token_days),
                )
            )
            result = token_pair(settings, member, tenant_id, sid, 1, now, raw)
        if tenant_exists:
            await record(
                session,
                tenant_id,
                member["id"] if result else None,
                "auth.login",
                "session",
                outcome="SUCCESS" if result else "DENIED",
            )
    # Failure follows committed throttle/audit, never accidentally rolls them back.
    if result is None:
        raise SecurityError("RATE_LIMITED" if status == 429 else "UNAUTHENTICATED", status)
    return result


async def refresh(database, settings, token):
    try:
        tenant, sid, raw = token.split(".")
        tenant_id, session_id = UUID(tenant), UUID(sid)
        if not 40 <= len(raw) <= 128:
            raise ValueError
    except (ValueError, TypeError):
        raise SecurityError("UNAUTHENTICATED", 401) from None
    result = None
    async with database.transaction(tenant_id) as session:
        row = (
            (
                await session.execute(
                    sa.select(t.sessions)
                    .where(
                        t.sessions.c.tenant_id == tenant_id,
                        t.sessions.c.id == session_id,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        now = await tenant_now(session)
        if row and not row["revoked_at"] and row["expires_at"] > now:
            member = await active_member(session, tenant_id, member_id=row["member_id"])
            hashed = digest(raw, settings)
            if secrets.compare_digest(hashed, row["refresh_token_hash"]) and member:
                await session.execute(
                    t.refresh_history.insert().values(
                        tenant_id=tenant_id, session_id=session_id, token_hash=hashed
                    )
                )
                new_raw = secrets.token_urlsafe(48)
                version = row["token_version"] + 1
                await session.execute(
                    t.sessions.update()
                    .where(t.sessions.c.id == session_id)
                    .values(refresh_token_hash=digest(new_raw, settings), token_version=version)
                )
                result = token_pair(settings, member, tenant_id, session_id, version, now, new_raw)
            else:
                replay = await session.scalar(
                    sa.select(t.refresh_history.c.id).where(
                        t.refresh_history.c.session_id == session_id,
                        t.refresh_history.c.token_hash == hashed,
                    )
                )
                if replay or not member:
                    await session.execute(
                        t.sessions.update()
                        .where(t.sessions.c.id == session_id)
                        .values(revoked_at=now)
                    )
            await record(
                session,
                tenant_id,
                row["member_id"],
                "auth.refresh",
                "session",
                session_id,
                outcome="SUCCESS" if result else "DENIED",
            )
    if result is None:
        raise SecurityError("UNAUTHENTICATED", 401)
    return result
