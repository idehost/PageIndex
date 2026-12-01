"""
End-to-end test: upload a document, index it, search it, ask a question,
delete it. Uses a real PostgreSQL and Redis and a stand-in LiteLLM proxy.

Skipped unless PGHOST is set. CI provides both services.
"""

import os
import time

import pytest
from fastapi.testclient import TestClient

import server
from conftest import PROXY_KEY, PROXY_MODEL

pytestmark = pytest.mark.skipif(
    not os.getenv("PGHOST"), reason="needs PostgreSQL and Redis (set PGHOST and REDIS_URL)",
)

SERVICE_KEY = "test-service-key"
AUTH = {"Authorization": f"Bearer {SERVICE_KEY}"}

# Sections are long enough that PageIndex asks the LLM to summarise them.
# The NUL character stands in for what real PDF text can contain. PostgreSQL
# refuses to store it, so the server must remove it.
LEAVE = "Staff get 24 days of paid leave each year.\x00 " * 60
EXPENSES = "Claims are paid within 10 working days. " * 60
HANDBOOK_MD = f"# Handbook\n\nIntro.\n\n## Leave policy\n\n{LEAVE}\n\n## Expenses\n\n{EXPENSES}\n"


@pytest.fixture
def client(stub_llm, tmp_path, monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_URL", stub_llm.url)
    monkeypatch.setenv("LITELLM_PROXY_KEY", PROXY_KEY)
    monkeypatch.setenv("PAGEINDEX_DEFAULT_MODEL", PROXY_MODEL)
    monkeypatch.setenv("PAGEINDEX_API_KEY", SERVICE_KEY)
    monkeypatch.setenv("STORAGE_VOLUME_PATH", str(tmp_path))
    monkeypatch.setitem(server._litellm_health, "result", None)
    with TestClient(server.app) as test_client:
        yield test_client


def _wait_until_indexed(client, doc_id: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = client.get(f"/v1/documents/{doc_id}", headers=AUTH).json()
        if doc["status"] in ("completed", "failed"):
            return doc
        time.sleep(0.5)
    raise AssertionError(f"{doc_id} still processing after {timeout}s")


def test_health_reports_every_dependency(client):
    health = client.get("/health").json()

    assert health["status"] == "healthy"
    assert health["database"]["status"] == "healthy"
    assert health["redis"]["status"] == "healthy"
    assert health["litellm"] == {
        "status": "healthy",
        "models": 1,
        "default_model": PROXY_MODEL,
        "default_model_listed": True,
    }


def test_health_names_a_rejected_proxy_key(client, monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_KEY", "wrong-key")
    monkeypatch.setattr(server, "config", server.load_config())
    monkeypatch.setitem(server._litellm_health, "result", None)

    health = client.get("/health").json()

    assert health["status"] == "degraded"
    assert health["litellm"]["status"] == "unauthorized"


def test_index_search_rag_delete(client, stub_llm):
    # Requests without the service key are refused.
    assert client.get("/v1/documents").status_code == 401

    # Index
    upload = client.post(
        "/v1/index", headers=AUTH,
        files={"file": ("handbook.md", HANDBOOK_MD, "text/markdown")},
    )
    assert upload.status_code == 200, upload.text
    doc_id = upload.json()["doc_id"]

    doc = _wait_until_indexed(client, doc_id)
    assert doc["status"] == "completed", doc.get("error_message")
    assert doc["model_used"] == PROXY_MODEL

    # Tree: stored in PostgreSQL, text left out unless asked for
    tree = client.get(f"/v1/tree/{doc_id}", headers=AUTH).json()["tree"]
    assert "24 days" not in str(tree)
    assert "Stub answer." in str(tree)  # node summaries came from the LLM
    full = client.get(f"/v1/tree/{doc_id}?include_text=true", headers=AUTH).json()["tree"]
    assert "24 days" in str(full)

    # Search returns nodes and their text
    query = {"doc_id": doc_id, "query": "How many days of leave do staff get?"}
    search = client.post("/v1/search", headers=AUTH, json=query).json()
    assert search["retrieved_nodes"], search
    assert search["context"]
    assert client.post("/v1/search", headers=AUTH, json=query).json()["cached"] is True

    # RAG answers from that context
    rag = client.post("/v1/rag", headers=AUTH, json=query).json()
    assert rag["answer"] == "Stub answer."

    # Every LLM call reached the proxy, under the proxy's own model name.
    assert stub_llm.calls
    assert {call["model"] for call in stub_llm.calls} == {PROXY_MODEL}

    # Delete
    assert client.delete(f"/v1/documents/{doc_id}", headers=AUTH).json()["deleted"] is True
    assert client.get(f"/v1/documents/{doc_id}", headers=AUTH).status_code == 404
