"""
Shared test fixtures.

`stub_llm` is a tiny stand-in for the LiteLLM proxy. It speaks just enough of
the OpenAI API for PageIndex to index and search a document, and it records
every call so tests can prove where requests went.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

PROXY_KEY = "test-proxy-key"
PROXY_MODEL = "anthropic/claude-test"  # a name only the proxy would understand


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        if self.headers.get("Authorization") == f"Bearer {PROXY_KEY}":
            return True
        self._send(401, {"error": {"message": "bad key", "type": "auth_error"}})
        return False

    def do_GET(self):
        if not self._authorized():
            return
        if self.path == "/v1/models":
            self._send(200, {"object": "list", "data": [{"id": PROXY_MODEL, "object": "model"}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if not self._authorized():
            return
        if self.path != "/v1/chat/completions":
            self._send(404, {"error": {"message": "not found"}})
            return

        # Behave like the strictest models: refuse sampling settings.
        if "temperature" in body:
            self._send(400, {"error": {
                "message": "this model does not support parameters: ['temperature']",
                "type": "invalid_request_error",
            }})
            return

        prompt = str(body.get("messages", [{}])[-1].get("content", ""))
        self.server.calls.append({"model": body.get("model"), "prompt": prompt})

        if '"node_list"' in prompt:
            # Tree search: pick the first node the prompt offers.
            node_ids = re.findall(r'"node_id": "(\w+)"', prompt)
            content = json.dumps({"thinking": "stub", "node_list": node_ids[:1]})
        else:
            content = "Stub answer."

        self._send(200, {
            "id": "chatcmpl-stub",
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model"),
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })


@pytest.fixture
def stub_llm():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.calls = []
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
