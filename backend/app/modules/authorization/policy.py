"""One SQL predicate for lists and individual checks; deny always wins."""

from dataclasses import dataclass
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import SecurityError
from app.infrastructure import tables as t


class AbacRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_regions: list[str] = Field(default_factory=list, max_length=100)
    allowed_company_ids: list[UUID] = Field(default_factory=list, max_length=100)
    required_position_ids: list[UUID] = Field(default_factory=list, max_length=100)


@dataclass(frozen=True)
class ResourceScope:
    company_id: object = None
    department_id: object = None
    kb_id: object = None


def subtree(table, ancestor, descendant, include):
    return sa.or_(
        ancestor == descendant,
        sa.and_(
            include,
            sa.exists(
                sa.select(1)
                .where(table.c.ancestor_id == ancestor, table.c.descendant_id == descendant)
                .correlate_except(table)
            ),
        ),
    )


def scope_matches(binding, resource):
    company = (
        sa.false()
        if resource.company_id is None
        else subtree(
            t.company_closure,
            binding.c.company_id,
            resource.company_id,
            binding.c.include_descendants,
        )
    )
    department = (
        sa.false()
        if resource.department_id is None
        else subtree(
            t.department_closure,
            binding.c.department_id,
            resource.department_id,
            binding.c.include_descendants,
        )
    )
    kb = sa.false() if resource.kb_id is None else binding.c.kb_id == resource.kb_id
    return sa.or_(
        binding.c.scope_type == "TENANT",
        sa.and_(binding.c.scope_type == "COMPANY", company),
        sa.and_(binding.c.scope_type == "DEPARTMENT", department),
        sa.and_(binding.c.scope_type == "KB", kb),
    )


def rbac(principal, action, resource=ResourceScope()):
    b, rp = t.role_bindings.alias(), t.role_permissions.alias()
    return sa.exists(
        sa.select(1)
        .select_from(
            b.join(rp, sa.and_(b.c.tenant_id == rp.c.tenant_id, b.c.role_id == rp.c.role_id))
        )
        .where(
            b.c.tenant_id == principal.tenant_id,
            b.c.member_id == principal.member_id,
            rp.c.permission_code == action,
            scope_matches(b, resource),
        )
        .correlate_except(b, rp)
    )


def active_assignment(principal, *conditions):
    a = t.assignments
    now = sa.func.clock_timestamp()
    return sa.exists(
        sa.select(1)
        .where(
            a.c.tenant_id == principal.tenant_id,
            a.c.member_id == principal.member_id,
            sa.or_(a.c.starts_at.is_(None), a.c.starts_at <= now),
            sa.or_(a.c.ends_at.is_(None), a.c.ends_at > now),
            *conditions,
        )
        .correlate_except(a)
    )


def subject_matches(grant, principal, resource):
    a = t.assignments
    bindings = t.role_bindings.alias()
    return sa.or_(
        grant.c.member_id == principal.member_id,
        active_assignment(
            principal,
            subtree(
                t.company_closure, grant.c.company_id, a.c.company_id, grant.c.include_descendants
            ),
        ),
        active_assignment(
            principal,
            subtree(
                t.department_closure,
                grant.c.department_id,
                a.c.department_id,
                grant.c.include_descendants,
            ),
        ),
        active_assignment(
            principal, a.c.position_id == grant.c.position_id, a.c.company_id == resource.company_id
        )
        if resource.company_id is not None
        else sa.false(),
        sa.exists(
            sa.select(1)
            .where(
                bindings.c.tenant_id == principal.tenant_id,
                bindings.c.member_id == principal.member_id,
                bindings.c.role_id == grant.c.role_id,
                scope_matches(bindings, resource),
            )
            .correlate_except(bindings)
        ),
    )


def grant_exists(table, resource_id_column, resource_id, principal, action, effect, resource):
    grant = table.alias()
    return sa.exists(
        sa.select(1)
        .where(
            grant.c.tenant_id == principal.tenant_id,
            grant.c[resource_id_column] == resource_id,
            grant.c.action == action,
            grant.c.effect == effect,
            subject_matches(grant, principal, resource),
        )
        .correlate_except(grant)
    )


def kb_gate(principal, action="kb.read"):
    kb = t.knowledge_bases
    scope = ResourceScope(company_id=kb.c.company_id, kb_id=kb.c.id)
    return sa.and_(
        kb.c.tenant_id == principal.tenant_id,
        kb.c.status == "ACTIVE",
        kb.c.deleted_at.is_(None),
        kb.c.region.in_(principal.allowed_regions),
        kb.c.classification_floor <= principal.clearance_level,
        sa.or_(
            grant_exists(t.kb_grants, "kb_id", kb.c.id, principal, action, "ALLOW", scope),
            kb.c.visibility == "TENANT",
            sa.and_(
                kb.c.visibility == "COMPANY",
                active_assignment(principal, t.assignments.c.company_id == kb.c.company_id),
            ),
            sa.and_(
                kb.c.visibility == "DEPARTMENT",
                active_assignment(
                    principal,
                    subtree(
                        t.department_closure,
                        kb.c.access_department_id,
                        t.assignments.c.department_id,
                        kb.c.include_descendants,
                    ),
                ),
            ),
        ),
        ~grant_exists(t.kb_grants, "kb_id", kb.c.id, principal, action, "DENY", scope),
    )


