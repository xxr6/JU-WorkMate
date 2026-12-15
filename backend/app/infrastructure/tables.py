"""P2 relational schema. Tenant references always carry the tenant key."""

from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

metadata = sa.MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_N_name)s",
        "pk": "pk_%(table_name)s",
    }
)


def column(name, type_, **kwargs):
    return sa.Column(name, type_, **kwargs)


def reference(name, target):
    return sa.ForeignKeyConstraint(["tenant_id", name], [f"{target}.tenant_id", f"{target}.id"])


def tenant_table(name, *items):
    return sa.Table(
        name,
        metadata,
        column("id", UUID, primary_key=True, default=uuid4),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "id"),
        *items,
    )


tenants = sa.Table(
    "tenants",
    metadata,
    column("id", UUID, primary_key=True, default=uuid4),
    column("code", sa.String(64), unique=True, nullable=False),
    column("name", sa.String(200), nullable=False),
    column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
    column("region", sa.String(64), nullable=False),
    column("policy_epoch", sa.BigInteger, nullable=False, server_default="1"),
)
users = sa.Table(
    "users",
    metadata,
    column("id", UUID, primary_key=True, default=uuid4),
    column("login_name", sa.String(128), unique=True, nullable=False),
    column("password_hash", sa.Text, nullable=False),
    column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
)
members = tenant_table(
    "tenant_members",
    sa.Column("user_id", UUID, sa.ForeignKey("users.id"), nullable=False),
    column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
    column("deleted_at", sa.DateTime(timezone=True)),
    column("clearance_level", sa.SmallInteger, nullable=False, server_default="0"),
    column("allowed_regions", ARRAY(sa.Text), nullable=False),
    sa.UniqueConstraint("tenant_id", "user_id"),
    sa.CheckConstraint("clearance_level BETWEEN 0 AND 3", name="clearance"),
)
companies = tenant_table(
    "companies",
    column("parent_id", UUID),
    column("code", sa.String(64), nullable=False),
    column("name", sa.String(200), nullable=False),
    column("country_code", sa.String(2), nullable=False),
    column("data_region", sa.String(64), nullable=False),
    reference("parent_id", "companies"),
    sa.UniqueConstraint("tenant_id", "code"),
)
departments = tenant_table(
    "departments",
    column("company_id", UUID, nullable=False),
    column("parent_id", UUID),
    column("code", sa.String(64), nullable=False),
    column("name", sa.String(200), nullable=False),
    reference("company_id", "companies"),
    sa.UniqueConstraint("tenant_id", "company_id", "id"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "company_id", "parent_id"],
        ["departments.tenant_id", "departments.company_id", "departments.id"],
    ),
    sa.UniqueConstraint("tenant_id", "company_id", "code"),
)


def closure(name, target):
    return tenant_table(
        name,
        column("ancestor_id", UUID, nullable=False),
        column("descendant_id", UUID, nullable=False),
        column("depth", sa.Integer, nullable=False),
        reference("ancestor_id", target),
        reference("descendant_id", target),
        sa.UniqueConstraint("tenant_id", "ancestor_id", "descendant_id"),
        sa.CheckConstraint("depth >= 0", name="depth"),
    )


