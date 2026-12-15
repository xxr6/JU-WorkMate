"""Explicit library/document sharing scopes and auditable soft deletion."""

from alembic import op

revision = "0005_business"
down_revision = "0004_p4"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE tenant_members ADD COLUMN deleted_at timestamptz")
    op.execute(
        "ALTER TABLE knowledge_bases ADD COLUMN visibility varchar(16) NOT NULL DEFAULT 'LEGACY', "
        "ADD COLUMN access_department_id uuid, "
        "ADD COLUMN include_descendants boolean NOT NULL DEFAULT false, "
        "ADD COLUMN deleted_at timestamptz, "
        "ADD CONSTRAINT kb_access_department FOREIGN KEY (tenant_id,access_department_id) "
        "REFERENCES departments(tenant_id,id), "
        "ADD CONSTRAINT kb_visibility CHECK (visibility IN ('LEGACY','TENANT','COMPANY',"
        "'DEPARTMENT'))"
    )
    op.execute(
        "ALTER TABLE document_versions ADD COLUMN access_department_id uuid, "
        "ADD CONSTRAINT version_access_department FOREIGN KEY (tenant_id,access_department_id) "
        "REFERENCES departments(tenant_id,id)"
    )
    op.execute("""CREATE FUNCTION freeze_department_policy() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN IF OLD.frozen_hash IS NOT NULL AND NEW.access_department_id IS DISTINCT FROM
      OLD.access_department_id THEN RAISE EXCEPTION 'Submitted policy is immutable'; END IF;
      RETURN NEW; END $$""")
    op.execute(
        "CREATE TRIGGER department_policy_frozen BEFORE UPDATE ON document_versions "
        "FOR EACH ROW EXECUTE FUNCTION freeze_department_policy()"
    )
    op.execute("INSERT INTO permissions(code) VALUES ('system.manage') ON CONFLICT DO NOTHING")
    connection = op.get_bind()
    for tenant_id in connection.exec_driver_sql("SELECT id FROM tenants").scalars().all():
        connection.exec_driver_sql("SELECT set_config('app.tenant_id',$1,true)", (str(tenant_id),))
        connection.exec_driver_sql(
            "INSERT INTO role_permissions(id,tenant_id,role_id,permission_code) "
            "SELECT md5(id::text || 'system.manage')::uuid,tenant_id,id,'system.manage' "
            "FROM roles WHERE code='tenant-admin' AND system_managed ON CONFLICT DO NOTHING"
        )
    connection.exec_driver_sql("SELECT set_config('app.tenant_id','',true)")


def downgrade():
    op.execute("DROP TRIGGER department_policy_frozen ON document_versions")
    op.execute("DROP FUNCTION freeze_department_policy()")
    op.execute("ALTER TABLE document_versions DROP COLUMN access_department_id")
    op.execute(
        "ALTER TABLE knowledge_bases DROP COLUMN deleted_at, DROP COLUMN visibility, "
        "DROP COLUMN access_department_id, DROP COLUMN include_descendants"
    )
    op.execute("ALTER TABLE tenant_members DROP COLUMN deleted_at")