def document_predicate(principal, action="document.read", *, unpublished=False, review=False):
    d, v, kb, a = t.documents, t.versions, t.knowledge_bases, t.assignments
    scope = ResourceScope(d.c.owning_company_id, d.c.owning_department_id, d.c.kb_id)
    allow = grant_exists(t.version_grants, "version_id", v.c.id, principal, action, "ALLOW", scope)
    deny = grant_exists(t.version_grants, "version_id", v.c.id, principal, action, "DENY", scope)
    visibility = sa.or_(
        v.c.visibility == "TENANT",
        sa.and_(
            v.c.visibility == "COMPANY",
            active_assignment(
                principal,
                subtree(
                    t.company_closure,
                    d.c.owning_company_id,
                    a.c.company_id,
                    v.c.include_descendants,
                ),
            ),
        ),
        sa.and_(
            v.c.visibility == "DEPARTMENT",
            active_assignment(
                principal,
                subtree(
                    t.department_closure,
                    sa.func.coalesce(v.c.access_department_id, d.c.owning_department_id),
                    a.c.department_id,
                    v.c.include_descendants,
                ),
            ),
        ),
        sa.and_(v.c.visibility == "PRIVATE", d.c.owner_member_id == principal.member_id),
    )
    visibility = sa.or_(visibility, sa.and_(v.c.visibility != "PRIVATE", allow))
    now = sa.func.clock_timestamp()
    # ABAC JSON uses a validated, non-executable DSL. Unknown keys fail closed.
    rules = v.c.abac_rules
    known_keys = rules.op("-")(
        sa.cast(
            ["allowed_regions", "allowed_company_ids", "required_position_ids"], sa.ARRAY(sa.Text)
        )
    )
    region_rule = sa.or_(
        ~rules.has_key("allowed_regions"),  # noqa: W601
        rules["allowed_regions"] == sa.cast([], t.JSONB),
        rules["allowed_regions"].op("?")(kb.c.region),
    )
    company_rule = sa.or_(
        ~rules.has_key("allowed_company_ids"),  # noqa: W601
        rules["allowed_company_ids"] == sa.cast([], t.JSONB),
        active_assignment(
            principal, rules["allowed_company_ids"].op("?")(sa.cast(a.c.company_id, sa.Text))
        ),
    )
    position_rule = sa.or_(
        ~rules.has_key("required_position_ids"),  # noqa: W601
        rules["required_position_ids"] == sa.cast([], t.JSONB),
        active_assignment(
            principal,
            a.c.company_id == d.c.owning_company_id,
            rules["required_position_ids"].op("?")(sa.cast(a.c.position_id, sa.Text)),
        ),
    )
    conditions = [
        d.c.tenant_id == principal.tenant_id,
        v.c.tenant_id == principal.tenant_id,
        d.c.deleted_at.is_(None),
        v.c.classification <= principal.clearance_level,
        rbac(principal, action, scope),
        kb_gate(principal),
        sa.true() if review else visibility,
        ~deny,
        known_keys == sa.cast({}, t.JSONB),
        region_rule,
        company_rule,
        position_rule,
    ]
    if not unpublished and action not in {"document.preview", "document.history.read"}:
        conditions += [
            d.c.current_version_id == v.c.id,
            v.c.review_status == "APPROVED",
            v.c.index_status == "READY",
            sa.exists(
                sa.select(1).where(
                    t.ingestion_runs.c.id == v.c.current_ingestion_run_id,
                    t.ingestion_runs.c.version_id == v.c.id,
                    t.ingestion_runs.c.state == "READY",
                )
            ),
            sa.or_(v.c.effective_from.is_(None), v.c.effective_from <= now),
            sa.or_(v.c.effective_until.is_(None), v.c.effective_until > now),
        ]
    return sa.and_(*conditions)


def document_query(principal, action="document.read", *, unpublished=False, review=False):
    d, v, kb = t.documents, t.versions, t.knowledge_bases
    return (
        sa.select(d.c.id, d.c.title, v.c.id.label("version_id"))
        .select_from(
            d.join(v, sa.and_(d.c.id == v.c.document_id, d.c.tenant_id == v.c.tenant_id)).join(
                kb, sa.and_(d.c.kb_id == kb.c.id, d.c.tenant_id == kb.c.tenant_id)
            )
        )
        .where(document_predicate(principal, action, unpublished=unpublished, review=review))
    )


async def require(session, principal, action, scope=ResourceScope()):
    if not await session.scalar(sa.select(rbac(principal, action, scope))):
        raise SecurityError(tenant_id=principal.tenant_id, actor_id=principal.member_id)
