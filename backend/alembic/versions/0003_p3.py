"""Global embedding profile guard and explicitly requested scheduled publication."""

import json
from pathlib import Path

from alembic import op

revision = "0003_p3"
down_revision = "0002_p3"
branch_labels = None
depends_on = None


def upgrade():
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text())
    for statement in snapshot["ddl"]:
        op.get_bind().exec_driver_sql(statement)
    op.execute("ALTER TABLE scheduled_publications ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE scheduled_publications FORCE ROW LEVEL SECURITY")
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    op.execute(
        f"CREATE POLICY tenant_isolation ON scheduled_publications USING ({predicate}) "
        f"WITH CHECK ({predicate})"
    )
    op.execute(
        "CREATE TRIGGER profile_immutable BEFORE UPDATE OR DELETE ON embedding_profiles "
        "FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation()"
    )
    op.execute("""CREATE OR REPLACE FUNCTION freeze_submitted_version() RETURNS trigger
      LANGUAGE plpgsql AS $$ BEGIN
        IF OLD.frozen_hash IS NOT NULL AND
          (NEW.source_object_id,NEW.content_sha256,NEW.filename,NEW.byte_size,NEW.mime_type,
           NEW.classification,NEW.visibility,NEW.include_descendants,NEW.effective_from,
           NEW.effective_until,NEW.abac_rules,NEW.frozen_hash)
          IS DISTINCT FROM
          (OLD.source_object_id,OLD.content_sha256,OLD.filename,OLD.byte_size,OLD.mime_type,
           OLD.classification,OLD.visibility,OLD.include_descendants,OLD.effective_from,
           OLD.effective_until,OLD.abac_rules,OLD.frozen_hash)
        THEN RAISE EXCEPTION 'Submitted version is immutable'; END IF; RETURN NEW;
      END $$""")


def downgrade():
    op.execute("DROP TABLE scheduled_publications")
    op.execute("DROP TABLE embedding_profiles")
