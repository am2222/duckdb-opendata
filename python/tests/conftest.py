from __future__ import annotations

import base64
import datetime
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]


class FakeAPI(BaseHTTPRequestHandler):
    """A tiny paged API: /items?offset=&limit= over 25 items; /broken answers 200 with {"error": ...};
    /private is /items behind a key: an X-API-Key header, `Authorization: Bearer`, Basic u:<key>, or ?key=.
    /greedy is /items with 3 more records a page than asked; /cliff answers 404 past the last item, /gap at offset 10,
    and /text answers 200 with something that is not JSON. /pages is /items by ?page= (from 1)."""

    API_KEY = "k"
    requests: list[dict] = []
    headers: list[dict] = []  # the request headers, in order
    header_lines: list[list] = []  # every header line, repeats included
    files: dict[str, str] = {}  # /files/<name>: text served as is (recipe files for opendata_load)
    fail_first: int = 0  # answer 503 to this many requests, to exercise retries
    throttle_first: int = 0  # answer 200 with an ArcGIS-style {"error": {"code": 429}} to this many requests

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        FakeAPI.requests.append({"path": url.path, **q})
        FakeAPI.headers.append(dict(self.headers))
        FakeAPI.header_lines.append([(k, v) for k, v in self.headers.items()])
        if FakeAPI.fail_first > 0:
            FakeAPI.fail_first -= 1
            return self._send(503, {"message": "try again"})
        if FakeAPI.throttle_first > 0:
            FakeAPI.throttle_first -= 1
            return self._send(200, {"error": {"code": 429, "message": "Too many requests. Retry after 1 sec."}})
        if url.path.startswith("/files/"):
            text = FakeAPI.files.get(url.path[len("/files/"):])
            if text is None:
                return self._send(404, {"message": "no such file"})
            raw = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if url.path == "/private":
            k = FakeAPI.API_KEY
            accepted = (f"Bearer {k}", "Basic " + base64.b64encode(f"u:{k}".encode()).decode())
            if k not in (self.headers.get("X-API-Key"), q.get("key")) and self.headers.get("Authorization") not in accepted:
                return self._send(401, {"message": "missing or wrong API key"})
        if url.path == "/text":
            return self._send(200, None, raw=b"<html>maintenance</html>")
        if (url.path == "/cliff" and int(q.get("offset", 0)) > 25) or (url.path == "/gap" and q.get("offset") == "10"):
            return self._send(404, {"message": "no such page"})
        if url.path in ("/items", "/private", "/greedy", "/cliff", "/gap", "/pages"):
            items = [{"id": i, "name": f"item {i}", "props": {"colour": "red" if i % 2 else "blue"},
                      "shape": {"type": "Point", "coordinates": [i, 0]} if i % 3 else None} for i in range(25)]
            if q.get("colour"):
                items = [i for i in items if i["props"]["colour"] == q["colour"]]
            off, lim = int(q.get("offset", 0)), int(q.get("limit", 1000))
            if url.path == "/pages":
                off = (int(q["page"]) - 1) * lim
            if url.path == "/greedy":
                lim += 3
            return self._send(200, {"data": items[off : off + lim]})
        if url.path == "/broken":
            return self._send(200, {"error": {"code": 400, "message": "bad where"}})
        return self._send(404, {"message": "no such path"})

    def do_POST(self):
        """/echo: the method, body and content type it received."""
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        FakeAPI.requests.append({"path": urlparse(self.path).path, "method": "POST"})
        return self._send(200, {"method": "POST", "body": body, "content_type": self.headers.get("Content-Type")})

    def _send(self, status, body, raw=None):
        raw = raw or json.dumps(body).encode()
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


# The extension the tests run on: a local build, or the binary OPENDATA_EXTENSION names (CI downloads one)
EXTENSION = Path(os.environ.get("OPENDATA_EXTENSION") or Path(__file__).resolve().parents[2] / "build/release/extension/opendata/opendata.duckdb_extension")


@pytest.fixture(scope="session")
def working_tree_recipes(fake_api) -> str | None:
    """With OPENDATA_LOAD_RECIPES set, the URL of this checkout's recipes as an opendata_load file, so a binary built
    from another commit runs them: CI tests a pull request's recipes with the latest build of main."""
    if not os.environ.get("OPENDATA_LOAD_RECIPES"):
        return None
    from opendata.cli import recipe_paths
    from opendata.compiler import RUNTIME, build_bundle

    FakeAPI.files["working-tree.sql"] = build_bundle(recipe_paths(), runtime=RUNTIME)
    return f"{fake_api}/files/working-tree.sql"


@pytest.fixture
def con(working_tree_recipes):
    """A connection with the C++ extension loaded."""
    if not EXTENSION.exists():
        pytest.skip(f"C++ extension not built (GEN=ninja make release) and OPENDATA_EXTENSION not set: {EXTENSION}")
    c = duckdb.connect(config={"allow_unsigned_extensions": True})
    c.execute(f"LOAD '{EXTENSION}'")
    if working_tree_recipes:
        logs = (FakeAPI.requests, FakeAPI.headers, FakeAPI.header_lines)
        seen = [len(log) for log in logs]
        c.execute(f"CALL opendata_load('{working_tree_recipes}')").fetchall()
        for log, n in zip(logs, seen):  # tests count the requests they make: not this one
            del log[n:]
    # retry transient errors in DuckDB's HTTP layer; keep the waits short for the fake API
    c.execute("SET http_retries = 2; SET http_retry_wait_ms = 5; SET http_retry_backoff = 1")
    yield c
    c.close()


# ------------------------------------------------------------------ live status for the docs site
#
# With OPENDATA_LIVE_STATUS=<file>, the live tests record each function's result there: the docs' catalog shows
# it. An existing file is the previous run, so `last_passed` survives a failing night.

_live: dict[str, list[tuple[str, str]]] = {}  # macro -> [(outcome, message)]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    compiled = getattr(getattr(item, "callspec", None), "params", {}).get("compiled")
    if compiled is None or not os.environ.get("OPENDATA_LIVE_STATUS"):
        return
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        message = ""
        if report.failed:
            message = str(getattr(report.longrepr, "reprcrash", None) and report.longrepr.reprcrash.message or report.longrepr)
        _live.setdefault(compiled.macro, []).append((report.outcome, message.splitlines()[0][:300] if message else ""))


def pytest_sessionfinish(session):
    path = os.environ.get("OPENDATA_LIVE_STATUS")
    if not path or not _live:
        return
    secrets = [v for k, v in os.environ.items() if v and len(v) >= 8 and k.endswith(("_KEY", "_TOKEN", "_PASSWORD", "_SECRET"))]
    previous = json.loads(Path(path).read_text()) if Path(path).exists() else {}
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    functions = previous.get("functions", {})
    for macro, results in _live.items():
        outcomes = {o for o, _ in results}
        status = "dead" if "failed" in outcomes else "live" if "passed" in outcomes else "untested"
        error = next((m for o, m in results if o == "failed"), "")
        for s in secrets:  # never publish a credential
            error = error.replace(s, "***")
        old = functions.get(macro, {})
        functions[macro] = {
            "status": status,
            "checked": now,
            "last_passed": now if status == "live" else old.get("last_passed"),
            **({"error": error} if error else {}),
        }
    Path(path).write_text(json.dumps({"updated": now, "functions": dict(sorted(functions.items()))}, indent=2) + "\n")
