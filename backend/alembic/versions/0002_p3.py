"""Immutable sources, review/publish workflow and durable asynchronous ingestion."""

import json
from pathlib import Path

from alembic import op

revision = "0002_p3"
down_revision = "0001_p2"
branch_labels = None
depends_on = None


def upgrade():
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text())
    connection = op.get_bind()
    for sql in snapshot["ddl"]:
        connection.exec_driver_sql(sql)
    for table in snapshot["tenant_tables"]:
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
        op.execute(
            f'CREATE POLICY tenant_isolation ON "{table}" USING ({predicate}) '
            f"WITH CHECK ({predicate})"
        )
    op.execute("""CREATE FUNCTION freeze_submitted_version() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF OLD.frozen_hash IS NOT NULL AND
          (NEW.source_object_id,NEW.content_sha256,NEW.classification,NEW.visibility,
           NEW.include_descendants,NEW.effective_from,NEW.effective_until,NEW.abac_rules,NEW.frozen_hash)
          IS DISTINCT FROM
          (OLD.source_object_id,OLD.content_sha256,OLD.classification,OLD.visibility,
           OLD.include_descendants,OLD.effective_from,OLD.effective_until,OLD.abac_rules,OLD.frozen_hash)
        THEN RAISE EXCEPTION 'Submitted version is immutable'; END IF;
        RETURN NEW;
      END $$""")
    op.execute(
        "CREATE TRIGGER version_frozen BEFORE UPDATE ON document_versions "
        "FOR EACH ROW EXECUTE FUNCTION freeze_submitted_version()"
    )
    op.execute("""CREATE FUNCTION freeze_version_grants() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP IN ('UPDATE','DELETE') AND EXISTS(SELECT 1 FROM document_versions
           WHERE id=OLD.version_id AND tenant_id=OLD.tenant_id AND frozen_hash IS NOT NULL)
        THEN RAISE EXCEPTION 'Submitted ACL is immutable'; END IF;
        IF TG_OP IN ('UPDATE','INSERT') AND EXISTS(SELECT 1 FROM document_versions
           WHERE id=NEW.version_id AND tenant_id=NEW.tenant_id AND frozen_hash IS NOT NULL)
        THEN RAISE EXCEPTION 'Submitted ACL is immutable'; END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;
      END $$""")
    op.execute(
        "CREATE TRIGGER grants_frozen BEFORE INSERT OR UPDATE OR DELETE ON version_grants "
        "FOR EACH ROW EXECUTE FUNCTION freeze_version_grants()"
    )
    for table in ("review_events", "publication_events"):
        op.execute(
            f'CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON "{table}" '
            "FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation()"
        )


def downgrade():
    op.execute("DROP TRIGGER grants_frozen ON version_grants")
    op.execute("DROP FUNCTION freeze_version_grants()")
    op.execute("DROP TRIGGER version_frozen ON document_versions")
    op.execute("DROP FUNCTION freeze_submitted_version()")
    snapshot = json.loads(Path(__file__).with_suffix(".schema.json").read_text())
    for sql in snapshot["drop"]:
        op.get_bind().exec_driver_sql(sql)
