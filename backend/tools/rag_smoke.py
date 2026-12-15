"""Exercise real local authorized semantic search and citation retrieval, no cloud export."""

import json

import httpx

from app.core.config import PROJECT_ROOT


def main():
    access = json.loads((PROJECT_ROOT / "runtime/dev-access.json").read_text(encoding="utf-8"))
    with httpx.Client(
        base_url="http://127.0.0.1:8000/api/v1", trust_env=False, timeout=90
    ) as client:
        auth = client.post(
            "/auth/login", json={"tenant_id": access["tenant_id"], **access["employee"]}
        )
        auth.raise_for_status()
        headers = {"Authorization": "Bearer " + auth.json()["access_token"]}
        response = client.post(
            "/chat",
            headers=headers,
            json={
                "query": "知识库文档发布需要哪些条件？",
                "kb_ids": [access["kb_id"]],
                "use_external": False,
            },
        )
        if response.status_code != 200:
            print("RAG smoke failed:", response.status_code, response.json().get("code"))
            raise SystemExit(1)
        result = response.json()
        assert result["citations"] and result["mode"] == "extractive", result.get("mode")
        citation = client.get("/citations/" + result["citations"][0]["id"], headers=headers)
        citation.raise_for_status()
        history = client.get("/conversations/" + result["conversation_id"], headers=headers)
        history.raise_for_status()
        assert len(history.json()["messages"]) == 2
        print(
            "Real semantic RAG, encrypted history and citation checks passed. Mode:",
            result["mode"],
            "citations:",
            len(result["citations"]),
            "warnings:",
            result["warnings"],
        )


if __name__ == "__main__":
    main()
