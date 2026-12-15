import asyncio
import json

import httpx
import sqlalchemy as sa

from app.core.config import PROJECT_ROOT, load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database
from app.modules.identity.security import decode_access
from app.modules.identity.service import authenticated
from app.modules.retrieval.service import vector_candidates


async def main():
    cfg = load_settings(PROJECT_ROOT / ".env.local")
    access = json.loads((PROJECT_ROOT / "runtime/dev-access.json").read_text())
    database = Database(cfg)
    try:
        with httpx.Client(trust_env=False) as client:
            result = client.post(
                "http://127.0.0.1:8000/api/v1/auth/login",
                json={"tenant_id": access["tenant_id"], **access["employee"]},
            )
            result.raise_for_status()
            token = result.json()["access_token"]
        tid = decode_access(token, cfg)["tid"]
        async with database.transaction(tid) as session:
            principal = await authenticated(session, token, cfg, tid)
            versions = (
                await session.scalars(
                    sa.select(t.documents.c.current_version_id).where(
                        t.documents.c.current_version_id.is_not(None)
                    )
                )
            ).all()
        rows = await vector_candidates(database, cfg, principal, "文档审核发布", versions)
        print("Authorized vector candidates:", len(rows))
    except Exception as exc:
        print("Vector probe:", type(exc).__name__, "code:", getattr(exc, "code", ""))
        if isinstance(exc, (ValueError, KeyError)):
            print("Local diagnostic:", str(exc))
        if isinstance(exc, httpx.HTTPStatusError):
            print("HTTP status:", exc.response.status_code)
        raise SystemExit(1) from None
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
