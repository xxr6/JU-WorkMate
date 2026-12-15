import asyncio

import sqlalchemy as sa

from alembic import context
from app.core.config import load_settings
from app.infrastructure.database import Database
from app.infrastructure.tables import metadata


def migrate(connection):
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()


async def online():
    settings = load_settings()
    database = Database(settings, migration=True)
    try:
        async with database.engine.begin() as connection:
            # Explicitly managed schema only; never write into an existing unrelated schema.
            await connection.execute(
                sa.schema.CreateSchema(settings.postgres_schema, if_not_exists=True)
            )
            await connection.run_sync(migrate)
    finally:
        await database.close()


if context.is_offline_mode():
    raise RuntimeError("Use online migrations with a dedicated migration credential")
elif context.config.attributes.get("connection") is not None:
    migrate(context.config.attributes["connection"])
else:
    asyncio.run(online())
