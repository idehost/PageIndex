"""
Contract tests: does the pinned PageIndex release still offer what server.py
uses? They need no database, cache or network, and they run before any
dependency bump is merged.
"""

import asyncio
import inspect
import json

import pytest

import server
from config import load_config

SAMPLE_MD = """# Handbook

Intro paragraph.

## Leave policy

Staff get 24 days of paid leave each year.

## Expenses

Claims are paid within 10 working days.
"""

# The options /v1/index builds when the caller sets nothing.
DEFAULT_OPTS = {
    "if_add_node_summary": "yes",
    "if_add_node_id": "yes",
    "if_add_doc_description": "yes",
    "max_page_num_each_node": None,
    "max_token_num_each_node": None,
}


@pytest.fixture
def proxied(monkeypatch):
    """server.config as it is when a LiteLLM proxy URL is set."""
    monkeypatch.setenv("LITELLM_PROXY_URL", "http://llm.railway.internal:8080")
    monkeypatch.setattr(server, "config", load_config())


def test_library_still_exports_what_the_server_calls():
    from pageindex import md_to_tree, page_index_main
    from pageindex.utils import ConfigLoader  # noqa: F401

    assert list(inspect.signature(page_index_main).parameters)[:2] == ["doc", "opt"]

    md_params = inspect.signature(md_to_tree).parameters
    for name in ("md_path", "model", "if_add_node_summary", "if_add_doc_description",
                 "if_add_node_id", "if_add_node_text"):
        assert name in md_params, f"md_to_tree no longer takes {name}"


def test_pdf_options_are_accepted_by_the_library(proxied):
    opt = server._index_options("openai/some-model", DEFAULT_OPTS)

    assert opt.model == "openai/some-model"
    assert opt.if_add_node_text == "yes"
    assert opt.if_add_node_summary == "yes"
    assert opt.if_add_node_id == "yes"
    assert opt.max_page_num_each_node > 0  # library default kept when unset


def test_markdown_tree_has_the_shape_search_relies_on(tmp_path):
    from pageindex import md_to_tree

    md_file = tmp_path / "handbook.md"
    md_file.write_text(SAMPLE_MD, encoding="utf-8")

    # No summaries, so no LLM call is made.
    tree = asyncio.run(md_to_tree(
        md_path=str(md_file),
        if_add_node_summary="no",
        if_add_doc_description="no",
        if_add_node_id="yes",
        if_add_node_text="yes",
    ))

    json.dumps(tree)  # stored as JSONB, so it must serialise

    node_map = server._build_node_map(tree)
    titles = {node["title"] for node in node_map.values()}
    assert {"Handbook", "Leave policy", "Expenses"} <= titles
    assert any("24 days" in node.get("text", "") for node in node_map.values())

    # The search prompt and the default /v1/tree response leave the text out.
    assert "24 days" not in json.dumps(server._remove_fields(server._tree_nodes(tree), ["text"]))


def test_every_model_name_is_sent_to_the_proxy(proxied):
    import litellm

    assert server._proxy_model("gpt-4o") == "openai/gpt-4o"
    assert server._proxy_model("anthropic/claude-x") == "openai/anthropic/claude-x"
    assert server._proxy_model("openai/gpt-4o") == "openai/gpt-4o"

    # LiteLLM reads the prefix as "OpenAI-compatible server" and keeps the rest
    # of the name untouched for the proxy to resolve.
    model, provider, _, _ = litellm.get_llm_provider("openai/anthropic/claude-x")
    assert (model, provider) == ("anthropic/claude-x", "openai")


def test_model_names_are_untouched_without_a_proxy(monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_URL", "")
    monkeypatch.setattr(server, "config", load_config())

    assert server._proxy_model("anthropic/claude-x") == "anthropic/claude-x"


def test_api_routes_exist():
    paths = {route.path for route in server.app.routes}
    assert {
        "/health", "/v1/index", "/v1/documents", "/v1/documents/{doc_id}",
        "/v1/tree/{doc_id}", "/v1/search", "/v1/rag",
    } <= paths
