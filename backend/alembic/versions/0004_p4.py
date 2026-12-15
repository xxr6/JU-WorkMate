"""Authorized retrieval, encrypted conversation evidence and outbound model policy."""

import json
from pathlib import Path

from alembic import op

revision = "0004_p4"
down_revision = "0003_p3"
branch_labels = None
depends_on = None


def upgrade():
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text())
    for sql in snapshot["ddl"]:
        op.get_bind().exec_driver_sql(sql)
    for name in snapshot["tables"]:
        op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
        predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
        op.execute(
            f'CREATE POLICY tenant_isolation ON "{name}" USING ({predicate}) '
            f"WITH CHECK ({predicate})"
        )
    op.execute(
        "ALTER TABLE document_versions ADD COLUMN external_processing_allowed "
        "boolean NOT NULL DEFAULT false"
    )
    op.execute("""CREATE FUNCTION freeze_external_policy() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN IF OLD.frozen_hash IS NOT NULL AND NEW.external_processing_allowed IS DISTINCT FROM
      OLD.external_processing_allowed THEN RAISE EXCEPTION 'Submitted policy is immutable'; END IF;
      RETURN NEW; END $$""")
    op.execute(
        "CREATE TRIGGER external_policy_frozen BEFORE UPDATE ON document_versions "
        "FOR EACH ROW EXECUTE FUNCTION freeze_external_policy()"
    )
    for table in ("retrieval_hits", "model_calls", "answer_citations"):
        op.execute(
            f'CREATE TRIGGER evidence_append_only BEFORE UPDATE OR DELETE ON "{table}" '
            "FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation()"
        )
    op.execute(
        "INSERT INTO permissions(code) VALUES ('audit.evidence.read') ON CONFLICT DO NOTHING"
    )
    connection = op.get_bind()
    tenant_ids = connection.exec_driver_sql("SELECT id FROM tenants").scalars().all()
    for tenant_id in tenant_ids:
        connection.exec_driver_sql(
            "SELECT set_config('app.tenant_id',$1,true)", (str(tenant_id),)
        )
        connection.exec_driver_sql(
            "INSERT INTO role_permissions(id,tenant_id,role_id,permission_code) "
            "SELECT md5(id::text || 'audit.evidence.read')::uuid,tenant_id,id,"
            "'audit.evidence.read' "
            "FROM roles WHERE code='tenant-admin' AND system_managed "
            "ON CONFLICT DO NOTHING"
        )
    connection.exec_driver_sql("SELECT set_config('app.tenant_id','',true)")


def downgrade():
    op.execute("DROP TRIGGER external_policy_frozen ON document_versions")
    op.execute("DROP FUNCTION freeze_external_policy()")
    op.execute("ALTER TABLE document_versions DROP COLUMN external_processing_allowed")
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text())
    for name in reversed(snapshot["tables"]):
        op.execute(f'DROP TABLE "{name}"')
