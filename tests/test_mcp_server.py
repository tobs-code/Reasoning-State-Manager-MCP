"""Phase 8 §11.3 — MCP-Referenzadapter (rsm/mcp_server.py).

Deckt Tool-Inventar, Gateway-Zuordnung, Pfad-A-Fehlersemantik,
Schema-Rückweisung von Nicht-String-Argumenten, Ergebnisparität,
Read-only-Nachweise und die optionale SDK-Dependency ab.
"""

from __future__ import annotations

import asyncio
import ast
import json
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway
from rsm.mcp_server import build_server


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="MCP")
        self.task_id = self.task["task_id"]
        self.gw = AgentGateway(self.rsm)
        self.server = build_server(self.rsm)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _call(self, name: str, arguments: dict):
        """Ruft ein MCP-Tool auf und liefert das geparste Ergebnis-Dict."""
        result = asyncio.run(self.server.call_tool(name, arguments))
        if isinstance(result, dict):
            return result
        return json.loads(result[0].text)

    def _context_request(self, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "kind": "CURRENT",
            "task_id": self.task_id,
        }
        doc.update(overrides)
        return doc

    def _change_request(self, operation: str, fields: dict, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "operation": operation,
            "task_id": self.task_id,
            "actor": "agent-1",
            "fields": fields,
        }
        doc.update(overrides)
        return doc

    def _add_item_fields(self, **overrides) -> dict:
        fields = {
            "task_id": self.task_id,
            "item_type": "FACT",
            "content": "new item",
        }
        fields.update(overrides)
        return fields

    def _idempotency_count(self) -> int:
        row = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()
        return row[0]

    def _persistent_state(self):
        return (
            self.rsm.get_events(task_id=self.task_id),
            self.rsm.get_snapshot(self.task_id),
            self.rsm.get_snapshot(self.task_id).task["last_event_seq"],
            self._idempotency_count(),
        )

    # -- tests -----------------------------------------------------------

    def test_tool_inventory_exactly_two(self):
        tools = asyncio.run(self.server.list_tools())
        self.assertEqual(
            sorted(t.name for t in tools),
            ["rsm_get_context", "rsm_submit_change_request"],
        )
        for tool in tools:
            schema = tool.inputSchema
            self.assertEqual(schema["type"], "object")
            self.assertEqual(schema.get("required"), ["request"])
            self.assertEqual(
                schema["properties"]["request"]["type"], "string"
            )
        prompts = asyncio.run(self.server.list_prompts())
        resources = asyncio.run(self.server.list_resources())
        self.assertEqual(prompts, [])
        self.assertEqual(resources, [])

    def test_get_context_uses_gateway(self):
        doc = self._context_request()
        result = self._call(
            "rsm_get_context", {"request": json.dumps(doc)}
        )
        self.assertIn("context_id", result)
        self.assertEqual(result["task_id"], self.task_id)
        self.assertNotIn("error", result)

    def test_submit_change_request_uses_gateway(self):
        doc = self._change_request("ADD_ITEM", self._add_item_fields())
        result = self._call(
            "rsm_submit_change_request", {"request": json.dumps(doc)}
        )
        self.assertTrue(result["valid"])
        self.assertIsNone(result["handoff_result"])
        self.assertEqual(result["operation"], "ADD_ITEM")

    def test_duplicate_json_keys_rejected_path_a(self):
        # Syntaktisch gültiges JSON mit doppeltem Schlüssel → Pfad-A-Ablehnung.
        raw = (
            '{"schema_version": 1, "schema_version": 1, '
            f'"kind": "CURRENT", "task_id": "{self.task_id}"}}'
        )
        json.loads(raw)  # Selbstcheck: gültige Syntax
        result = self._call("rsm_get_context", {"request": raw})
        self.assertIn("error", result)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("duplicate", result["error"]["message"])

    def test_invalid_json_returns_gateway_error_document(self):
        for raw in ("{broken", "[1, 2]", '"text"', "123"):
            result = self._call(
                "rsm_submit_change_request", {"request": raw}
            )
            self.assertIn("error", result, raw)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_non_string_rejected_by_schema_without_gateway_call(self):
        bad_values = [123, {"a": 1}, ["x"], None, True]
        for tool_name, method in (
            ("rsm_get_context", "get_context"),
            ("rsm_submit_change_request", "submit_change_request"),
        ):
            for bad in bad_values:
                with self.subTest(tool=tool_name, value=bad):
                    with patch.object(
                        AgentGateway, method
                    ) as gateway_spy:
                        with self.assertRaises(ToolError):
                            asyncio.run(
                                self.server.call_tool(
                                    tool_name, {"request": bad}
                                )
                            )
                        gateway_spy.assert_not_called()
            with self.subTest(tool=tool_name, value="missing"):
                with patch.object(AgentGateway, method) as gateway_spy:
                    with self.assertRaises(ToolError):
                        asyncio.run(
                            self.server.call_tool(tool_name, {})
                        )
                    gateway_spy.assert_not_called()

    def test_results_identical_to_direct_gateway_calls(self):
        context_doc = self._context_request()
        direct_context = self.gw.get_context(context_doc)
        mcp_context = self._call(
            "rsm_get_context", {"request": json.dumps(context_doc)}
        )
        self.assertEqual(mcp_context, direct_context)

        change_doc = self._change_request(
            "ADD_ITEM", self._add_item_fields()
        )
        direct_change = self.gw.submit_change_request(change_doc)
        mcp_change = self._call(
            "rsm_submit_change_request",
            {"request": json.dumps(change_doc)},
        )
        self.assertEqual(mcp_change, direct_change)

        # Fehlerfall: ungültiger Change-Request — identisches Fehlerdokument.
        bad_doc = self._change_request("ADD_ITEM", {})
        direct_bad = self.gw.submit_change_request(bad_doc)
        mcp_bad = self._call(
            "rsm_submit_change_request",
            {"request": json.dumps(bad_doc)},
        )
        self.assertEqual(mcp_bad, direct_bad)
        self.assertFalse(mcp_bad.get("valid"))

    def test_mcp_calls_leave_no_persistent_side_effects(self):
        before = self._persistent_state()
        replay_before = self.rsm.verify_replay(task_id=self.task_id)

        self._call(
            "rsm_get_context",
            {"request": json.dumps(self._context_request())},
        )
        self._call(
            "rsm_submit_change_request",
            {
                "request": json.dumps(
                    self._change_request(
                        "ADD_ITEM", self._add_item_fields()
                    )
                )
            },
        )
        self._call(
            "rsm_submit_change_request", {"request": "{broken"}
        )

        self.assertEqual(self._persistent_state(), before)
        replay_after = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(replay_after.consistent)
        self.assertEqual(replay_after.event_count, replay_before.event_count)

    def test_adapter_has_no_storage_or_core_write_access(self):
        """AST-Prüfung: Tool-Funktionen enthalten nur den Gateway-Aufruf."""
        source = (
            Path(__file__).resolve().parent.parent
            / "rsm"
            / "mcp_server.py"
        )
        tree = ast.parse(source.read_text(encoding="utf-8"))
        tool_names = {"rsm_get_context", "rsm_submit_change_request"}
        found = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name not in tool_names:
                continue
            found.add(node.name)
            body = [
                n
                for n in node.body
                if not (
                    isinstance(n, ast.Expr)
                    and isinstance(n.value, ast.Constant)
                    and isinstance(n.value.value, str)
                )
            ]
            self.assertEqual(len(body), 1, node.name)
            ret = body[0]
            self.assertIsInstance(ret, ast.Return, node.name)
            call = ret.value
            self.assertIsInstance(call, ast.Call, node.name)
            self.assertIsInstance(call.func, ast.Attribute, node.name)
            self.assertEqual(call.func.attr, "get_context" if node.name == "rsm_get_context" else "submit_change_request")
            self.assertIsInstance(call.func.value, ast.Name, node.name)
            self.assertEqual(call.func.value.id, "gateway", node.name)
            self.assertEqual(len(call.args), 1, node.name)
            self.assertIsInstance(call.args[0], ast.Name, node.name)
            self.assertEqual(call.args[0].id, "request", node.name)
            self.assertEqual(call.keywords, [], node.name)
        self.assertEqual(found, tool_names)


