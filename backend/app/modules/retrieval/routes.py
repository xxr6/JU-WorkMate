import asyncio
import json
from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.dialects.postgresql import insert

from app.api import Context, Revision, bearer, get_database
from app.core.errors import SecurityError
from app.infrastructure import tables as t
from app.modules.audit.service import record
from app.modules.authorization.policy import ResourceScope, require
from app.modules.identity.security import decode_access
from app.modules.identity.service import authenticated
from app.modules.organization.service import changed, get_row, mutation
from app.modules.retrieval.crypto import EvidenceCipher
from app.modules.retrieval.schemas import Chat, ModelPolicy, Search
from app.modules.retrieval.service import RagService, chunks_query

router = APIRouter(prefix="/api/v1", tags=["retrieval"])


async def auth_only(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    x_tenant_id: Annotated[UUID | None, Header()] = None,
):
    if credentials is None:
        raise SecurityError("UNAUTHENTICATED", 401)
    claims = decode_access(credentials.credentials, request.app.state.settings)
    tenant_id = x_tenant_id or claims["tid"]
    database = get_database(request)
    async with database.transaction(tenant_id) as session:
        principal = await authenticated(
            session, credentials.credentials, request.app.state.settings, tenant_id
        )
    request.state.principal = principal
    return credentials.credentials, principal


Auth = Annotated[tuple, Depends(auth_only)]


def service(request):
    return RagService(
        get_database(request),
        request.app.state.settings,
        gateway=getattr(request.app.state, "rag_gateway", None),
        vectors=getattr(request.app.state, "rag_vectors", None),
    )


@router.post("/search")
async def search(payload: Search, request: Request, identity: Auth):
    token, principal = identity
    return await service(request).execute(token, principal.tenant_id, payload)


@router.post("/chat")
async def chat(payload: Chat, request: Request, identity: Auth):
    token, principal = identity
    return await service(request).execute(token, principal.tenant_id, payload, chat=True)


@router.post("/chat/stream")
async def chat_stream(payload: Chat, request: Request, identity: Auth):
    token, principal = identity
    rag = service(request)

    async def events():
        queue = asyncio.Queue()

        async def progress(stage):
            await queue.put(stage)

        task = asyncio.create_task(
            rag.execute(token, principal.tenant_id, payload, chat=True, progress=progress)
        )
        try:
            while not task.done():
                try:
                    stage = await asyncio.wait_for(queue.get(), timeout=0.2)
                    yield "event: progress\ndata: " + json.dumps({"stage": stage}) + "\n\n"
                except TimeoutError:
                    pass
            result = await task
            yield (
                "event: answer\ndata: "
                + json.dumps(jsonable_encoder(result), ensure_ascii=False)
                + "\n\n"
            )
        except SecurityError as exc:
            yield "event: error\ndata: " + json.dumps({"code": exc.code}) + "\n\n"
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations")
async def conversations(ctx: Context, limit: int = Query(50, ge=1, le=200)):
    session, principal = ctx
    return (
        (
            await session.execute(
                sa.select(t.conversations)
                .where(
                    t.conversations.c.owner_member_id == principal.member_id,
                    t.conversations.c.deleted_at.is_(None),
                )
                .order_by(t.conversations.c.created_at.desc())
                .limit(limit)
            )
        )
        .mappings()
        .all()
    )


@router.get("/conversations/{conversation_id}")
async def conversation(conversation_id: UUID, request: Request, ctx: Context):
    session, principal = ctx
    row = await get_row(session, t.conversations, conversation_id)
    if row["owner_member_id"] != principal.member_id or row["deleted_at"]:
        raise SecurityError("NOT_FOUND", 404)
    cipher = EvidenceCipher(request.app.state.settings)
    messages = (
        (
            await session.execute(
                sa.select(t.messages)
                .where(t.messages.c.conversation_id == conversation_id)
                .order_by(t.messages.c.created_at, t.messages.c.role.desc())
                .limit(200)
            )
        )
        .mappings()
        .all()
    )
    items = []
    decisions = {}
    for message in messages:
        run_id = message["query_run_id"]
        if run_id not in decisions:
            citations = (
                (
                    await session.execute(
                        sa.select(t.answer_citations).where(
                            t.answer_citations.c.query_run_id == run_id
                        )
                    )
                )
                .mappings()
                .all()
            )
            ids = [c["chunk_id"] for c in citations]
            authorized = (
                (await session.execute(chunks_query(principal).where(t.chunks.c.id.in_(ids))))
                .mappings()
                .all()
                if ids
                else []
            )
            mapping = {h["id"]: h for h in authorized}
            visible = all(
                c["chunk_id"] in mapping
                and mapping[c["chunk_id"]]["text_sha256"] == c["content_sha256"]
                and mapping[c["chunk_id"]]["ingestion_run_id"] == c["ingestion_run_id"]
                for c in citations
            )
            decisions[run_id] = (visible, citations)
        visible, citations = decisions[run_id]
        items.append(
            {
                "id": message["id"],
                "role": message["role"],
                "run_id": run_id,
                "content": cipher.decrypt(message["content_ciphertext"])
                if visible
                else "来源已失效或访问权限已变化，此轮内容已隐藏。",
                "status": "COMPLETE" if visible else "REDACTED",
                "citations": [{"id": c["id"], "label": c["label"]} for c in citations]
                if visible and message["role"] == "assistant"
                else [],
            }
        )
    return {"id": conversation_id, "title": row["title"], "messages": items}


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: UUID, ctx: Context):
    from app.infrastructure.database import tenant_now

    session, principal = ctx
    row = await get_row(session, t.conversations, conversation_id)
    if row["owner_member_id"] != principal.member_id:
        raise SecurityError("NOT_FOUND", 404)
    await session.execute(
        t.conversations.update()
        .where(t.conversations.c.id == conversation_id)
        .values(deleted_at=await tenant_now(session))
    )
    await record(
        session,
        principal.tenant_id,
        principal.member_id,
        "conversation.delete",
        "conversation",
        conversation_id,
    )
    return {"status": "DELETED"}


