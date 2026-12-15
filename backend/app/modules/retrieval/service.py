"""Deterministic, authorized RAG. Every external boundary uses a fresh PG checkpoint."""

import asyncio
import json
import logging
import re
from time import perf_counter
from uuid import UUID, uuid4

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app.core.errors import SecurityError
from app.core.logging import trace_id_var
from app.infrastructure import tables as t
from app.infrastructure.database import tenant_now
from app.infrastructure.vector_index import VectorIndex, embed
from app.modules.audit.service import record
from app.modules.authorization.policy import document_query
from app.modules.identity.service import authenticated
from app.modules.knowledge.service import canonical, sha256
from app.modules.retrieval.crypto import EvidenceCipher
from app.modules.retrieval.providers import ModelGateway

logger = logging.getLogger("jwm.retrieval")


def chunks_query(principal, kb_ids=()):
    authorized = document_query(principal)
    if kb_ids:
        authorized = authorized.where(t.documents.c.kb_id.in_(kb_ids))
    allowed = authorized.subquery()
    c, v, d, kb = t.chunks, t.versions, t.documents, t.knowledge_bases
    return (
        sa.select(
            c,
            allowed.c.title,
            d.c.kb_id,
            d.c.owning_company_id,
            d.c.policy_revision,
            v.c.version_no,
            v.c.classification,
            v.c.external_processing_allowed,
            kb.c.region,
        )
        .select_from(
            c.join(allowed, c.c.version_id == allowed.c.version_id)
            .join(v, c.c.version_id == v.c.id)
            .join(d, v.c.document_id == d.c.id)
            .join(kb, d.c.kb_id == kb.c.id)
        )
        .where(
            c.c.tenant_id == principal.tenant_id,
            c.c.ingestion_run_id == v.c.current_ingestion_run_id,
        )
    )


def terms(query):
    words = re.findall(r"[A-Za-z0-9_]{2,}|[\u3400-\u9fff]+", query)
    values = []
    for word in words:
        if re.fullmatch(r"[\u3400-\u9fff]+", word):
            values.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            values.append(word)
    return list(dict.fromkeys(values))[:12]


def reciprocal_rank(lists):
    scores = {}
    for entries in lists:
        for rank, item in enumerate(dict.fromkeys(entries), 1):
            scores[item] = scores.get(item, 0) + 1 / (60 + rank)
    return sorted(scores, key=lambda key: (-scores[key], str(key)))


class HybridCandidates(list):
    def __init__(self, ids, *, sparse_only=False):
        super().__init__(ids)
        self.sparse_only = sparse_only


async def vector_candidates(database, settings, principal, query, versions):
    async with database.transaction(principal.tenant_id) as session:
        profile = (
            (
                await session.execute(
                    sa.select(t.embedding_profiles).where(
                        t.embedding_profiles.c.collection_name == settings.milvus_collection
                    )
                )
            )
            .mappings()
            .first()
        )
    fingerprint = sha256(
        canonical(
            [
                settings.embedding_url,
                settings.embedding_port,
                settings.embedding_model,
                settings.embedding_dimension,
            ]
        )
    )
    if not profile or profile["provider_fingerprint"] != fingerprint:
        raise ValueError("SEARCH_PROFILE_MISMATCH")
    try:
        vector = (await run_in_threadpool(embed, settings, [query]))[0]
    except Exception:
        logger.warning("retrieval.dense_unavailable_using_bm25")
        vector = None
    index = await run_in_threadpool(VectorIndex, settings)
    try:
        # One bounded scope: RRF scores from separate batches are not globally comparable.
        if len(versions) > 600:
            raise ValueError("HYBRID_SCOPE_TOO_LARGE")
        rows = await run_in_threadpool(
            index.search,
            vector,
            principal.tenant_id,
            versions,
            settings.search_candidate_limit,
            query=query,
        )
        return HybridCandidates([UUID(row["chunk_id"]) for row in rows], sparse_only=vector is None)
    finally:
        await run_in_threadpool(index.close)