class MCPDependencyTests(unittest.TestCase):
    """Nachweis der optionalen SDK-Dependency ohne MCP-Installation."""

    REPO_ROOT = Path(__file__).resolve().parent.parent

    def _run_python(self, code: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=self.REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_import_rsm_does_not_require_mcp_sdk(self):
        proc = self._run_python(
            "import rsm, sys; "
            "assert 'mcp' not in sys.modules, 'mcp loaded by import rsm'"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_import_mcp_server_does_not_require_mcp_sdk(self):
        proc = self._run_python(
            "import rsm.mcp_server, sys; "
            "assert 'mcp' not in sys.modules, 'mcp loaded eagerly'"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_missing_sdk_gives_clear_error(self):
        proc = self._run_python(
            "import sys\n"
            "sys.modules['mcp'] = None\n"
            "import rsm\n"
            "from rsm.mcp_server import build_server\n"
            "store = rsm.SQLiteStore(':memory:')\n"
            "mgr = rsm.ReasoningStateManager(store)\n"
            "try:\n"
            "    build_server(mgr)\n"
            "except RuntimeError as exc:\n"
            "    assert 'requirements-mcp.txt' in str(exc), exc\n"
            "else:\n"
            "    raise SystemExit('build_server did not fail')\n"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_main_help_runs_without_server(self):
        proc = subprocess.run(
            [sys.executable, "-m", "rsm.mcp_server", "--help"],
            cwd=self.REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("rsm_get_context", proc.stdout)


if __name__ == "__main__":
    unittest.main()
