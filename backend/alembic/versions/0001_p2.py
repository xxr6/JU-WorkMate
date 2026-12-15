"""P2 identity, organization, authorization and tenant isolation."""

import json
from pathlib import Path

from alembic import op

revision = "0001_p2"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text(encoding="utf-8"))
    for statement in snapshot["ddl"]:
        connection.exec_driver_sql(statement)
    for table_name in snapshot["tenant_tables"]:
        name = connection.dialect.identifier_preparer.quote(table_name)
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
        op.execute(
            f"CREATE POLICY tenant_isolation ON {name} USING ({predicate}) WITH CHECK ({predicate})"
        )
    for code in snapshot["permissions"]:
        connection.exec_driver_sql("INSERT INTO permissions(code) VALUES ($1)", (code,))
    # Even accidental broad UPDATE grants cannot mutate audit evidence.
    op.execute("""CREATE FUNCTION reject_audit_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Audit events are append only'; END $$""")
    op.execute(
        "CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON audit_events "
        "FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation()"
    )


def downgrade():
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text(encoding="utf-8"))
    for statement in snapshot["drop"]:
        op.get_bind().exec_driver_sql(statement)
    op.execute("DROP FUNCTION reject_audit_mutation()")
