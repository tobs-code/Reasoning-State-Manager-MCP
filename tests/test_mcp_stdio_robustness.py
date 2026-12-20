"""Regression tests for MCP stdio protocol robustness (session wedge).

Blackbox-level tests: they spawn `python -m rsm.mcp_server --db <tmp>` as a
real subprocess and speak newline-delimited JSON-RPC over stdio. No RSM
internals are imported by the tests themselves.

Regression context: an invalid JSON-RPC request (unknown method, invalid
params type, request without id) caused the SDK to log the full pydantic
validation dump to stderr. A client capturing stderr via PIPE without
draining it could fill the pipe buffer and block the server's event loop,
wedgeing the session permanently while the process stayed alive.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

INIT_PARAMS = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "regression", "version": "0.1"},
}


class StdioServer:
    """Minimal raw stdio JSON-RPC client for protocol edge cases."""

    def __init__(self, db_path: Path, *, drain_stderr: bool) -> None:
        self.db_path = db_path
        self.drain_stderr = drain_stderr
        self.proc: subprocess.Popen | None = None
        self._stdout_q: queue.Queue[str] = queue.Queue()
        self._stderr_q: queue.Queue[str] = queue.Queue()
        self._next_id = 1

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "rsm.mcp_server", "--db", str(self.db_path)],
            cwd=str(REPO_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        assert self.proc.stdout is not None
        threading.Thread(
            target=lambda: [self._stdout_q.put(line) for line in self.proc.stdout],
            daemon=True,
        ).start()
        if self.drain_stderr:
            assert self.proc.stderr is not None
            threading.Thread(
                target=lambda: [self._stderr_q.put(line) for line in self.proc.stderr],
                daemon=True,
            ).start()
        # else: stderr=PIPE stays undrained on purpose (wedge reproducer)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.close()
                self.proc.wait(timeout=10)
            except Exception:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self.proc = None

    def _send_obj(self, obj: dict) -> int:
        assert self.proc is not None and self.proc.stdin is not None
        mid = self._next_id
        self._next_id += 1
        obj = dict(obj)
        obj.setdefault("jsonrpc", "2.0")
        obj["id"] = mid
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()
        return mid

    def send_raw(self, line: str) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None,
                timeout: float = 10.0) -> dict | None:
        """Send a request and return the response with matching id."""
        mid = self._next_id
        obj: dict = {"jsonrpc": "2.0", "method": method, "id": mid}
        self._next_id += 1
        if params is not None:
            obj["params"] = params
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()
        return self._wait_for_id(mid, timeout)

    def notify(self, method: str, params: dict | None = None) -> None:
        obj: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            obj["params"] = params
        self.send_raw(json.dumps(obj))

    def _wait_for_id(self, mid: int, timeout: float) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = self._stdout_q.get(timeout=max(0.05, deadline - time.time()))
            except queue.Empty:
                return None
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == mid:
                return msg
        return None

    def initialize(self) -> dict | None:
        resp = self.request("initialize", INIT_PARAMS)
        self.notify("notifications/initialized")
        return resp


class McpStdioRobustnessTests(unittest.TestCase):
    """Each test uses a fresh server process and a fresh temp database."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rsm_stdio_reg_")
        self.db = Path(self._tmp.name) / "test.sqlite3"
        self._servers: list[StdioServer] = []

    def tearDown(self) -> None:
        for srv in self._servers:
            srv.stop()
        self._servers.clear()
        self._tmp.cleanup()

    def _server(self, drain_stderr: bool = True) -> StdioServer:
        srv = StdioServer(self.db, drain_stderr=drain_stderr)
        self._servers.append(srv)
        srv.start()
        resp = srv.initialize()
        self.assertIsNotNone(resp, "initialize got no response")
        self.assertIn("result", resp)
        return srv

    # -- A. unknown method -------------------------------------------------

    def test_unknown_method_error_and_session_survives(self) -> None:
        srv = self._server()
        resp = srv.request("bogus/method", {})
        self.assertIsNotNone(resp, "no response to unknown method")
        self.assertIn("error", resp)
        # session still usable
        ping = srv.request("ping")
        self.assertIsNotNone(ping, "ping after unknown method timed out")
        self.assertIn("result", ping)
        tools = srv.request("tools/list")
        self.assertIsNotNone(tools, "tools/list after unknown method timed out")
        names = [t["name"] for t in tools["result"]["tools"]]
        self.assertIn("rsm_list_tasks", names)

    # -- B. invalid params type --------------------------------------------

    def test_invalid_params_type_session_survives(self) -> None:
        srv = self._server()
        mid = srv._next_id
        srv.send_raw(json.dumps({
            "jsonrpc": "2.0", "id": mid, "method": "tools/list",
            "params": "not-an-object",
        }))
        srv._next_id += 1
        resp = srv._wait_for_id(mid, timeout=10.0)
        # Either a JSON-RPC error or (worst case) silence is NOT acceptable:
        # the session must stay usable regardless.
        ping = srv.request("ping", timeout=10.0)
        self.assertIsNotNone(ping, "ping after invalid params timed out "
                                   "(session wedged)")
        self.assertIn("result", ping)

    # -- C. tools/list without id (notification-style) ----------------------

    def test_request_without_id_session_survives(self) -> None:
        srv = self._server()
        srv.send_raw(json.dumps({"jsonrpc": "2.0", "method": "tools/list"}))
        time.sleep(0.5)
        ping = srv.request("ping", timeout=10.0)
        self.assertIsNotNone(ping, "ping after id-less request timed out "
                                   "(session wedged)")
        self.assertIn("result", ping)

    # -- D. error combinations ----------------------------------------------

    def test_repeated_invalid_requests_then_valid(self) -> None:
        srv = self._server()
        for _ in range(3):
            srv.request("bogus/method", {})
        resp = srv.request("tools/list", timeout=10.0)
        self.assertIsNotNone(resp, "tools/list after repeated invalid "
                                    "requests timed out")

    def test_invalid_between_valid_requests(self) -> None:
        srv = self._server()
        srv.request("ping")
        srv.request("bogus/method", {})
        srv.request("ping")
        srv.request("bogus/other", {})
        resp = srv.request("tools/list", timeout=10.0)
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)

    def test_invalid_immediately_after_initialize(self) -> None:
        srv = StdioServer(self.db, drain_stderr=True)
        self._servers.append(srv)
        srv.start()
        resp = srv.request("initialize", INIT_PARAMS)
        self.assertIsNotNone(resp)
        srv.request("bogus/method", {})  # before notifications/initialized
        ping = srv.request("ping", timeout=10.0)
        self.assertIsNotNone(ping, "session wedged by early invalid request")

    def test_invalid_after_tool_call(self) -> None:
        srv = self._server()
        r = srv.request("tools/call", {
            "name": "rsm_list_tasks",
            "arguments": {"request": json.dumps({"schema_version": 1})},
        })
        self.assertIsNotNone(r)
        srv.request("bogus/method", {})
        ping = srv.request("ping", timeout=10.0)
        self.assertIsNotNone(ping)
        self.assertIn("result", ping)

    # -- E. regression: regular MCP functions --------------------------------

    def test_regular_mcp_functions(self) -> None:
        srv = self._server()
        for method in ("ping", "tools/list", "resources/list"):
            resp = srv.request(method, timeout=10.0)
            self.assertIsNotNone(resp, f"{method} got no response")
            self.assertIn("result", resp)
        resp = srv.request("resources/read",
                           {"uri": "rsm://docs/request-contract/v1"},
                           timeout=10.0)
        self.assertIsNotNone(resp)
        self.assertIn("result", resp)

    # -- F. the actual wedge: undrained stderr pipe --------------------------

    def test_undrained_stderr_does_not_wedge_session(self) -> None:
        """stderr=PIPE without a reader must not deadlock the server.

        The SDK logs the full pydantic validation dump for invalid requests;
        if that exceeds the OS pipe buffer the server blocks on write and the
        session wedges. The fix must keep stderr output small enough that a
        non-draining client cannot deadlock the event loop.
        """
        srv = StdioServer(self.db, drain_stderr=False)
        self._servers.append(srv)
        srv.start()
        resp = srv.request("initialize", INIT_PARAMS)
        self.assertIsNotNone(resp)
        srv.notify("notifications/initialized")
        # trigger the verbose validation path
        srv.request("bogus/method", {"x": 1}, timeout=15.0)
        ping = srv.request("ping", timeout=15.0)
        self.assertIsNotNone(
            ping, "session wedged: stderr pipe deadlock on undrained stderr")
        self.assertIn("result", ping)
        tools = srv.request("tools/list", timeout=15.0)
        self.assertIsNotNone(tools)