@router.get("/chunks/{chunk_id}")
async def chunk(chunk_id: UUID, ctx: Context):
    session, principal = ctx
    row = (
        (await session.execute(chunks_query(principal).where(t.chunks.c.id == chunk_id)))
        .mappings()
        .first()
    )
    if row is None:
        raise SecurityError("NOT_FOUND", 404)
    await record(
        session, principal.tenant_id, principal.member_id, "citation.read", "chunk", chunk_id
    )
    return {
        key: row[key]
        for key in (
            "id",
            "title",
            "version_id",
            "version_no",
            "text_body",
            "locator",
            "heading_path",
        )
    }


@router.get("/citations/{citation_id}")
async def citation(citation_id: UUID, ctx: Context):
    session, principal = ctx
    source = await get_row(session, t.answer_citations, citation_id)
    run = await get_row(session, t.query_runs, source["query_run_id"])
    if run["actor_id"] != principal.member_id:
        raise SecurityError("NOT_FOUND", 404)
    result = await chunk(source["chunk_id"], ctx)
    return {**result, "label": source["label"]}


@router.get("/query-runs/{run_id}")
async def query_run(run_id: UUID, request: Request, ctx: Context, include_evidence: bool = False):
    session, principal = ctx
    await require(session, principal, "audit.read")
    row = await get_row(session, t.query_runs, run_id)
    hits = (
        (
            await session.execute(
                sa.select(t.retrieval_hits).where(t.retrieval_hits.c.query_run_id == run_id)
            )
        )
        .mappings()
        .all()
    )
    calls = (
        (
            await session.execute(
                sa.select(t.model_calls).where(t.model_calls.c.query_run_id == run_id)
            )
        )
        .mappings()
        .all()
    )
    result = {
        key: row[key]
        for key in (
            "id",
            "actor_id",
            "trace_id",
            "policy_epoch",
            "pipeline_revision",
            "status",
            "error_code",
            "created_at",
            "finished_at",
        )
    }
    result["hits"] = [dict(h) for h in hits]
    result["model_calls"] = [
        {key: value for key, value in call.items() if key != "snapshot_ciphertext"}
        for call in calls
    ]
    if include_evidence:
        await require(session, principal, "audit.evidence.read")
        ids = [hit["chunk_id"] for hit in hits]
        authorized = (
            (await session.execute(chunks_query(principal).where(t.chunks.c.id.in_(ids))))
            .mappings()
            .all()
            if ids
            else []
        )
        if set(ids) != {h["id"] for h in authorized}:
            raise SecurityError("EVIDENCE_NOT_AUTHORIZED", 403)
        cipher = EvidenceCipher(request.app.state.settings)
        result["evidence"] = {
            "query": cipher.decrypt(row["query_ciphertext"]),
            "calls": [
                json.loads(cipher.decrypt(call["snapshot_ciphertext"]))
                for call in calls
                if call["snapshot_ciphertext"]
            ],
        }
        await record(
            session,
            principal.tenant_id,
            principal.member_id,
            "audit.evidence.read",
            "query_run",
            run_id,
        )
    return result


@router.get("/model-policies")
async def model_policies(ctx: Context):
    session, principal = ctx
    await require(session, principal, "policy.manage")
    return {
        "tenant": (await session.execute(sa.select(t.tenant_model_policies))).mappings().first(),
        "companies": (await session.execute(sa.select(t.company_model_policies))).mappings().all(),
    }


async def save_policy(ctx, payload, revision, company_id=None):
    session, principal = ctx
    principal = await mutation(session, principal, revision)
    await require(session, principal, "policy.manage", ResourceScope(company_id))
    if (
        not set(payload.providers).issubset({"deepseek", "dashscope"})
        or not set(payload.regions).issubset(principal.allowed_regions)
        or payload.max_classification > principal.clearance_level
    ):
        raise SecurityError("INVALID_MODEL_POLICY", 422)
    table = t.company_model_policies if company_id else t.tenant_model_policies
    if company_id:
        await get_row(session, t.companies, company_id)
    values = {"tenant_id": principal.tenant_id, **payload.model_dump()}
    if company_id:
        values["company_id"] = company_id
    statement = insert(table).values(**values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[table.c.tenant_id] + ([table.c.company_id] if company_id else []),
            set_=payload.model_dump(),
        )
    )
    return await changed(
        session,
        principal,
        "model_policy.update",
        "company" if company_id else "tenant",
        company_id or principal.tenant_id,
    )


@router.put("/model-policies/tenant")
async def tenant_policy(payload: ModelPolicy, ctx: Context, revision: Revision):
    return await save_policy(ctx, payload, revision)


@router.put("/model-policies/companies/{company_id}")
async def company_policy(company_id: UUID, payload: ModelPolicy, ctx: Context, revision: Revision):
    return await save_policy(ctx, payload, revision, company_id)
