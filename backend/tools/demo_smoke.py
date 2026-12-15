"""Seed one non-sensitive demo document through the real local HTTP workflow."""

import io
import json
import sys
import time
from uuid import uuid4

import httpx

from app.core.config import PROJECT_ROOT


def main():
    filename, content, mime = (
        "knowledge-guide.md",
        (
            "# 企业知识库使用指南\n\n上传文档后先保存草稿，再提交管理员审核。\n\n"
            "## 发布规则\n\n审核通过并完成异步入库后才可发布。"
            "旧版本保留追溯，默认只读取当前发布版。\n"
        ).encode(),
        "text/markdown",
    )
    if "--word" in sys.argv:
        from docx import Document

        document = Document()
        document.add_heading("Word 文档入库演示", level=1)
        document.add_paragraph("Word 段落和表格会保留来源定位，并通过管理员审核后发布。")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "文档状态"
        table.cell(0, 1).text = "审核通过与索引就绪后可发布"
        buffer = io.BytesIO()
        document.save(buffer)
        filename, content, mime = "word-guide.docx", buffer.getvalue(), "application/octet-stream"
    access = json.loads((PROJECT_ROOT / "runtime/dev-access.json").read_text(encoding="utf-8"))
    with httpx.Client(
        base_url="http://127.0.0.1:8000/api/v1", timeout=40, trust_env=False
    ) as client:

        def login(role):
            response = client.post(
                "/auth/login", json={"tenant_id": access["tenant_id"], **access[role]}
            )
            response.raise_for_status()
            return {"Authorization": "Bearer " + response.json()["access_token"]}

        employee, admin = login("employee"), login("admin")

        def post(path, headers, **kwargs):
            response = client.post(
                path, headers={**headers, "Idempotency-Key": str(uuid4())}, **kwargs
            )
            if response.status_code >= 400:
                print("HTTP check failed:", path, response.status_code, response.json().get("code"))
                raise SystemExit(1)
            return response.json()

        meta = {
            "title": "Word 入库指南 · 开发演示"
            if "--word" in sys.argv
            else "知识库使用指南 · 开发演示",
            "owning_company_id": access["company_id"],
            "owning_department_id": access["department_id"],
            "classification": 0,
            "visibility": "TENANT",
        }
        result = post(
            f"/knowledge-bases/{access['kb_id']}/documents",
            employee,
            data={"metadata": json.dumps(meta)},
            files={
                "file": (
                    filename,
                    content,
                    mime,
                )
            },
        )
        version_id = result["version_id"]
        submission = post(f"/versions/{version_id}/submit", employee, json={})
        post(f"/versions/{version_id}/approve", admin, json={"reason": "开发演示审核通过"})
        for _ in range(60):
            response = client.get(f"/jobs/{submission['job_id']}", headers=employee)
            response.raise_for_status()
            job = response.json()
            if job["status"] == "SUCCEEDED":
                break
            if job["status"] == "FAILED":
                print("Demo ingestion failed:", job["error_code"])
                raise SystemExit(1)
            time.sleep(1)
        else:
            raise SystemExit("Demo ingestion did not finish within the smoke-test budget")
        post(f"/versions/{version_id}/publish", admin, json={"expected_current_version_id": None})
        check = post("/authorization/check", employee, json={"document_id": result["document_id"]})
        assert check == {"allowed": True}
        print("Real demo upload, MinIO, review, embedding/Milvus and publication checks passed.")
        (PROJECT_ROOT / "runtime/demo-document.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