class ValidationLogGuardTests(unittest.TestCase):
    """Unit tests for the stderr flood guard in rsm.mcp_server."""

    def setUp(self) -> None:
        import logging
        from rsm.mcp_server import _TruncateValidationLogFilter
        self._filter = _TruncateValidationLogFilter()
        self._logging = logging

    def _record(self, msg: str, *args):
        return self._logging.LogRecord(
            name="root", level=self._logging.WARNING, pathname=__file__,
            lineno=1, msg=msg, args=args, exc_info=None)

    def test_filter_scope_only_validation_prefixes(self) -> None:
        rec = self._record("Failed to validate request: " + "x" * 50000)
        self.assertTrue(self._filter.filter(rec))
        self.assertLess(len(rec.getMessage()), 200)
        # unrelated warnings pass through unchanged
        other = self._record("some other warning: " + "y" * 50000)
        self.assertTrue(self._filter.filter(other))
        self.assertEqual(other.getMessage(),
                         "some other warning: " + "y" * 50000)
        # similar but non-matching prefix is untouched
        near = self._record("Failed to validate requests: detail")
        self._filter.filter(near)
        self.assertIn("detail", near.getMessage())

    def test_filter_preserves_detail_at_debug(self) -> None:
        import io
        import logging
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(logging.DEBUG)
        module_logger = logging.getLogger("rsm.mcp_server")
        module_logger.setLevel(logging.DEBUG)
        module_logger.addHandler(handler)
        try:
            rec = self._record("Failed to validate request: " + "z" * 50000)
            self._filter.filter(rec)
            self.assertIn("z" * 100, stream.getvalue())
        finally:
            module_logger.removeHandler(handler)

    def test_install_guard_idempotent(self) -> None:
        import rsm.mcp_server as m
        root = self._logging.getLogger()
        before = sum(1 for f in root.filters
                     if isinstance(f, m._TruncateValidationLogFilter))
        already = m._GUARD_INSTALLED
        m._install_stdio_log_guard()
        m._install_stdio_log_guard()
        after = sum(1 for f in root.filters
                    if isinstance(f, m._TruncateValidationLogFilter))
        self.assertEqual(after, before + (0 if already else 1))


if __name__ == "__main__":
    unittest.main()
