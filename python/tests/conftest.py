from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]


class FakeAPI(BaseHTTPRequestHandler):
    """A tiny paged API: /items?offset=&limit= over 25 items; /broken answers 200 with {"error": ...}."""

    requests: list[dict] = []
    fail_first: int = 0  # answer 503 to this many requests, to exercise retries
    throttle_first: int = 0  # answer 200 with an ArcGIS-style {"error": {"code": 429}} to this many requests

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        FakeAPI.requests.append({"path": url.path, **q})
        if FakeAPI.fail_first > 0:
            FakeAPI.fail_first -= 1
            return self._send(503, {"message": "try again"})
        if FakeAPI.throttle_first > 0:
            FakeAPI.throttle_first -= 1
            return self._send(200, {"error": {"code": 429, "message": "Too many requests. Retry after 1 sec."}})
        if url.path == "/items":
            items = [{"id": i, "name": f"item {i}", "props": {"colour": "red" if i % 2 else "blue"}} for i in range(25)]
            if q.get("colour"):
                items = [i for i in items if i["props"]["colour"] == q["colour"]]
            off, lim = int(q.get("offset", 0)), int(q.get("limit", 1000))
            return self._send(200, {"data": items[off : off + lim]})
        if url.path == "/broken":
            return self._send(200, {"error": {"code": 400, "message": "bad where"}})
        return self._send(404, {"message": "no such path"})

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def fake_api():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


EXTENSION = Path(__file__).resolve().parents[2] / "build/release/extension/opendata/opendata.duckdb_extension"


@pytest.fixture(params=["http_client", "extension"])
def con(request):
    """The same recipes run on both backends: SQL macros over http_client, and the C++ extension."""
    if request.param == "extension":
        if not EXTENSION.exists():
            pytest.skip("C++ extension not built (GEN=ninja make release)")
        c = duckdb.connect(config={"allow_unsigned_extensions": True})
        c.execute(f"LOAD '{EXTENSION}'")
    else:
        c = duckdb.connect()
        c.execute(
            "SET allow_extension_repositories = 'allowed';"
            "CREATE EXTENSION REPOSITORY IF NOT EXISTS query_farm WITH PREFIX 'https://duckdb-extensions.query.farm';"
            "INSTALL http_client FROM query_farm; LOAD http_client FROM query_farm;"
        )
    # both retry transient errors in DuckDB's HTTP layer; keep the waits short for the fake API
    c.execute("SET http_retries = 2; SET http_retry_wait_ms = 5; SET http_retry_backoff = 1")
    yield c
    c.close()