class RagService:
    def __init__(self, database, settings, gateway=None, vectors=None):
        self.database, self.settings = database, settings
        self.cipher = EvidenceCipher(settings)
        self.gateway = gateway or ModelGateway(settings)
        self.vectors = vectors or vector_candidates

    async def checkpoint(self, token, tenant_id, epoch=None, ids=None, kb_ids=()):
        async with self.database.transaction(tenant_id) as session:
            principal = await authenticated(session, token, self.settings, tenant_id)
            current = await session.scalar(
                sa.select(t.tenants.c.policy_epoch).where(t.tenants.c.id == tenant_id)
            )
            if epoch is not None and epoch != current:
                raise SecurityError(
                    "AUTHORIZATION_CHANGED", 409, tenant_id=tenant_id, actor_id=principal.member_id
                )
            rows = []
            if ids:
                rows = (
                    (
                        await session.execute(
                            chunks_query(principal, kb_ids).where(t.chunks.c.id.in_(ids))
                        )
                    )
                    .mappings()
                    .all()
                )
                if set(row["id"] for row in rows) != set(ids):
                    raise SecurityError(
                        "EVIDENCE_CHANGED", 409, tenant_id=tenant_id, actor_id=principal.member_id
                    )
                if any(sha256(row["text_body"].encode()) != row["text_sha256"] for row in rows):
                    raise SecurityError("EVIDENCE_INTEGRITY_FAILED", 409)
        return principal, current, [dict(row) for row in rows]

    async def outbound(self, principal, hits, payload, provider):
        if not (payload.use_external and self.settings.external_processing_enabled and hits):
            return False
        async with self.database.transaction(principal.tenant_id) as session:
            tenant = (await session.execute(sa.select(t.tenant_model_policies))).mappings().first()
            companies = (
                (
                    await session.execute(
                        sa.select(t.company_model_policies).where(
                            t.company_model_policies.c.company_id.in_(
                                {h["owning_company_id"] for h in hits}
                            )
                        )
                    )
                )
                .mappings()
                .all()
            )
        company_map = {row["company_id"]: row for row in companies}

        def allowed(policy, hit):
            return (
                policy
                and policy["enabled"]
                and provider in policy["providers"]
                and hit["region"] in policy["regions"]
                and max(payload.query_classification, hit["classification"])
                <= policy["max_classification"]
            )

        return all(
            h["external_processing_allowed"]
            and allowed(tenant, h)
            and allowed(company_map.get(h["owning_company_id"]), h)
            for h in hits
        )

    async def append_model_call(self, tenant_id, values):
        try:
            async with self.database.transaction(tenant_id) as session:
                await session.execute(t.model_calls.insert().values(tenant_id=tenant_id, **values))
        except Exception:
            raise SecurityError("MODEL_AUDIT_UNAVAILABLE", 503) from None

    async def call_model(self, run_id, principal, provider, query, hits, operation):
        model = (
            self.settings.rerank_model if provider == "dashscope" else self.settings.deepseek_model
        )
        snapshot = canonical(
            {
                "question": query,
                "chunks": [{"id": str(h["id"]), "text": h["text_body"]} for h in hits],
            }
        ).decode()
        base = {
            "query_run_id": run_id,
            "provider": provider,
            "model": model,
            "input_digest": self.cipher.digest(snapshot),
        }
        await self.append_model_call(
            principal.tenant_id,
            {**base, "status": "STARTED", "snapshot_ciphertext": self.cipher.encrypt(snapshot)},
        )
        started, error, result, metadata = perf_counter(), None, None, {}
        try:
            result, metadata = await operation(query, hits)
            return result
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            snapshot_result = canonical(
                {
                    "input": json.loads(snapshot),
                    "output": result,
                    "usage": metadata.get("usage", {}),
                }
            ).decode()
            await self.append_model_call(
                principal.tenant_id,
                {
                    **base,
                    "output_digest": self.cipher.digest(str(result))
                    if result is not None
                    else None,
                    "request_id": str(metadata.get("request_id") or "")[:200],
                    "usage": metadata.get("usage", {}),
                    "latency_ms": int((perf_counter() - started) * 1000),
                    "status": "FAILED" if error else "SUCCEEDED",
                    "snapshot_ciphertext": self.cipher.encrypt(snapshot_result),
                },
            )

    async def start(self, token, tenant_id, payload, chat):
        principal, epoch, _ = await self.checkpoint(token, tenant_id)
        conversation_id = getattr(payload, "conversation_id", None)
        async with self.database.transaction(tenant_id) as session:
            if chat:
                if conversation_id:
                    conversation = (
                        (
                            await session.execute(
                                sa.select(t.conversations)
                                .where(
                                    t.conversations.c.id == conversation_id,
                                    t.conversations.c.owner_member_id == principal.member_id,
                                    t.conversations.c.deleted_at.is_(None),
                                )
                                .with_for_update()
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if not conversation:
                        raise SecurityError("NOT_FOUND", 404)
                    running = await session.scalar(
                        sa.select(t.query_runs.c.id).where(
                            t.query_runs.c.conversation_id == conversation_id,
                            t.query_runs.c.status == "RUNNING",
                            t.query_runs.c.created_at
                            > await tenant_now(session) - sa.text("interval '5 minutes'"),
                        )
                    )
                    if running:
                        raise SecurityError("CONVERSATION_BUSY", 409)
                else:
                    conversation_id = uuid4()
                    await session.execute(
                        t.conversations.insert().values(
                            id=conversation_id,
                            tenant_id=tenant_id,
                            owner_member_id=principal.member_id,
                            title="知识库问答",
                        )
                    )
            run_id = uuid4()
            await session.execute(
                t.query_runs.insert().values(
                    id=run_id,
                    tenant_id=tenant_id,
                    actor_id=principal.member_id,
                    conversation_id=conversation_id,
                    trace_id=trace_id_var.get(),
                    query_hash=self.cipher.digest(payload.query),
                    query_ciphertext=self.cipher.encrypt(payload.query),
                    policy_epoch=epoch,
                    pipeline_revision="rag-v2-dense-bm25-rrf",
                )
            )
            await record(
                session, tenant_id, principal.member_id, "query.started", "query_run", run_id
            )
        return principal, epoch, run_id, conversation_id

    async def finish_failure(self, tenant_id, run_id, code):
        async with self.database.transaction(tenant_id) as session:
            await session.execute(
                t.query_runs.update()
                .where(t.query_runs.c.id == run_id)
                .values(status="FAILED", error_code=code, finished_at=await tenant_now(session))
            )
            await record(
                session,
                tenant_id,
                None,
                "query.failed",
                "query_run",
                run_id,
                outcome="FAILED",
                reason_code=code,
            )

    async def execute(self, token, tenant_id, payload, *, chat=False, progress=None):
        principal, epoch, run_id, conversation_id = await self.start(
            token, tenant_id, payload, chat
        )
        warnings = []

        async def stage(name):
            if progress:
                await progress(name)

        try:
            await stage("retrieving")
            async with self.database.transaction(tenant_id) as session:
                base = chunks_query(principal, payload.kb_ids)
                versions = (
                    await session.execute(
                        base.with_only_columns(t.versions.c.id, t.knowledge_bases.c.region)
                        .distinct()
                        .limit(601)
                    )
                ).all()
                keywords = terms(payload.query)
                if keywords:
                    scores = [
                        sa.case((t.chunks.c.text_body.ilike("%" + word + "%"), 1), else_=0)
                        for word in keywords
                    ]
                    score = sum(scores)
                    lexical = (
                        (
                            await session.execute(
                                base.where(score > 0)
                                .order_by(score.desc(), t.chunks.c.id)
                                .limit(self.settings.search_candidate_limit)
                            )
                        )
                        .mappings()
                        .all()
                    )
                else:
                    lexical = []
            vectors = []
            lexical_fallback = True
            if (
                versions
                and payload.query_classification <= self.settings.embedding_max_classification
                and all(region == self.settings.embedding_region for _, region in versions)
            ):
                try:
                    vectors = await self.vectors(
                        self.database,
                        self.settings,
                        principal,
                        payload.query,
                        [v for v, _ in versions],
                    )
                    lexical_fallback = False
                    if getattr(vectors, "sparse_only", False):
                        warnings.append("DENSE_SEARCH_UNAVAILABLE")
                except Exception:
                    logger.exception(
                        "retrieval.vector_failed", extra={"fields": {"query_run_id": str(run_id)}}
                    )
                    warnings.append("SEMANTIC_SEARCH_UNAVAILABLE")
                    warnings.append("HYBRID_SEARCH_UNAVAILABLE")
            elif versions:
                warnings.append("REGION_REQUIRES_SEPARATE_SEARCH")
            if lexical_fallback and versions:
                warnings.append("KEYWORD_FALLBACK_NOT_BM25")
            candidate_ids = ([row["id"] for row in lexical] if lexical_fallback else vectors)[
                : self.settings.search_candidate_limit
            ]
            await stage("authorizing")
            async with self.database.transaction(tenant_id) as session:
                principal = await authenticated(session, token, self.settings, tenant_id)
                valid = (
                    (
                        await session.execute(
                            chunks_query(principal, payload.kb_ids).where(
                                t.chunks.c.id.in_(candidate_ids)
                            )
                        )
                    )
                    .mappings()
                    .all()
                    if candidate_ids
                    else []
                )
                mapping = {
                    row["id"]: dict(row)
                    for row in valid
                    if sha256(row["text_body"].encode()) == row["text_sha256"]
                }
                if len(mapping) != len(candidate_ids):
                    await record(
                        session,
                        tenant_id,
                        principal.member_id,
                        "retrieval.filtered",
                        "query_run",
                        run_id,
                        outcome="DENIED",
                        reason_code=f"FILTERED_{len(candidate_ids) - len(mapping)}",
                    )
                # Candidate bodies are loaded only from this fully authorized PG query.
                for rank, cid in enumerate(candidate_ids, 1):
                    row = mapping.get(cid)
                    if row:
                        await session.execute(
                            t.retrieval_hits.insert().values(
                                tenant_id=tenant_id,
                                query_run_id=run_id,
                                chunk_id=cid,
                                version_id=row["version_id"],
                                ingestion_run_id=row["ingestion_run_id"],
                                stage="authorized",
                                rank=rank,
                                authorized=True,
                                content_sha256=row["text_sha256"],
                                policy_revision=row["policy_revision"],
                            )
                        )
                hits = [mapping[cid] for cid in candidate_ids if cid in mapping]
            hits = hits[: min(24, self.settings.search_candidate_limit)]
            if hits:
                principal, _, fresh = await self.checkpoint(
                    token, tenant_id, epoch, [h["id"] for h in hits], payload.kb_ids
                )
                current = {h["id"]: h for h in fresh}
                hits = [current[h["id"]] for h in hits]
                if await self.outbound(principal, hits, payload, "dashscope"):
                    await stage("reranking")
                    try:
                        hits = await self.call_model(
                            run_id, principal, "dashscope", payload.query, hits, self.gateway.rerank
                        )
                    except SecurityError:
                        raise
                    except Exception:
                        warnings.append("RERANK_UNAVAILABLE")
            hits = hits[: min(payload.top_k, self.settings.search_context_limit)]
            mode = "extractive" if hits else "no_evidence"
            answer = (
                "未找到当前可访问且有效的知识依据。"
                if not hits
                else "依据当前可访问文档：\n\n"
                + "\n\n".join(f"{h['text_body'][:1000]} [S{i + 1}]" for i, h in enumerate(hits))
            )
            if chat and hits:
                principal, _, _ = await self.checkpoint(
                    token, tenant_id, epoch, [h["id"] for h in hits], payload.kb_ids
                )
                if await self.outbound(principal, hits, payload, "deepseek"):
                    await stage("generating")
                    try:
                        generated = await self.call_model(
                            run_id,
                            principal,
                            "deepseek",
                            payload.query,
                            hits,
                            self.gateway.generate,
                        )
                        labels = re.findall(r"\[S(\d+)\]", generated)
                        if not labels or any(not 1 <= int(label) <= len(hits) for label in labels):
                            raise ValueError("INVALID_CITATIONS")
                        answer, mode = generated, "generated"
                    except SecurityError:
                        raise
                    except Exception:
                        warnings.append("GENERATION_UNAVAILABLE")
                elif payload.use_external:
                    warnings.append("EXTERNAL_PROCESSING_NOT_ALLOWED")
            await stage("validating")
            principal, _, fresh = await self.checkpoint(
                token, tenant_id, epoch, [h["id"] for h in hits], payload.kb_ids
            )
            fresh_map = {h["id"]: h for h in fresh}
            if any(fresh_map[h["id"]]["text_sha256"] != h["text_sha256"] for h in hits):
                raise SecurityError("EVIDENCE_CHANGED", 409)
            citations = []
            async with self.database.transaction(tenant_id) as session:
                # Final short transaction repeats the authorization at the persistence boundary.
                principal = await authenticated(session, token, self.settings, tenant_id)
                current_epoch = await session.scalar(
                    sa.select(t.tenants.c.policy_epoch).where(t.tenants.c.id == tenant_id)
                )
                final = (
                    (
                        await session.execute(
                            chunks_query(principal, payload.kb_ids).where(
                                t.chunks.c.id.in_([h["id"] for h in hits])
                            )
                        )
                    )
                    .mappings()
                    .all()
                    if hits
                    else []
                )
                if current_epoch != epoch or {h["id"] for h in final} != {h["id"] for h in hits}:
                    raise SecurityError("EVIDENCE_CHANGED", 409)
                message_id = uuid4()
                if chat:
                    await session.execute(
                        t.messages.insert(),
                        [
                            {
                                "id": uuid4(),
                                "tenant_id": tenant_id,
                                "conversation_id": conversation_id,
                                "query_run_id": run_id,
                                "role": "user",
                                "content_ciphertext": self.cipher.encrypt(payload.query),
                                "status": "COMPLETE",
                            },
                            {
                                "id": message_id,
                                "tenant_id": tenant_id,
                                "conversation_id": conversation_id,
                                "query_run_id": run_id,
                                "role": "assistant",
                                "content_ciphertext": self.cipher.encrypt(answer),
                                "status": "COMPLETE",
                            },
                        ],
                    )
                for index, hit in enumerate(hits, 1):
                    cid = uuid4()
                    if chat:
                        await session.execute(
                            t.answer_citations.insert().values(
                                id=cid,
                                tenant_id=tenant_id,
                                message_id=message_id,
                                query_run_id=run_id,
                                chunk_id=hit["id"],
                                version_id=hit["version_id"],
                                ingestion_run_id=hit["ingestion_run_id"],
                                content_sha256=hit["text_sha256"],
                                locator_snapshot=hit["locator"],
                                label=f"S{index}",
                            )
                        )
                    citations.append(
                        {
                            "id": cid if chat else None,
                            "chunk_id": hit["id"],
                            "label": f"S{index}",
                            "title": hit["title"],
                            "version_id": hit["version_id"],
                            "version_no": hit["version_no"],
                            "locator": hit["locator"],
                            "snippet": hit["text_body"][:1000],
                        }
                    )
                await session.execute(
                    t.query_runs.update()
                    .where(t.query_runs.c.id == run_id)
                    .values(status="COMPLETE", finished_at=await tenant_now(session))
                )
                await record(
                    session, tenant_id, principal.member_id, "query.completed", "query_run", run_id
                )
            return {
                "run_id": run_id,
                "conversation_id": conversation_id,
                "answer": answer if chat else None,
                "mode": mode,
                "citations": citations,
                "warnings": list(dict.fromkeys(warnings)),
            }
        except asyncio.CancelledError:
            await asyncio.shield(self.finish_failure(tenant_id, run_id, "REQUEST_CANCELLED"))
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, SecurityError) else "RETRIEVAL_FAILED"
            await self.finish_failure(tenant_id, run_id, code)
            if isinstance(exc, SecurityError):
                raise
            logger.exception("retrieval.failed", extra={"fields": {"query_run_id": str(run_id)}})
            raise SecurityError(code, 503) from None