company_closure = closure("company_closure", "companies")
department_closure = closure("department_closure", "departments")
positions = tenant_table(
    "positions",
    column("company_id", UUID, nullable=False),
    column("code", sa.String(64), nullable=False),
    column("name", sa.String(200), nullable=False),
    reference("company_id", "companies"),
    sa.UniqueConstraint("tenant_id", "company_id", "id"),
    sa.UniqueConstraint("tenant_id", "company_id", "code"),
)
assignments = tenant_table(
    "assignments",
    column("member_id", UUID, nullable=False),
    column("company_id", UUID, nullable=False),
    column("department_id", UUID, nullable=False),
    column("position_id", UUID),
    column("is_primary", sa.Boolean, nullable=False, server_default=sa.false()),
    column("starts_at", sa.DateTime(timezone=True)),
    column("ends_at", sa.DateTime(timezone=True)),
    reference("member_id", "tenant_members"),
    reference("company_id", "companies"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "company_id", "department_id"],
        ["departments.tenant_id", "departments.company_id", "departments.id"],
    ),
    sa.ForeignKeyConstraint(
        ["tenant_id", "company_id", "position_id"],
        ["positions.tenant_id", "positions.company_id", "positions.id"],
    ),
    sa.CheckConstraint(
        "ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at", name="interval"
    ),
)
permissions = sa.Table("permissions", metadata, column("code", sa.String(80), primary_key=True))
roles = tenant_table(
    "roles",
    column("code", sa.String(64), nullable=False),
    column("name", sa.String(200), nullable=False),
    column("system_managed", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.UniqueConstraint("tenant_id", "code"),
)
role_permissions = tenant_table(
    "role_permissions",
    column("role_id", UUID, nullable=False),
    sa.Column("permission_code", sa.String(80), sa.ForeignKey("permissions.code"), nullable=False),
    reference("role_id", "roles"),
    sa.UniqueConstraint("tenant_id", "role_id", "permission_code"),
)
knowledge_bases = tenant_table(
    "knowledge_bases",
    column("company_id", UUID, nullable=False),
    column("owner_member_id", UUID, nullable=False),
    column("name", sa.String(200), nullable=False),
    column("region", sa.String(64), nullable=False),
    column("classification_floor", sa.SmallInteger, nullable=False, server_default="0"),
    column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
    column("visibility", sa.String(16), nullable=False, server_default="LEGACY"),
    column("access_department_id", UUID),
    reference("access_department_id", "departments"),
    column("include_descendants", sa.Boolean, nullable=False, server_default=sa.false()),
    column("deleted_at", sa.DateTime(timezone=True)),
    reference("company_id", "companies"),
    reference("owner_member_id", "tenant_members"),
    sa.CheckConstraint("classification_floor BETWEEN 0 AND 3", name="classification"),
)
role_bindings = tenant_table(
    "role_bindings",
    column("member_id", UUID, nullable=False),
    column("role_id", UUID, nullable=False),
    column("scope_type", sa.String(16), nullable=False),
    column("company_id", UUID),
    column("department_id", UUID),
    column("kb_id", UUID),
    column("include_descendants", sa.Boolean, nullable=False, server_default=sa.false()),
    reference("member_id", "tenant_members"),
    reference("role_id", "roles"),
    reference("company_id", "companies"),
    reference("department_id", "departments"),
    reference("kb_id", "knowledge_bases"),
    sa.CheckConstraint(
        "(scope_type = 'TENANT' AND num_nonnulls(company_id,department_id,kb_id)=0) OR "
        "(scope_type = 'COMPANY' AND company_id IS NOT NULL AND "
        "num_nonnulls(company_id,department_id,kb_id)=1) OR "
        "(scope_type = 'DEPARTMENT' AND department_id IS NOT NULL AND "
        "num_nonnulls(company_id,department_id,kb_id)=1) OR "
        "(scope_type = 'KB' AND kb_id IS NOT NULL AND "
        "num_nonnulls(company_id,department_id,kb_id)=1)",
        name="scope",
    ),
)


def grant_table(name, resource_column, target):
    return tenant_table(
        name,
        column(resource_column, UUID, nullable=False),
        reference(resource_column, target),
        column("effect", sa.String(5), nullable=False),
        column("action", sa.String(80), nullable=False),
        *[
            column(key, UUID)
            for key in ("member_id", "company_id", "department_id", "position_id", "role_id")
        ],
        reference("member_id", "tenant_members"),
        reference("company_id", "companies"),
        reference("department_id", "departments"),
        reference("position_id", "positions"),
        reference("role_id", "roles"),
        column("include_descendants", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.CheckConstraint("effect IN ('ALLOW','DENY')", name="effect"),
        sa.CheckConstraint(
            "num_nonnulls(member_id,company_id,department_id,position_id,role_id)=1", name="subject"
        ),
    )


kb_grants = grant_table("kb_grants", "kb_id", "knowledge_bases")
documents = tenant_table(
    "documents",
    column("kb_id", UUID, nullable=False),
    column("owner_member_id", UUID, nullable=False),
    column("owning_company_id", UUID, nullable=False),
    column("owning_department_id", UUID),
    column("title", sa.String(300), nullable=False),
    column("current_version_id", UUID),
    column("policy_revision", sa.BigInteger, nullable=False, server_default="1"),
    column("deleted_at", sa.DateTime(timezone=True)),
    reference("kb_id", "knowledge_bases"),
    reference("owner_member_id", "tenant_members"),
    reference("owning_company_id", "companies"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "owning_company_id", "owning_department_id"],
        ["departments.tenant_id", "departments.company_id", "departments.id"],
    ),
)
versions = tenant_table(
    "document_versions",
    column("document_id", UUID, nullable=False),
    column("version_no", sa.Integer, nullable=False),
    column("classification", sa.SmallInteger, nullable=False),
    column("visibility", sa.String(16), nullable=False),
    column("access_department_id", UUID),
    reference("access_department_id", "departments"),
    column("include_descendants", sa.Boolean, nullable=False, server_default=sa.false()),
    column("effective_from", sa.DateTime(timezone=True)),
    column("effective_until", sa.DateTime(timezone=True)),
    column("review_status", sa.String(16), nullable=False, server_default="DRAFT"),
    column("index_status", sa.String(16), nullable=False, server_default="PENDING"),
    column("abac_rules", JSONB, nullable=False, server_default="{}"),
    reference("document_id", "documents"),
    sa.UniqueConstraint("tenant_id", "document_id", "id"),
    sa.UniqueConstraint("tenant_id", "document_id", "version_no"),
    sa.CheckConstraint("classification BETWEEN 0 AND 3", name="classification"),
    sa.CheckConstraint(
        "visibility IN ('TENANT','COMPANY','DEPARTMENT','TARGETED','PRIVATE')", name="visibility"
    ),
    sa.CheckConstraint(
        "effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from",
        name="interval",
    ),
)
documents.append_constraint(
    sa.ForeignKeyConstraint(
        ["tenant_id", "id", "current_version_id"],
        ["document_versions.tenant_id", "document_versions.document_id", "document_versions.id"],
        name="fk_document_current_version",
        use_alter=True,
        deferrable=True,
        initially="DEFERRED",
    )
)
version_grants = grant_table("version_grants", "version_id", "document_versions")
sessions = tenant_table(
    "sessions",
    column("member_id", UUID, nullable=False),
    column("refresh_token_hash", sa.String(64), nullable=False),
    column("expires_at", sa.DateTime(timezone=True), nullable=False),
    column("revoked_at", sa.DateTime(timezone=True)),
    column("token_version", sa.Integer, nullable=False, server_default="1"),
    reference("member_id", "tenant_members"),
)
refresh_history = tenant_table(
    "refresh_history",
    column("session_id", UUID, nullable=False),
    reference("session_id", "sessions"),
    column("token_hash", sa.String(64), nullable=False),
    sa.UniqueConstraint("tenant_id", "session_id", "token_hash"),
)
audit_events = tenant_table(
    "audit_events",
    column("actor_id", UUID),
    column("action", sa.String(80), nullable=False),
    column("resource_type", sa.String(64), nullable=False),
    column("resource_id", UUID),
    column("outcome", sa.String(16), nullable=False),
    column("reason_code", sa.String(80)),
    column("trace_id", sa.String(32)),
)
login_attempts = sa.Table(
    "login_attempts",
    metadata,
    column("key", sa.String(64), primary_key=True),
    column("window_start", sa.DateTime(timezone=True), nullable=False),
    column("attempts", sa.Integer, nullable=False),
)

versions.append_constraint(
    sa.CheckConstraint(
        "jsonb_typeof(abac_rules) = 'object' AND "
        "(NOT abac_rules ? 'allowed_regions' OR "
        "jsonb_typeof(abac_rules->'allowed_regions')='array') AND "
        "(NOT abac_rules ? 'allowed_company_ids' OR "
        "jsonb_typeof(abac_rules->'allowed_company_ids')='array') AND "
        "(NOT abac_rules ? 'required_position_ids' OR "
        "jsonb_typeof(abac_rules->'required_position_ids')='array')",
        name="abac_shape",
    )
)
sa.Index(
    "uq_assignment_primary",
    assignments.c.tenant_id,
    assignments.c.member_id,
    unique=True,
    postgresql_where=assignments.c.is_primary,
)
storage_objects = tenant_table(
    "storage_objects",
    column("bucket", sa.String(200), nullable=False),
    column("object_key", sa.Text, nullable=False),
    column("object_version_id", sa.String(200)),
    column("sha256", sa.String(64), nullable=False),
    column("byte_size", sa.BigInteger, nullable=False),
    column("mime_type", sa.String(200), nullable=False),
    column("region", sa.String(64), nullable=False),
    column("state", sa.String(16), nullable=False, server_default="STORED"),
    sa.UniqueConstraint("tenant_id", "bucket", "object_key"),
)
for field in (
    column("source_object_id", UUID),
    column("content_sha256", sa.String(64)),
    column("filename", sa.String(255)),
    column("byte_size", sa.BigInteger),
    column("mime_type", sa.String(200)),
    column("frozen_hash", sa.String(64)),
    column("current_ingestion_run_id", UUID),
    column("error_code", sa.String(80)),
):
    versions.append_column(field)
versions.append_constraint(reference("source_object_id", "storage_objects"))
ingestion_runs = tenant_table(
    "ingestion_runs",
    column("version_id", UUID, nullable=False),
    reference("version_id", "document_versions"),
    column("generation", sa.Integer, nullable=False),
    column("state", sa.String(20), nullable=False, server_default="PENDING"),
    column("parser_version", sa.String(64), nullable=False, server_default="p3-v1"),
    column("chunker_config", JSONB, nullable=False),
    column("embedding_model", sa.String(200)),
    column("embedding_dimension", sa.Integer),
    column("collection_name", sa.String(100)),
    column("manifest_object_id", UUID),
    reference("manifest_object_id", "storage_objects"),
    column("finished_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint("tenant_id", "version_id", "generation"),
    sa.UniqueConstraint("tenant_id", "version_id", "id"),
)
versions.append_constraint(
    sa.ForeignKeyConstraint(
        ["tenant_id", "id", "current_ingestion_run_id"],
        ["ingestion_runs.tenant_id", "ingestion_runs.version_id", "ingestion_runs.id"],
        name="fk_version_current_ingestion",
        use_alter=True,
        deferrable=True,
        initially="DEFERRED",
    )
)
chunks = tenant_table(
    "chunks",
    column("version_id", UUID, nullable=False),
    reference("version_id", "document_versions"),
    column("ingestion_run_id", UUID, nullable=False),
    reference("ingestion_run_id", "ingestion_runs"),
    column("ordinal", sa.Integer, nullable=False),
    column("text_body", sa.Text, nullable=False),
    column("text_sha256", sa.String(64), nullable=False),
    column("locator", JSONB, nullable=False),
    column("heading_path", ARRAY(sa.Text), nullable=False),
    sa.UniqueConstraint("tenant_id", "ingestion_run_id", "ordinal"),
)
jobs = tenant_table(
    "jobs",
    column("run_id", UUID, nullable=False),
    reference("run_id", "ingestion_runs"),
    column("status", sa.String(16), nullable=False, server_default="PENDING"),
    column("attempts", sa.Integer, nullable=False, server_default="0"),
    column("lease_until", sa.DateTime(timezone=True)),
    column("claim_token", UUID),
    column(
        "next_retry_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    column("error_code", sa.String(80)),
    column("progress", sa.Integer, nullable=False, server_default="0"),
    sa.UniqueConstraint("tenant_id", "run_id"),
)
outbox_events = tenant_table(
    "outbox_events",
    column("job_id", UUID, nullable=False),
    reference("job_id", "jobs"),
    column(
        "available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    column("dispatched_at", sa.DateTime(timezone=True)),
    column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.UniqueConstraint("tenant_id", "job_id"),
)
review_requests = tenant_table(
    "review_requests",
    column("version_id", UUID, nullable=False),
    reference("version_id", "document_versions"),
    column("submitted_by", UUID, nullable=False),
    reference("submitted_by", "tenant_members"),
    column("status", sa.String(16), nullable=False, server_default="SUBMITTED"),
    column("decided_by", UUID),
    reference("decided_by", "tenant_members"),
    column("decided_at", sa.DateTime(timezone=True)),
    column("reason", sa.String(1000)),
    sa.UniqueConstraint("tenant_id", "version_id"),
)
review_events = tenant_table(
    "review_events",
    column("review_request_id", UUID, nullable=False),
    reference("review_request_id", "review_requests"),
    column("actor_id", UUID, nullable=False),
    reference("actor_id", "tenant_members"),
    column("action", sa.String(32), nullable=False),
    column("reason", sa.String(1000)),
    column("snapshot_hash", sa.String(64), nullable=False),
)
publication_events = tenant_table(
    "publication_events",
    column("document_id", UUID, nullable=False),
    reference("document_id", "documents"),
    column("from_version_id", UUID),
    reference("from_version_id", "document_versions"),
    column("to_version_id", UUID),
    reference("to_version_id", "document_versions"),
    column("actor_id", UUID, nullable=False),
    reference("actor_id", "tenant_members"),
    column("action", sa.String(32), nullable=False),
)
idempotency_records = tenant_table(
    "idempotency_records",
    column("member_id", UUID, nullable=False),
    reference("member_id", "tenant_members"),
    column("route", sa.String(200), nullable=False),
    column("key", sa.String(128), nullable=False),
    column("request_hash", sa.String(64), nullable=False),
    column("response", JSONB, nullable=False),
    column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("tenant_id", "member_id", "route", "key"),
)
embedding_profiles = sa.Table(
    "embedding_profiles",
    metadata,
    column("id", UUID, primary_key=True, default=uuid4),
    column("collection_name", sa.String(100), nullable=False, unique=True),
    column("provider_fingerprint", sa.String(64), nullable=False),
    column("embedding_model", sa.String(200)),
    column("dimension", sa.Integer, nullable=False),
    column("region", sa.String(64), nullable=False),
)
scheduled_publications = tenant_table(
    "scheduled_publications",
    column("version_id", UUID, nullable=False),
    reference("version_id", "document_versions"),
    column("actor_id", UUID, nullable=False),
    reference("actor_id", "tenant_members"),
    column("expected_current_version_id", UUID),
    reference("expected_current_version_id", "document_versions"),
    column("due_at", sa.DateTime(timezone=True), nullable=False),
    column("status", sa.String(16), nullable=False, server_default="PENDING"),
    column("error_code", sa.String(80)),
    sa.UniqueConstraint("tenant_id", "version_id"),
)
versions.append_column(
    column("external_processing_allowed", sa.Boolean, nullable=False, server_default=sa.false())
)


def model_policy(name, *extra):
    return tenant_table(
        name,
        *extra,
        column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        column("providers", ARRAY(sa.Text), nullable=False),
        column("regions", ARRAY(sa.Text), nullable=False),
        column("max_classification", sa.SmallInteger, nullable=False, server_default="0"),
        sa.CheckConstraint("max_classification BETWEEN 0 AND 3", name="classification"),
    )


tenant_model_policies = model_policy("tenant_model_policies", sa.UniqueConstraint("tenant_id"))
company_model_policies = model_policy(
    "company_model_policies",
    column("company_id", UUID, nullable=False),
    reference("company_id", "companies"),
    sa.UniqueConstraint("tenant_id", "company_id"),
)
conversations = tenant_table(
    "conversations",
    column("owner_member_id", UUID, nullable=False),
    reference("owner_member_id", "tenant_members"),
    column("title", sa.String(200), nullable=False),
    column("deleted_at", sa.DateTime(timezone=True)),
)
query_runs = tenant_table(
    "query_runs",
    column("actor_id", UUID, nullable=False),
    reference("actor_id", "tenant_members"),
    column("conversation_id", UUID),
    reference("conversation_id", "conversations"),
    column("trace_id", sa.String(32)),
    column("query_hash", sa.String(64), nullable=False),
    column("query_ciphertext", sa.LargeBinary, nullable=False),
    column("policy_epoch", sa.BigInteger, nullable=False),
    column("pipeline_revision", sa.String(32), nullable=False),
    column("status", sa.String(32), nullable=False, server_default="RUNNING"),
    column("error_code", sa.String(80)),
    column("finished_at", sa.DateTime(timezone=True)),
)
retrieval_hits = tenant_table(
    "retrieval_hits",
    column("query_run_id", UUID, nullable=False),
    reference("query_run_id", "query_runs"),
    column("chunk_id", UUID, nullable=False),
    reference("chunk_id", "chunks"),
    column("version_id", UUID, nullable=False),
    reference("version_id", "document_versions"),
    column("ingestion_run_id", UUID, nullable=False),
    reference("ingestion_run_id", "ingestion_runs"),
    column("stage", sa.String(32), nullable=False),
    column("rank", sa.Integer, nullable=False),
    column("score", sa.Float),
    column("authorized", sa.Boolean, nullable=False),
    column("content_sha256", sa.String(64)),
    column("policy_revision", sa.BigInteger),
)
model_calls = tenant_table(
    "model_calls",
    column("query_run_id", UUID, nullable=False),
    reference("query_run_id", "query_runs"),
    column("provider", sa.String(32), nullable=False),
    column("model", sa.String(200)),
    column("input_digest", sa.String(64), nullable=False),
    column("output_digest", sa.String(64)),
    column("request_id", sa.String(200)),
    column("latency_ms", sa.Integer),
    column("usage", JSONB, nullable=False, server_default="{}"),
    column("status", sa.String(32), nullable=False),
    column("snapshot_ciphertext", sa.LargeBinary),
)
messages = tenant_table(
    "messages",
    column("conversation_id", UUID, nullable=False),
    reference("conversation_id", "conversations"),
    column("query_run_id", UUID, nullable=False),
    reference("query_run_id", "query_runs"),
    column("role", sa.String(16), nullable=False),
    column("content_ciphertext", sa.LargeBinary, nullable=False),
    column("status", sa.String(32), nullable=False),
)
answer_citations = tenant_table(
    "answer_citations",
    column("message_id", UUID, nullable=False),
    reference("message_id", "messages"),
    column("query_run_id", UUID, nullable=False),
    reference("query_run_id", "query_runs"),
    column("chunk_id", UUID, nullable=False),
    reference("chunk_id", "chunks"),
    column("version_id", UUID, nullable=False),
    reference("version_id", "document_versions"),
    column("ingestion_run_id", UUID, nullable=False),
    reference("ingestion_run_id", "ingestion_runs"),
    column("content_sha256", sa.String(64), nullable=False),
    column("locator_snapshot", JSONB, nullable=False),
    column("label", sa.String(16), nullable=False),
)
TENANT_TABLES = [table for table in metadata.sorted_tables if "tenant_id" in table.c]
for table in TENANT_TABLES:
    sa.Index(f"ix_{table.name}_tenant", table.c.tenant_id)
sa.Index("ix_assignments_member", assignments.c.tenant_id, assignments.c.member_id)
sa.Index("ix_audit_time", audit_events.c.tenant_id, audit_events.c.created_at)

MANAGEMENT_PERMISSIONS = {
    "system.manage",
    "audit.evidence.read",
    "organization.read",
    "organization.manage",
    "member.manage",
    "role.manage",
    "audit.read",
    "kb.manage",
    "kb.read",
    "policy.manage",
}
DOCUMENT_PERMISSIONS = {
    "document.metadata",
    "document.read",
    "document.download",
    "document.history.read",
    "document.preview",
    "document.upload",
    "document.approve",
    "document.publish",
    "document.withdraw",
    "document.delete",
}
PERMISSIONS = MANAGEMENT_PERMISSIONS | DOCUMENT_PERMISSIONS
