"""Idempotent, isolated Internet-company demo; never run against a production namespace."""

import asyncio
import json
import re
from uuid import UUID, uuid4

import httpx
import sqlalchemy as sa

from app.core.config import PROJECT_ROOT, load_settings
from app.infrastructure import tables as t
from app.infrastructure.database import Database
from app.infrastructure.storage import ObjectStore
from app.modules.audit.service import record
from app.modules.identity.security import hasher
from app.modules.organization.service import rebuild_closure
from app.workers.ingestion import IngestionWorker


async def setup():
    runtime_file = PROJECT_ROOT / ".env.local"
    runtime = load_settings(runtime_file)
    if runtime.postgres_schema != "jwm_local" or runtime.is_production:
        raise SystemExit("Demo setup only supports the isolated jwm_local development schema")
    text = runtime_file.read_text(encoding="utf-8")
    text = (
        re.sub(r"(?m)^DEMO_MODE=.*$", 'DEMO_MODE="true"', text)
        if re.search(r"(?m)^DEMO_MODE=", text)
        else text + '\nDEMO_MODE="true"\n'
    )
    runtime_file.write_text(text, encoding="utf-8")
    runtime = load_settings(runtime_file)
    source = load_settings()
    admin = Database(
        source.model_copy(
            update={"postgres_schema": "jwm_local", "postgres_ssl": runtime.postgres_ssl}
        ),
        migration=True,
    )
    access_path = PROJECT_ROOT / "runtime/dev-access.json"
    access = json.loads(access_path.read_text(encoding="utf-8-sig"))
    tenant, company = UUID(access["tenant_id"]), UUID(access["company_id"])
    fixture_path = PROJECT_ROOT / "runtime/demo-fixture.json"
    fixture = json.loads(fixture_path.read_text()) if fixture_path.exists() else {"documents": {}}
    try:
        async with admin.transaction(tenant) as session:
            await session.execute(
                t.tenants.update()
                .where(t.tenants.c.id == tenant)
                .values(name="星海科技集团（互联网公司模拟）")
            )
            await session.execute(
                t.companies.update()
                .where(t.companies.c.id == company)
                .values(name="星海科技（深圳）有限公司")
            )

            async def entity(table, code, **values):
                row_id = await session.scalar(
                    sa.select(table.c.id).where(table.c.code == code, table.c.tenant_id == tenant)
                )
                if row_id:
                    await session.execute(
                        table.update().where(table.c.id == row_id).values(**values)
                    )
                else:
                    row_id = uuid4()
                    await session.execute(
                        table.insert().values(id=row_id, tenant_id=tenant, code=code, **values)
                    )
                return row_id

            await entity(
                t.companies,
                "demo_hangzhou",
                name="星海科技（杭州）有限公司",
                parent_id=company,
                country_code="CN",
                data_region="cn",
            )
            await entity(
                t.companies,
                "demo_europe",
                name="星海欧洲研发有限公司（模拟）",
                parent_id=company,
                country_code="DE",
                data_region="eu",
            )
            depts = {}
            for code, name, parent in [
                ("social", "社交平台事业群", None),
                ("im", "即时通信产品部", "social"),
                ("cloud", "云与智慧产业事业群", None),
                ("ops", "云平台运维部", "cloud"),
                ("sre", "SRE 值班组", "ops"),
                ("games", "互动娱乐事业群", None),
                ("game_dev", "游戏研发部", "games"),
                ("teg", "技术工程事业群", None),
                ("finance", "财务与法务部", None),
            ]:
                depts[code] = await entity(
                    t.departments,
                    "demo_" + code,
                    name=name,
                    company_id=company,
                    parent_id=depts.get(parent),
                )
            position = await entity(
                t.positions, "demo_sre", name="平台研发 / 运维工程师", company_id=company
            )
            await rebuild_closure(session, t.companies, t.company_closure, tenant)
            await rebuild_closure(session, t.departments, t.department_closure, tenant)
            roles = dict(
                (
                    await session.execute(
                        sa.select(t.roles.c.code, t.roles.c.id).where(t.roles.c.tenant_id == tenant)
                    )
                ).all()
            )
            accounts, members = [], {}
            specs = [
                ("admin", "admin123", "集团管理员", "ops", 3, ["tenant-admin"]),
                ("employee", "123456", "云平台工程师", "ops", 1, ["employee"]),
                ("test1", "123456", "运维普通员工", "ops", 1, ["employee"]),
                ("sre1", "123456", "SRE 值班组员工", "sre", 1, ["employee"]),
                ("product1", "123456", "社交产品经理", "im", 1, ["employee"]),
                ("gamer1", "123456", "游戏研发工程师", "game_dev", 1, ["employee"]),
                ("finance1", "123456", "财务专员", "finance", 2, ["employee"]),
                ("reviewer1", "123456", "知识审核管理员", "ops", 3, ["employee", "kb-admin"]),
                ("auditor1", "123456", "审计专员", "teg", 1, ["employee", "auditor"]),
            ]
            for login, password, label, dept, clearance, role_codes in specs:
                user_id = await session.scalar(
                    sa.select(t.users.c.id).where(t.users.c.login_name == login)
                )
                member_id = (
                    await session.scalar(
                        sa.select(t.members.c.id).where(
                            t.members.c.user_id == user_id, t.members.c.tenant_id == tenant
                        )
                    )
                    if user_id
                    else None
                )
                if user_id and member_id is None:
                    raise SystemExit("A demo login belongs to another tenant; no password changed")
                if user_id is None:
                    user_id, member_id = uuid4(), uuid4()
                    await session.execute(
                        t.users.insert().values(
                            id=user_id, login_name=login, password_hash=hasher.hash(password)
                        )
                    )
                    await session.execute(
                        t.members.insert().values(
                            id=member_id,
                            tenant_id=tenant,
                            user_id=user_id,
                            clearance_level=clearance,
                            allowed_regions=["cn"],
                        )
                    )
                else:
                    await session.execute(
                        t.users.update()
                        .where(t.users.c.id == user_id)
                        .values(password_hash=hasher.hash(password), status="ACTIVE")
                    )
                await session.execute(
                    t.members.update()
                    .where(t.members.c.id == member_id)
                    .values(
                        status="ACTIVE",
                        deleted_at=None,
                        clearance_level=clearance,
                        allowed_regions=["cn", "eu"] if login == "admin" else ["cn"],
                    )
                )
                await session.execute(
                    t.sessions.update()
                    .where(t.sessions.c.member_id == member_id)
                    .values(revoked_at=sa.func.now())
                )
                await session.execute(
                    t.role_bindings.delete().where(t.role_bindings.c.member_id == member_id)
                )
                for role in role_codes:
                    await session.execute(
                        t.role_bindings.insert().values(
                            tenant_id=tenant,
                            member_id=member_id,
                            role_id=roles[role],
                            scope_type="TENANT",
                        )
                    )
                await session.execute(
                    t.assignments.delete().where(t.assignments.c.member_id == member_id)
                )
                await session.execute(
                    t.assignments.insert().values(
                        tenant_id=tenant,
                        member_id=member_id,
                        company_id=company,
                        department_id=depts[dept],
                        position_id=position,
                        is_primary=True,
                    )
                )
                members[login] = member_id
                accounts.append(
                    {
                        "login_name": login,
                        "password": password,
                        "label": label,
                        "department": next(
                            n
                            for c, n, p in [
                                ("ops", "云平台运维部", None),
                                ("sre", "SRE 值班组", None),
                                ("im", "即时通信产品部", None),
                                ("game_dev", "游戏研发部", None),
                                ("finance", "财务与法务部", None),
                                ("teg", "技术工程事业群", None),
                            ]
                            if c == dept
                        ),
                    }
                )
            libraries = {}
            for key, name, floor, visibility, dept, children in [
                ("public", "员工公共知识库", 0, "TENANT", None, False),
                ("engineering", "研发协作知识库", 1, "COMPANY", None, False),
                ("ops", "云平台运维知识库", 1, "DEPARTMENT", "ops", True),
                ("games", "游戏研发知识库", 1, "DEPARTMENT", "games", True),
                ("finance", "财务合规知识库", 2, "DEPARTMENT", "finance", False),
            ]:
                kb = await session.scalar(
                    sa.select(t.knowledge_bases.c.id).where(
                        t.knowledge_bases.c.name == name,
                        t.knowledge_bases.c.deleted_at.is_(None),
                        t.knowledge_bases.c.tenant_id == tenant,
                    )
                )
                values = dict(
                    name=name,
                    company_id=company,
                    owner_member_id=members["admin"],
                    region="cn",
                    classification_floor=floor,
                    visibility=visibility,
                    access_department_id=depts.get(dept),
                    include_descendants=children,
                    status="ACTIVE",
                )
                if kb:
                    await session.execute(
                        t.knowledge_bases.update()
                        .where(t.knowledge_bases.c.id == kb)
                        .values(**values)
                    )
                else:
                    kb = uuid4()
                    await session.execute(
                        t.knowledge_bases.insert().values(id=kb, tenant_id=tenant, **values)
                    )
                for login in ("admin", "reviewer1"):
                    exists = await session.scalar(
                        sa.select(t.kb_grants.c.id).where(
                            t.kb_grants.c.kb_id == kb, t.kb_grants.c.member_id == members[login]
                        )
                    )
                    if not exists:
                        await session.execute(
                            t.kb_grants.insert().values(
                                tenant_id=tenant,
                                kb_id=kb,
                                member_id=members[login],
                                effect="ALLOW",
                                action="kb.read",
                            )
                        )
                libraries[key] = kb
            await session.execute(
                t.tenants.update()
                .where(t.tenants.c.id == tenant)
                .values(policy_epoch=t.tenants.c.policy_epoch + 1)
            )
            await record(session, tenant, members["admin"], "demo.seed", "tenant", tenant)
        access["admin"] = {"login_name": "admin", "password": "admin123"}
        access["employee"] = {"login_name": "employee", "password": "123456"}
        access["department_id"] = str(depts["ops"])
        access_path.write_text(json.dumps(access, ensure_ascii=False, indent=2), encoding="utf-8")
        (PROJECT_ROOT / "runtime/demo-accounts.json").write_text(
            json.dumps(
                {"tenant_id": str(tenant), "company": "星海科技集团（模拟）", "accounts": accounts},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print("Internet-company organization and demo accounts ready (runtime/demo-accounts.json)")
        runtime_db = Database(runtime)
        worker = IngestionWorker(runtime_db, ObjectStore(runtime), runtime)
        async with httpx.AsyncClient(
            base_url="http://127.0.0.1:8000/api/v1", trust_env=False, timeout=90
        ) as client:
            tokens = {}

            async def checked(method, path, login="admin", **kwargs):
                headers = kwargs.pop("headers", {}) | {"Idempotency-Key": str(uuid4())}
                if login in tokens:
                    headers["Authorization"] = "Bearer " + tokens[login]
                response = await client.request(method, path, headers=headers, **kwargs)
                if not response.is_success:
                    code = response.json().get("code", "HTTP_ERROR")
                    raise RuntimeError(f"Demo request failed: {response.status_code} {code}")
                return response.json()

            for login in ("admin", "employee", "product1", "gamer1", "finance1"):
                result = await checked(
                    "POST",
                    "/auth/login",
                    login=login,
                    json={
                        "tenant_id": str(tenant),
                        "login_name": login,
                        "password": "admin123" if login == "admin" else "123456",
                    },
                )
                tokens[login] = result["access_token"]
            docs = [
                (
                    "onboard",
                    "public",
                    "employee",
                    "ops",
                    "员工入职与账号安全规范",
                    "PUBLISHED",
                    0,
                    "入职第一天由 HR 确认部门任职。员工账号只能访问获授权的知识库。密码不得共享。",
                ),
                (
                    "release",
                    "engineering",
                    "product1",
                    "im",
                    "社交产品灰度发布规范",
                    "PUBLISHED",
                    1,
                    "社交产品变更先完成代码评审和自动测试，再按 1%、5%、20%、100% 灰度发布。"
                    "异常时停止放量并回滚。",
                ),
                (
                    "sop-v1",
                    "ops",
                    "employee",
                    "ops",
                    "云平台故障应急 SOP",
                    "PUBLISHED",
                    1,
                    "旧版流程：平台 P1 故障十分钟内升级给值班负责人。此版本仅用于归档演示。",
                ),
                (
                    "sop-v2",
                    "ops",
                    "employee",
                    "ops",
                    "云平台故障应急 SOP",
                    "PUBLISHED",
                    1,
                    "新版流程：平台 P1 故障五分钟内通知值班负责人，十五分钟内建立应急群。"
                    "优先止损、回滚故障变更，恢复后补充复盘。",
                ),
                (
                    "handover",
                    "ops",
                    "employee",
                    "ops",
                    "SRE 值班交接规范",
                    "SUBMITTED",
                    1,
                    "交接需要确认告警订阅、回滚入口、故障工单和容量水位。本稿已手动提交，等待知识管理员审核。",
                ),
                (
                    "draft",
                    "ops",
                    "employee",
                    "ops",
                    "变更回滚手册",
                    "DRAFT",
                    1,
                    "尚未提交的草稿：记录变更单、发布前快照和回滚步骤。草稿不能出现在审核待办与问答结果。",
                ),
                (
                    "private",
                    "ops",
                    "employee",
                    "ops",
                    "个人排障笔记",
                    "PRIVATE",
                    1,
                    "这是员工自己的实验记录，只有本人可以检索和下载。",
                ),
                (
                    "games",
                    "games",
                    "gamer1",
                    "game_dev",
                    "游戏版本发布与停服维护规范",
                    "PUBLISHED",
                    1,
                    "游戏版本发布前进行兼容性和反作弊测试，维护窗口至少提前一天公告，逐区放量并监控登录成功率。",
                ),
                (
                    "finance",
                    "finance",
                    "finance1",
                    "finance",
                    "研发费用报销与合规指引",
                    "PUBLISHED",
                    2,
                    "财务专用模拟制度：研发费用按项目编码归集，报销需提供发票和审批记录。其他事业群员工无权查看。",
                ),
            ]
            for key, library, login, dept, title, status, level, body in docs:
                if key in fixture["documents"]:
                    continue
                metadata = {
                    "title": title,
                    "owning_company_id": str(company),
                    "owning_department_id": str(depts[dept]),
                    "classification": level,
                    "visibility": "PRIVATE"
                    if status == "PRIVATE"
                    else "DEPARTMENT"
                    if library in {"ops", "games", "finance"}
                    else "TENANT",
                    "access_department_id": str(depts[dept])
                    if library in {"ops", "games", "finance"} and status != "PRIVATE"
                    else None,
                    "include_descendants": library in {"ops", "games"},
                    "external_processing_allowed": False,
                }
                filename = ("云平台故障应急SOP" if key.startswith("sop-") else title) + ".md"
                result = await checked(
                    "POST",
                    f"/knowledge-bases/{libraries[library]}/documents",
                    login,
                    data={"metadata": json.dumps(metadata)},
                    files={
                        "file": (
                            filename,
                            (
                                "# " + title + "\n\n" + body + "\n\n> 全部内容为演示模拟数据。"
                            ).encode(),
                            "text/markdown",
                        )
                    },
                )
                if status != "DRAFT":
                    job = await checked(
                        "POST", f"/versions/{result['version_id']}/submit", login, json={}
                    )
                    await worker.process(tenant, UUID(job["job_id"]))
                    versions = await checked(
                        "GET", f"/documents/{result['document_id']}/versions", login
                    )
                    version = next(v for v in versions if v["id"] == result["version_id"])
                    if version["index_status"] != "READY":
                        raise RuntimeError("Demo ingestion did not reach READY")
                    if status != "SUBMITTED":
                        await checked(
                            "POST",
                            f"/versions/{result['version_id']}/approve",
                            json={"reason": "演示资料审核通过（模拟）"},
                        )
                        async with runtime_db.transaction(tenant) as session:
                            current = await session.scalar(
                                sa.select(t.documents.c.current_version_id).where(
                                    t.documents.c.id == UUID(result["document_id"])
                                )
                            )
                        await checked(
                            "POST",
                            f"/versions/{result['version_id']}/publish",
                            json={"expected_current_version_id": str(current) if current else None},
                        )
                fixture["documents"][key] = result
                fixture_path.write_text(
                    json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                print("Demo document ready:", key, "v" + str(result["version_no"]), status)
        await runtime_db.close()
        print("Demo data complete; external cloud processing remained disabled")
    finally:
        await admin.close()


if __name__ == "__main__":
    try:
        asyncio.run(setup())
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit("Demo setup failed: " + type(exc).__name__) from None
