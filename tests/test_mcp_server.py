"""Phase 8 §11.3 + Paket C — MCP-Referenzadapter (rsm/mcp_server.py).

Deckt Tool-Inventar, Gateway-Zuordnung, Pfad-A-Fehlersemantik,
Schema-Rückweisung von Nicht-String-Argumenten, Ergebnisparität,
Read-only-Nachweise, die optionale SDK-Dependency und den
Execute-Pfad ``rsm_execute_change_request`` ab.
"""

from __future__ import annotations

import asyncio
import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import TextResourceContents
from pydantic import AnyUrl

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway
from rsm.mcp_server import build_server


REQUEST_CONTRACT_URI = "rsm://docs/request-contract/v1"
REQUEST_CONTRACT_PATH = (
    Path(__file__).resolve().parent.parent
    / "docs"
    / "rsm-mcp-request-contract.md"
)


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

    def _verify_doc(self, **overrides) -> dict:
        doc = {"schema_version": 1, "task_id": self.task_id}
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

    def _read_contract_resource(self) -> str:
        contents = list(
            asyncio.run(self.server.read_resource(REQUEST_CONTRACT_URI))
        )
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0].mime_type, "text/markdown")
        self.assertIsInstance(contents[0].content, str)
        return contents[0].content

    # -- tests -----------------------------------------------------------

    def test_tool_inventory_exactly_eleven(self):
        tools = asyncio.run(self.server.list_tools())
        self.assertEqual(
            sorted(t.name for t in tools),
            [
                "rsm_analyze_coverage",
                "rsm_analyze_coverage_completeness",
                "rsm_analyze_dependency_validity",
                "rsm_analyze_item_graph",
                "rsm_create_task",
                "rsm_execute_change_request",
                "rsm_fork_task",
                "rsm_get_context",
                "rsm_list_tasks",
                "rsm_submit_change_request",
                "rsm_verify_replay",
            ],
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
        templates = asyncio.run(self.server.list_resource_templates())
        self.assertEqual(prompts, [])
        self.assertEqual(templates, [])
        self.assertEqual(len(resources), 1)
        self.assertEqual(str(resources[0].uri), REQUEST_CONTRACT_URI)

    def test_tool_descriptions_publish_english_contract(self):
        """Die publizierten Tool-Descriptions (FastMCP list_tools) sind
        englisch und tragen die wesentlichen Vertragsaussagen — kein
        bloßes Worter-Raten, sondern die tragenden Semantiken."""
        tools = {t.name: t for t in asyncio.run(self.server.list_tools())}
        self.assertEqual(
            set(tools),
            {
                "rsm_analyze_coverage",
                "rsm_analyze_coverage_completeness",
                "rsm_analyze_dependency_validity",
                "rsm_analyze_item_graph",
                "rsm_create_task",
                "rsm_fork_task",
                "rsm_get_context",
                "rsm_list_tasks",
                "rsm_verify_replay",
                "rsm_submit_change_request",
                "rsm_execute_change_request",
            },
        )
        for name, tool in tools.items():
            desc = tool.description
            self.assertIsInstance(desc, str, name)
            self.assertGreater(len(desc), 100, name)
            # Englisch: keine deutschen Funktionswörter.
            for german in ("und ", "der ", "die ", "das ", "ist ", "für "):
                self.assertNotIn(german, desc.lower(), (name, german))
            desc_lower = " ".join(desc.lower().split())
            self.assertIn(REQUEST_CONTRACT_URI, desc)
            self.assertIn(
                "complete request and response contract",
                desc_lower,
                name,
            )
            self.assertIn(
                "does not constitute approval or authorization",
                desc_lower,
                name,
            )

        crt = tools["rsm_create_task"].description.lower()
        self.assertIn("persistent mutation", crt)
        self.assertIn("idempotency", crt)
        self.assertIn("idempotency_conflict", crt)
        self.assertIn("create_task", crt)  # Idempotenz-Scope
        self.assertIn("does not create items", crt)
        self.assertIn("task_id", crt)
        self.assertIn("no additional authorization", crt)

        ctx = tools["rsm_get_context"].description.lower()
        self.assertIn("read-only", ctx)
        self.assertIn("never mutates", ctx)
        # Watermark-Vertrag: based_on.sequence muss dem aktuellen
        # Task-Watermark entsprechen, sonst STALE_CONTEXT.
        self.assertIn("based_on", ctx)
        self.assertIn("stale_context", ctx)
        self.assertIn("watermark", ctx)

        vr = " ".join(tools["rsm_verify_replay"].description.lower().split())
        self.assertIn("read-only", vr)
        self.assertIn("replay", vr)
        self.assertIn("event log", vr)
        self.assertIn("consistent", vr)
        self.assertIn("integrity_violation", vr)
        # Kein Wahrheits-/Entscheidungsnachweis.
        self.assertIn("does not establish", vr)
        self.assertIn("recorded content is true", vr)
        # Watermark-Abgrenzung.
        self.assertIn("evaluated_at_sequence", vr)
        self.assertIn("not a", vr)  # "not a database-wide sequence"

        lt = " ".join(tools["rsm_list_tasks"].description.lower().split())
        self.assertIn("read-only", lt)
        self.assertIn("keyset", lt)
        self.assertIn("created_at", lt)
        self.assertIn("task_id", lt)
        self.assertIn("has_more", lt)
        self.assertIn("next_cursor", lt)
        self.assertIn("limit", lt)
        self.assertIn("single_read_snapshot", lt)
        self.assertIn("discovery", lt)
        # Kein Snapshot über mehrere Requests.
        self.assertIn("no snapshot is", lt)

        ag = " ".join(tools["rsm_analyze_item_graph"].description.lower().split())
        self.assertIn("read-only", ag)
        self.assertIn("dependencies", ag)
        self.assertIn("impact", ag)
        self.assertIn("reachability", ag)
        self.assertIn("active", ag)  # ACTIVE-only edges
        self.assertIn("complete", ag)
        self.assertIn("max_depth", ag)
        self.assertIn("max_nodes", ag)
        self.assertIn("evaluated_at_sequence", ag)
        # Kein Wahrheits-/Genehmigungsnachweis.
        self.assertIn("not an approval", ag)
        self.assertIn("not a", ag)  # z. B. "not a causal"

        sub = tools["rsm_submit_change_request"].description.lower()
        self.assertIn("valid=true", sub)
        self.assertIn("not", sub)  # "not an approval / not a prerequisite"
        self.assertIn("read-only", sub)
        self.assertIn("prerequisite", sub)

        exe = tools["rsm_execute_change_request"].description.lower()
        self.assertIn("idempotency", exe)
        self.assertIn("(operation, idempotency_key)", exe)
        self.assertIn("commit_outcome_unknown", exe)
        self.assertIn("coalesc", exe)  # "not coalesced"
        self.assertIn("persistent state", exe)
        # Präzisierungen: kanonische Request-Äquivalenz, COMMIT_OUTCOME_UNKNOWN
        # ist kein dokumentierter Fehlschlag, keine Linearisierbarkeit.
        self.assertIn("canonical", exe)
        self.assertIn("does not mean the mutation", exe)
        self.assertIn("linearizab", exe)

        frk = " ".join(tools["rsm_fork_task"].description.lower().split())
        self.assertIn("new, independent task", frk)
        self.assertIn("reconstructed state", frk)
        self.assertIn("as_of_sequence", frk)
        self.assertIn("watermark", frk)
        self.assertIn("historical", frk)
        self.assertIn("source task remains completely unchanged", frk)
        self.assertIn("no automatic", frk)
        self.assertIn("synchronization or merge", frk)
        self.assertIn("immediate source task", frk)
        self.assertIn("can itself be forked", frk)
        self.assertIn("idempotency", frk)
        self.assertIn("idempotency_conflict", frk)
        self.assertIn("fork_task", frk)  # Idempotenz-Scope
        self.assertIn("operation", frk)
        self.assertIn("task_id", frk)
        self.assertIn("no additional authorization", frk)

        cov = " ".join(tools["rsm_analyze_coverage"].description.lower().split())
        self.assertIn("read-only", cov)
        self.assertIn("requirement_item_ids", cov)
        self.assertIn("verification_item_ids", cov)
        self.assertIn("relation_type", cov)
        self.assertIn("direct", cov)
        self.assertIn("active", cov)
        self.assertIn("no transitive", cov)
        self.assertIn("no role inference", cov)
        self.assertIn("covered", cov)
        self.assertIn("uncovered", cov)
        self.assertIn("not", cov)  # "not a ..." / "no statement about truth"
        self.assertIn("does not constitute approval or authorization", cov)

        dv = " ".join(
            tools["rsm_analyze_dependency_validity"].description.lower().split()
        )
        self.assertIn("read-only", dv)
        self.assertIn("decision", dv)
        self.assertIn("requires", dv)
        self.assertIn("active", dv)
        self.assertIn("no_active_prerequisites", dv)
        self.assertIn("all_prerequisites_active", dv)
        self.assertIn("has_non_active_prerequisite", dv)
        self.assertIn("prerequisite_status", dv)
        self.assertIn("verbatim", dv)
        self.assertIn("not automatically invalid", dv)
        self.assertIn("no automatic status change", dv)
        self.assertIn("does not constitute approval or authorization", dv)

        cc = " ".join(
            tools["rsm_analyze_coverage_completeness"]
            .description.lower()
            .split()
        )
        self.assertIn("read-only", cc)
        self.assertIn("requirement", cc)
        self.assertIn("verifies", cc)
        self.assertIn("verification", cc)
        self.assertIn("covered", cc)
        self.assertIn("uncovered", cc)
        self.assertIn("not_applicable", cc)
        self.assertIn("nonconforming", cc)
        self.assertIn("single_read_snapshot", cc)
        self.assertIn("no transitive", cc)
        self.assertIn("structural fact", cc)
        self.assertIn("does not constitute approval or authorization", cc)

    def test_request_contract_resource_is_static_and_read_only(self):
        before = self._persistent_state()
        resources = asyncio.run(self.server.list_resources())
        self.assertEqual(len(resources), 1)
        resource = resources[0]
        self.assertEqual(str(resource.uri), REQUEST_CONTRACT_URI)
        self.assertEqual(resource.name, "rsm-request-contract")
        self.assertEqual(resource.mimeType, "text/markdown")
        templates = asyncio.run(self.server.list_resource_templates())
        self.assertEqual(templates, [])

        text = self._read_contract_resource()
        expected = REQUEST_CONTRACT_PATH.read_text(encoding="utf-8")
        self.assertEqual(text, expected)
        self.assertEqual(self._persistent_state(), before)

    def test_request_contract_resource_contains_contract_sections(self):
        text = self._read_contract_resource()
        for section in (
            "CreateTaskRequest",
            "ContextRequest",
            "ChangeRequest",
            "ADD_ITEM",
            "ADD_EVIDENCE",
            "LINK_EVIDENCE",
            "CREATE_RELATIONSHIP",
            "CHANGE_RELATIONSHIP",
            "REVOKE_RELATIONSHIP",
            "TRANSITION_ITEM",
            "AnalyzeCoverageRequest",
            "AnalyzeDependencyValidityRequest",
            "ForkTaskRequest",
            "Submit vs. Execute",
            "Idempotency",
            "Error codes",
        ):
            self.assertIn(section, text)

    def test_request_contract_resource_has_no_arbitrary_uri_access(self):
        for uri in (
            "rsm://docs/other",
            "file:///docs/rsm-mcp-request-contract.md",
        ):
            with self.subTest(uri=uri):
                with self.assertRaises(ValueError):
                    asyncio.run(self.server.read_resource(uri))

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
            ("rsm_analyze_coverage", "analyze_coverage"),
            (
                "rsm_analyze_coverage_completeness",
                "analyze_coverage_completeness",
            ),
            ("rsm_analyze_dependency_validity", "analyze_dependency_validity"),
            ("rsm_analyze_item_graph", "analyze_item_graph"),
            ("rsm_create_task", "create_task"),
            ("rsm_fork_task", "fork_task"),
            ("rsm_get_context", "get_context"),
            ("rsm_verify_replay", "verify_replay"),
            ("rsm_list_tasks", "list_tasks"),
            ("rsm_submit_change_request", "submit_change_request"),
            ("rsm_execute_change_request", "execute_change_request"),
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
        item = self.rsm.add_item(
            idempotency_key="sidefx-item", task_id=self.task_id,
            item_type="FACT", content="sidefx",
        )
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
        self._call(
            "rsm_execute_change_request",
            {"request": json.dumps(self._change_request("ADD_ITEM", {}))},
        )
        self._call(
            "rsm_verify_replay",
            {"request": json.dumps(self._verify_doc())},
        )
        self._call(
            "rsm_verify_replay", {"request": "{broken"}
        )
        self._call(
            "rsm_list_tasks", {"request": json.dumps({"schema_version": 1})}
        )
        self._call("rsm_list_tasks", {"request": "{broken"})
        self._call(
            "rsm_analyze_item_graph",
            {
                "request": json.dumps(
                    {
                        "schema_version": 1,
                        "task_id": self.task_id,
                        "item_id": item["item_id"],
                        "analysis": "DEPENDENCIES",
                    }
                )
            },
        )
        self._call(
            "rsm_analyze_item_graph",
            {"request": "{broken"},
        )
        self._call(
            "rsm_analyze_coverage_completeness",
            {
                "request": json.dumps(
                    {"schema_version": 1, "task_id": self.task_id}
                )
            },
        )
        self._call(
            "rsm_analyze_coverage_completeness",
            {"request": "{broken"},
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
        tool_names = {
            "rsm_analyze_coverage",
            "rsm_analyze_coverage_completeness",
            "rsm_analyze_dependency_validity",
            "rsm_analyze_item_graph",
            "rsm_create_task",
            "rsm_fork_task",
            "rsm_get_context",
            "rsm_verify_replay",
            "rsm_list_tasks",
            "rsm_submit_change_request",
            "rsm_execute_change_request",
        }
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
            expected = {
                "rsm_analyze_coverage": "analyze_coverage",
                "rsm_analyze_coverage_completeness": (
                    "analyze_coverage_completeness"
                ),
                "rsm_analyze_dependency_validity": (
                    "analyze_dependency_validity"
                ),
                "rsm_analyze_item_graph": "analyze_item_graph",
                "rsm_create_task": "create_task",
                "rsm_fork_task": "fork_task",
                "rsm_get_context": "get_context",
                "rsm_verify_replay": "verify_replay",
                "rsm_list_tasks": "list_tasks",
                "rsm_submit_change_request": "submit_change_request",
                "rsm_execute_change_request": "execute_change_request",
            }[node.name]
            self.assertEqual(call.func.attr, expected)
            self.assertIsInstance(call.func.value, ast.Name, node.name)
            self.assertEqual(call.func.value.id, "gateway", node.name)
            self.assertEqual(len(call.args), 1, node.name)
            self.assertIsInstance(call.args[0], ast.Name, node.name)
            self.assertEqual(call.args[0].id, "request", node.name)
            self.assertEqual(call.keywords, [], node.name)
        self.assertEqual(found, tool_names)

    # -- rsm_execute_change_request (Paket C) ------------------------------

    def _execute_doc(self, key: str | None = None, **overrides) -> dict:
        doc = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content="mcp-exec"),
        )
        if key is not None:
            doc["idempotency_key"] = key
        doc.update(overrides)
        return doc

    def test_execute_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(t for t in tools if t.name == "rsm_execute_change_request")
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_execute_passes_request_verbatim_and_calls_gateway_once(self):
        raw = json.dumps(self._execute_doc(key="k-verbatim"))
        captured = {}
        real = AgentGateway.execute_change_request

        def spy(gateway_self, request):
            out = real(gateway_self, request)
            captured["request"] = request
            captured["response"] = out
            return out

        with patch.object(AgentGateway, "execute_change_request", spy):
            result = self._call(
                "rsm_execute_change_request", {"request": raw}
            )
        self.assertEqual(captured["request"], raw)
        self.assertEqual(result, captured["response"])
        self.assertTrue(result["executed"])
        self.assertIsNone(result["error"])

    def test_execute_result_is_complete_gateway_envelope(self):
        doc = self._execute_doc(key="k-envelope")
        mcp_result = self._call(
            "rsm_execute_change_request", {"request": json.dumps(doc)}
        )
        for field in (
            "schema_version", "contract_versions", "validation_id",
            "request_hash", "operation", "task_id", "executed",
            "replayed", "idempotency_key", "evaluated_at_sequence",
            "executed_at_sequence", "result", "validation", "error",
        ):
            self.assertIn(field, mcp_result)
        self.assertEqual(mcp_result["operation"], "ADD_ITEM")
        self.assertEqual(mcp_result["task_id"], self.task_id)
        self.assertEqual(mcp_result["idempotency_key"], "k-envelope")
        self.assertTrue(mcp_result["executed"])
        self.assertFalse(mcp_result["replayed"])
        self.assertIsNone(mcp_result["error"])
        self.assertTrue(mcp_result["validation"]["valid"])

    def test_execute_domain_errors_stay_domain_responses(self):
        # VALIDATION-Fehler: ADD_ITEM ohne fields-Pflichtfelder.
        bad = self._change_request("ADD_ITEM", {})
        result = self._call(
            "rsm_execute_change_request", {"request": json.dumps(bad)}
        )
        self.assertFalse(result["executed"])
        self.assertIsNotNone(result["error"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

        # STALE_CONTEXT: based_on-Watermark durch vorherige Mutation überholt.
        wm = self._call(
            "rsm_execute_change_request",
            {"request": json.dumps(self._execute_doc(key="k-stale-1"))},
        )["evaluated_at_sequence"]
        stale_doc = self._execute_doc(
            key="k-stale-2",
            based_on={"kind": "SNAPSHOT", "sequence": wm},
        )
        stale = self._call(
            "rsm_execute_change_request",
            {"request": json.dumps(stale_doc)},
        )
        self.assertFalse(stale["executed"])
        self.assertEqual(stale["error"]["code"], "STALE_CONTEXT")

        # IDEMPOTENCY_CONFLICT: gleicher Key, abweichender Request.
        conflict_doc = self._execute_doc(
            key="k-conflict",
            fields=self._add_item_fields(content="other"),
        )
        self._call(
            "rsm_execute_change_request",
            {"request": json.dumps(self._execute_doc(key="k-conflict"))},
        )
        conflict = self._call(
            "rsm_execute_change_request",
            {"request": json.dumps(conflict_doc)},
        )
        self.assertFalse(conflict["executed"])
        self.assertEqual(
            conflict["error"]["code"], "IDEMPOTENCY_CONFLICT"
        )

    def test_execute_duplicate_json_keys_rejected_by_gateway_parser(self):
        raw = (
            '{"schema_version": 1, "operation": "ADD_ITEM", '
            '"operation": "ADD_ITEM", '
            f'"task_id": "{self.task_id}", "actor": "a", "fields": {{}}}}'
        )
        json.loads(raw)  # Selbstcheck: gültige Syntax
        result = self._call(
            "rsm_execute_change_request", {"request": raw}
        )
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("duplicate", result["error"]["message"])

    def test_execute_idempotency_key_passes_through_unchanged(self):
        doc = self._execute_doc(key="mcp-explicit-key")
        first = self._call(
            "rsm_execute_change_request", {"request": json.dumps(doc)}
        )
        self.assertTrue(first["executed"])
        self.assertEqual(first["idempotency_key"], "mcp-explicit-key")

        second = self._call(
            "rsm_execute_change_request", {"request": json.dumps(doc)}
        )
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["idempotency_key"], "mcp-explicit-key")

        # Genau eine Mutation: Replay erzeugt kein zweites Event/Item.
        snapshot = self.rsm.get_snapshot(self.task_id)
        matches = [
            i for i in snapshot.items
            if i.get("content") == "mcp-exec"
        ]
        self.assertEqual(len(matches), 1)

    def test_execute_replay_returns_original_response_not_live_state(self):
        doc = self._execute_doc(
            key="k-replay-stale",
            fields=self._add_item_fields(content="replay-stale"),
        )
        first = self._call(
            "rsm_execute_change_request", {"request": json.dumps(doc)}
        )
        self.assertTrue(first["executed"])
        item_id = first["result"]["item_id"]

        trans = self._change_request(
            "TRANSITION_ITEM",
            {
                "item_id": item_id,
                "expected_version": 1,
                "target_status": "UNDER_REVIEW",
                "reason": "review",
            },
        )
        trans["idempotency_key"] = "k-transition"
        moved = self._call(
            "rsm_execute_change_request", {"request": json.dumps(trans)}
        )
        self.assertTrue(moved["executed"])

        second = self._call(
            "rsm_execute_change_request", {"request": json.dumps(doc)}
        )
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        # Replay liefert die gespeicherte Original-Response, nicht den
        # aktuellen Zustand des Items.
        self.assertEqual(second["result"], first["result"])
        self.assertEqual(second["result"]["status"], "ACTIVE")
        self.assertEqual(second["result"]["version"], 1)

        ctx = self._call(
            "rsm_get_context", {"request": json.dumps(self._context_request())}
        )
        live = next(i for i in ctx["items"] if i["item_id"] == item_id)
        self.assertEqual(live["status"], "UNDER_REVIEW")
        self.assertEqual(live["version"], 2)
        # Das Replay erzeugt weder Event noch Sequenz-Fortschritt.
        self.assertEqual(ctx["snapshot_sequence"], moved["executed_at_sequence"])
        events = self.rsm.get_events(task_id=self.task_id)
        self.assertEqual(events[-1]["event_seq"], moved["executed_at_sequence"])

    # -- rsm_verify_replay (Phase 10) --------------------------------------

    def test_verify_replay_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(t for t in tools if t.name == "rsm_verify_replay")
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_verify_replay_success_response(self):
        self.rsm.add_item(
            idempotency_key="vr-item", task_id=self.task_id,
            item_type="FACT", content="vr",
        )
        events = self.rsm.get_events(task_id=self.task_id)
        watermark = self.rsm.get_snapshot(self.task_id).task[
            "last_event_seq"
        ]
        result = self._call(
            "rsm_verify_replay",
            {"request": json.dumps(self._verify_doc())},
        )
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "REPLAY_VERIFICATION")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertIs(result["consistent"], True)
        self.assertEqual(result["event_count"], len(events))
        self.assertEqual(result["evaluated_at_sequence"], watermark)
        self.assertEqual(
            result["scope"], "events_1_to_evaluated_at_sequence"
        )
        self.assertEqual(
            result["contract_versions"], {"replay_verification": 1}
        )
        self.assertTrue(result["limitations"])
        self.assertNotIn("ok", result)
        self.assertNotIn("error", result)

    def test_verify_replay_missing_task_error(self):
        result = self._call(
            "rsm_verify_replay",
            {
                "request": json.dumps(
                    self._verify_doc(task_id="no-such-task")
                )
            },
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_verify_replay_integrity_violation_error(self):
        item = self.rsm.add_item(
            idempotency_key="vr-tamper", task_id=self.task_id,
            item_type="FACT", content="orig",
        )
        self.store.connection.execute(
            "UPDATE items SET content = 'tampered' WHERE item_id = ?",
            (item["item_id"],),
        )
        before = self._persistent_state()
        result = self._call(
            "rsm_verify_replay",
            {"request": json.dumps(self._verify_doc())},
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(
            result["error"]["code"], "INTEGRITY_VIOLATION"
        )
        # Der Fehlerpfad mutiert ebenfalls nichts.
        self.assertEqual(self._persistent_state(), before)

    def test_verify_replay_result_identical_to_gateway(self):
        doc = self._verify_doc()
        direct = self.gw.verify_replay(doc)
        via_mcp = self._call(
            "rsm_verify_replay", {"request": json.dumps(doc)}
        )
        self.assertEqual(via_mcp, direct)

    def test_verify_replay_passes_request_verbatim(self):
        raw = json.dumps(self._verify_doc())
        captured = {}
        real = AgentGateway.verify_replay

        def spy(gateway_self, request):
            out = real(gateway_self, request)
            captured["request"] = request
            captured["response"] = out
            return out

        with patch.object(AgentGateway, "verify_replay", spy):
            result = self._call(
                "rsm_verify_replay", {"request": raw}
            )
        self.assertEqual(captured["request"], raw)
        self.assertEqual(result, captured["response"])

    # -- rsm_list_tasks (Phase 10) ------------------------------------------

    def _list_doc(self, **overrides) -> dict:
        doc = {"schema_version": 1}
        doc.update(overrides)
        return doc

    def test_list_tasks_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(t for t in tools if t.name == "rsm_list_tasks")
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_list_tasks_success_response(self):
        result = self._call(
            "rsm_list_tasks",
            {"request": json.dumps(self._list_doc())},
        )
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "TASK_LIST")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["limit"], 100)
        self.assertIs(result["has_more"], False)
        self.assertIsNone(result["next_cursor"])
        self.assertEqual(
            result["consistency"], "single_read_snapshot"
        )
        self.assertEqual(
            result["contract_versions"], {"task_list": 1}
        )
        self.assertNotIn("ok", result)
        self.assertNotIn("error", result)
        task = result["tasks"][0]
        self.assertEqual(task["task_id"], self.task_id)
        self.assertEqual(
            set(task),
            {
                "task_id", "title", "status", "created_at",
                "updated_at", "last_event_seq",
            },
        )

    def test_list_tasks_error_document(self):
        for raw in ("{broken", "[1,2]", '"text"'):
            result = self._call("rsm_list_tasks", {"request": raw})
            self.assertIn("error", result, raw)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", raw
            )
        bad = self._list_doc(limit=0)
        result = self._call(
            "rsm_list_tasks", {"request": json.dumps(bad)}
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Strukturverletzung: Cursor ohne task_id → VALIDATION_ERROR.
        # (Beliebige nicht-leere created_at-Strings sind gültige
        # Positionen — opaker Marker, Spec §3.)
        bad_cursor = self._list_doc(cursor={"created_at": "x"})
        result = self._call(
            "rsm_list_tasks", {"request": json.dumps(bad_cursor)}
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_list_tasks_result_identical_to_gateway(self):
        doc = self._list_doc(limit=10)
        direct = self.gw.list_tasks(doc)
        via_mcp = self._call(
            "rsm_list_tasks", {"request": json.dumps(doc)}
        )
        self.assertEqual(via_mcp, direct)

    def test_list_tasks_passes_request_verbatim(self):
        raw = json.dumps(self._list_doc())
        captured = {}
        real = AgentGateway.list_tasks

        def spy(gateway_self, request):
            out = real(gateway_self, request)
            captured["request"] = request
            captured["response"] = out
            return out

        with patch.object(AgentGateway, "list_tasks", spy):
            result = self._call(
                "rsm_list_tasks", {"request": raw}
            )
        self.assertEqual(captured["request"], raw)
        self.assertEqual(result, captured["response"])

    # -- rsm_analyze_item_graph (Phase 10) ------------------------------------

    def _graph_doc(self, item_id: str, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "task_id": self.task_id,
            "item_id": item_id,
            "analysis": "DEPENDENCIES",
        }
        doc.update(overrides)
        return doc

    def _graph_fixture(self):
        a = self.rsm.add_item(
            idempotency_key="ga", task_id=self.task_id,
            item_type="FACT", content="A",
        )
        b = self.rsm.add_item(
            idempotency_key="gb", task_id=self.task_id,
            item_type="FACT", content="B",
        )
        rel = self.rsm.create_relationship(
            idempotency_key="gr",
            source_item_id=a["item_id"], target_item_id=b["item_id"],
            relation_type="DEPENDS_ON", reason="dep", actor="agent-1",
        )
        return a, b, rel

    def test_analyze_item_graph_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(
            t for t in tools if t.name == "rsm_analyze_item_graph"
        )
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_analyze_item_graph_success_response(self):
        a, b, rel = self._graph_fixture()
        result = self._call(
            "rsm_analyze_item_graph",
            {"request": json.dumps(self._graph_doc(a["item_id"]))},
        )
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "ITEM_GRAPH_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["item_id"], a["item_id"])
        self.assertEqual(result["analysis"], "DEPENDENCIES")
        self.assertEqual(result["result_count"], 1)
        entry = result["results"][0]
        self.assertEqual(entry["item_id"], b["item_id"])
        self.assertEqual(entry["distance"], 1)
        self.assertEqual(
            entry["path_relationship_ids"], [rel["relationship_id"]]
        )
        self.assertIs(result["complete"], True)
        self.assertEqual(result["incomplete_reasons"], [])
        self.assertEqual(
            result["limits"], {"max_depth": 64, "max_nodes": 500}
        )
        self.assertEqual(
            result["consistency"], "single_read_snapshot"
        )
        self.assertEqual(
            result["contract_versions"], {"item_graph_analysis": 1}
        )
        self.assertNotIn("untrusted_scope", result["trust"])
        self.assertNotIn("ok", result)
        self.assertNotIn("error", result)

    def test_analyze_item_graph_error_documents(self):
        # Transport-/Schemafehler.
        for raw in ("{broken", "[1,2]", '"text"'):
            result = self._call(
                "rsm_analyze_item_graph", {"request": raw}
            )
            self.assertIn("error", result, raw)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", raw
            )
        # Domain-Fehler bleiben strukturierte Tool-Ergebnisse.
        result = self._call(
            "rsm_analyze_item_graph",
            {"request": json.dumps(self._graph_doc("missing-item"))},
        )
        self.assertEqual(result["error"]["code"], "ITEM_NOT_FOUND")
        result = self._call(
            "rsm_analyze_item_graph",
            {
                "request": json.dumps(
                    self._graph_doc("x", task_id="no-such-task")
                )
            },
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")
        result = self._call(
            "rsm_analyze_item_graph",
            {
                "request": json.dumps(
                    self._graph_doc("x", analysis="nonsense")
                )
            },
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_analyze_item_graph_result_identical_to_gateway(self):
        a, _b, _rel = self._graph_fixture()
        doc = self._graph_doc(a["item_id"], max_depth=5)
        direct = self.gw.analyze_item_graph(doc)
        via_mcp = self._call(
            "rsm_analyze_item_graph", {"request": json.dumps(doc)}
        )
        self.assertEqual(via_mcp, direct)
        # Fehlerfall: identisches Fehlerdokument.
        bad = self._graph_doc("missing-item")
        self.assertEqual(
            self._call(
                "rsm_analyze_item_graph", {"request": json.dumps(bad)}
            ),
            self.gw.analyze_item_graph(bad),
        )

    def test_analyze_item_graph_passes_request_verbatim(self):
        a, _b, _rel = self._graph_fixture()
        raw = json.dumps(self._graph_doc(a["item_id"]))
        captured = {}
        real = AgentGateway.analyze_item_graph

        def spy(gateway_self, request):
            out = real(gateway_self, request)
            captured["request"] = request
            captured["response"] = out
            return out

        with patch.object(AgentGateway, "analyze_item_graph", spy):
            result = self._call(
                "rsm_analyze_item_graph", {"request": raw}
            )
        self.assertEqual(captured["request"], raw)
        self.assertEqual(result, captured["response"])

    # -- rsm_create_task ---------------------------------------------------

    def _create_doc(self, key: str | None = None, **overrides) -> dict:
        doc = {"schema_version": 1, "title": "MCP Task"}
        if key is not None:
            doc["idempotency_key"] = key
        doc.update(overrides)
        return doc

    def test_create_task_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(t for t in tools if t.name == "rsm_create_task")
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_create_task_passes_request_verbatim_and_calls_gateway_once(self):
        raw = json.dumps(self._create_doc(key="crt-verbatim"))
        captured = {}
        real = AgentGateway.create_task

        def spy(gateway_self, request):
            out = real(gateway_self, request)
            captured["request"] = request
            captured["response"] = out
            return out

        with patch.object(AgentGateway, "create_task", spy):
            result = self._call("rsm_create_task", {"request": raw})
        self.assertEqual(captured["request"], raw)
        self.assertEqual(result, captured["response"])
        self.assertTrue(result["executed"])
        self.assertIsNone(result["error"])

    def test_create_task_result_is_complete_envelope(self):
        result = self._call(
            "rsm_create_task",
            {"request": json.dumps(self._create_doc(key="crt-envelope"))},
        )
        for field in (
            "schema_version", "contract_versions", "validation_id",
            "request_hash", "operation", "task_id", "executed",
            "replayed", "idempotency_key", "evaluated_at_sequence",
            "executed_at_sequence", "result", "validation", "error",
        ):
            self.assertIn(field, result)
        self.assertEqual(result["operation"], "CREATE_TASK")
        self.assertEqual(result["idempotency_key"], "crt-envelope")
        self.assertTrue(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["result"]["title"], "MCP Task")
        self.assertEqual(result["task_id"], result["result"]["task_id"])

    def test_create_task_replay_and_conflict_via_mcp(self):
        doc = self._create_doc(key="crt-idem")
        raw = json.dumps(doc)
        first = self._call("rsm_create_task", {"request": raw})
        second = self._call("rsm_create_task", {"request": raw})
        self.assertTrue(first["executed"])
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["result"], first["result"])

        conflict = self._call(
            "rsm_create_task",
            {
                "request": json.dumps(
                    self._create_doc(key="crt-idem", title="Other")
                )
            },
        )
        self.assertFalse(conflict["executed"])
        self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")

        # Genau ein Task/Event trotz Replay + Conflict.
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) c FROM tasks"
            ).fetchone()["c"],
            2,  # setUp-Task + erzeugter Task
        )

    def test_create_task_invalid_request_returns_error_envelope(self):
        result = self._call(
            "rsm_create_task",
            {"request": json.dumps({"schema_version": 1, "title": ""})},
        )
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIsNone(result["task_id"])
        self.assertIsNone(result["result"])

    def test_create_task_result_usable_by_get_context(self):
        created = self._call(
            "rsm_create_task",
            {"request": json.dumps(self._create_doc(key="crt-ctx"))},
        )
        task_id = created["result"]["task_id"]
        ctx = self._call(
            "rsm_get_context",
            {
                "request": json.dumps(
                    {
                        "schema_version": 1,
                        "kind": "CURRENT",
                        "task_id": task_id,
                    }
                )
            },
        )
        self.assertEqual(ctx["task_id"], task_id)
        self.assertEqual(ctx["task"]["title"], "MCP Task")
        self.assertEqual(ctx["snapshot_sequence"], 1)

    # -- rsm_fork_task -----------------------------------------------------

    def _fork_doc(self, key: str | None = None, **overrides) -> dict:
        doc = {"schema_version": 1, "source_task_id": self.task_id}
        if key is not None:
            doc["idempotency_key"] = key
        doc.update(overrides)
        return doc

    def test_fork_task_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(t for t in tools if t.name == "rsm_fork_task")
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_fork_task_success_returns_complete_envelope(self):
        item = self.rsm.add_item(
            idempotency_key="fork-src-item",
            task_id=self.task_id,
            item_type="FACT",
            content="fork me",
        )
        result = self._call(
            "rsm_fork_task",
            {"request": json.dumps(self._fork_doc(key="fork-ok"))},
        )
        for field in (
            "schema_version", "contract_versions", "validation_id",
            "request_hash", "operation", "task_id", "executed",
            "replayed", "idempotency_key", "evaluated_at_sequence",
            "executed_at_sequence", "result", "validation", "error",
        ):
            self.assertIn(field, result)
        self.assertEqual(result["operation"], "FORK_TASK")
        self.assertEqual(result["idempotency_key"], "fork-ok")
        self.assertTrue(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["error"])
        fork = result["result"]
        self.assertEqual(
            set(fork), {"task", "fork", "id_map"}
        )
        fork_task_id = fork["fork"]["fork_task_id"]
        self.assertEqual(result["task_id"], fork_task_id)
        self.assertNotEqual(fork_task_id, self.task_id)
        self.assertEqual(fork["fork"]["source_task_id"], self.task_id)
        self.assertEqual(
            set(fork["id_map"]["items"]), {item["item_id"]}
        )
        # Fork ist eigenständig nutzbar und replay-konsistent.
        self.assertTrue(
            self.rsm.verify_replay(task_id=fork_task_id).consistent
        )
        ctx = self._call(
            "rsm_get_context",
            {
                "request": json.dumps(
                    {
                        "schema_version": 1,
                        "kind": "CURRENT",
                        "task_id": fork_task_id,
                    }
                )
            },
        )
        self.assertEqual(len(ctx["items"]), 1)
        self.assertEqual(ctx["items"][0]["content"], "fork me")

    def test_fork_task_result_identical_to_gateway(self):
        doc = self._fork_doc(key="fork-parity")
        # Mutation mit identischem Key/Request: erster Aufruf executed,
        # alle weiteren sind Replay — Envelope-Vergleich auf Replay-Pfad.
        self.gw.fork_task(json.dumps(doc))
        direct = self.gw.fork_task(json.dumps(doc))
        via_mcp = self._call(
            "rsm_fork_task", {"request": json.dumps(doc)}
        )
        self.assertTrue(direct["replayed"])
        self.assertEqual(via_mcp, direct)

    def test_fork_task_replay_and_conflict_via_mcp(self):
        doc = self._fork_doc(key="fork-idem")
        raw = json.dumps(doc)
        first = self._call("rsm_fork_task", {"request": raw})
        second = self._call("rsm_fork_task", {"request": raw})
        self.assertTrue(first["executed"])
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["result"], first["result"])

        conflict = self._call(
            "rsm_fork_task",
            {
                "request": json.dumps(
                    self._fork_doc(key="fork-idem", title="Other")
                )
            },
        )
        self.assertFalse(conflict["executed"])
        self.assertEqual(conflict["error"]["code"], "IDEMPOTENCY_CONFLICT")

    def test_fork_task_invalid_json_and_fields(self):
        for raw in ("{broken", "[1,2]", '"text"', "123"):
            result = self._call("rsm_fork_task", {"request": raw})
            self.assertIn("error", result, raw)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        for doc in (
            {"schema_version": 1},
            {"schema_version": 2, "source_task_id": self.task_id},
            {"schema_version": 1, "source_task_id": ""},
            {
                "schema_version": 1,
                "source_task_id": self.task_id,
                "as_of_sequence": "x",
            },
            {
                "schema_version": 1,
                "source_task_id": self.task_id,
                "title": "",
            },
            {
                "schema_version": 1,
                "source_task_id": self.task_id,
                "unknown": 1,
            },
        ):
            with self.subTest(doc=doc):
                result = self._call(
                    "rsm_fork_task", {"request": json.dumps(doc)}
                )
                self.assertFalse(result["executed"])
                self.assertIsNotNone(result["error"])
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) c FROM task_forks"
            ).fetchone()["c"],
            0,
        )

    def test_fork_task_gateway_error_wrapped_in_envelope(self):
        # Unbekannte Quell-Task → TASK_NOT_FOUND als strukturierte
        # Gateway-Fehlerhülle, kein Transportfehler.
        result = self._call(
            "rsm_fork_task",
            {
                "request": json.dumps(
                    self._fork_doc(key="fork-missing", source_task_id="nope")
                )
            },
        )
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")
        self.assertIsNone(result["result"])
        self.assertIsNone(result["task_id"])

    def test_fork_task_passes_request_verbatim(self):
        raw = json.dumps(self._fork_doc(key="fork-verbatim"))
        captured = {}
        real = AgentGateway.fork_task

        def spy(gateway_self, request):
            out = real(gateway_self, request)
            captured["request"] = request
            captured["response"] = out
            return out

        with patch.object(AgentGateway, "fork_task", spy):
            result = self._call("rsm_fork_task", {"request": raw})
        self.assertEqual(captured["request"], raw)
        self.assertEqual(result, captured["response"])
        self.assertTrue(result["executed"])

    # -- rsm_analyze_coverage ----------------------------------------------

    def _coverage_doc(self, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "task_id": self.task_id,
            "requirement_item_ids": [],
            "verification_item_ids": [],
            "relation_type": "DEPENDS_ON",
        }
        doc.update(overrides)
        return doc

    def _coverage_fixture(self):
        req = self.rsm.add_item(
            idempotency_key="cov-req", task_id=self.task_id,
            item_type="FACT", content="req",
        )
        ver = self.rsm.add_item(
            idempotency_key="cov-ver", task_id=self.task_id,
            item_type="FACT", content="ver",
        )
        rel = self.rsm.create_relationship(
            idempotency_key="cov-rel",
            source_item_id=req["item_id"], target_item_id=ver["item_id"],
            relation_type="DEPENDS_ON", reason="dep", actor="agent-1",
        )
        return req, ver, rel

    def test_analyze_coverage_schema_has_single_request_argument(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(t for t in tools if t.name == "rsm_analyze_coverage")
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_analyze_coverage_success_response(self):
        req, ver, rel = self._coverage_fixture()
        doc = self._coverage_doc(
            requirement_item_ids=[req["item_id"]],
            verification_item_ids=[ver["item_id"]],
        )
        result = self._call(
            "rsm_analyze_coverage", {"request": json.dumps(doc)}
        )
        self.assertEqual(result["kind"], "COVERAGE_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["relation_type"], "DEPENDS_ON")
        self.assertEqual(result["evaluated_at_sequence"],
                         result["evaluated_at_sequence"])
        self.assertEqual(result["covered_count"], 1)
        self.assertEqual(result["uncovered_count"], 0)
        entry = result["requirements"][0]
        self.assertEqual(entry["requirement_item_id"], req["item_id"])
        self.assertEqual(entry["status"], "COVERED")
        self.assertEqual(
            entry["links"][0]["relationship_id"], rel["relationship_id"]
        )
        self.assertNotIn("error", result)

    def test_analyze_coverage_error_documents(self):
        for raw in ("{broken", "[1,2]", '"text"'):
            result = self._call("rsm_analyze_coverage", {"request": raw})
            self.assertIn("error", result, raw)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Fehlende Pflichtfelder.
        result = self._call(
            "rsm_analyze_coverage",
            {"request": json.dumps({"schema_version": 1})},
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Überlappende ID-Mengen → VALIDATION_ERROR.
        req, ver, _ = self._coverage_fixture()
        overlap = self._coverage_doc(
            requirement_item_ids=[req["item_id"]],
            verification_item_ids=[req["item_id"]],
        )
        result = self._call(
            "rsm_analyze_coverage", {"request": json.dumps(overlap)}
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Ungültiger Relationship-Typ.
        bad_rel = self._coverage_doc(
            requirement_item_ids=[req["item_id"]],
            verification_item_ids=[ver["item_id"]],
            relation_type="NOPE",
        )
        result = self._call(
            "rsm_analyze_coverage", {"request": json.dumps(bad_rel)}
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Item-ID außerhalb der Task → ITEM_NOT_FOUND.
        foreign = self._coverage_doc(
            requirement_item_ids=["not-an-item"],
            verification_item_ids=[ver["item_id"]],
        )
        result = self._call(
            "rsm_analyze_coverage", {"request": json.dumps(foreign)}
        )
        self.assertEqual(result["error"]["code"], "ITEM_NOT_FOUND")
        # Unbekannte Task → TASK_NOT_FOUND.
        no_task = self._coverage_doc(
            task_id="missing-task",
            requirement_item_ids=[req["item_id"]],
            verification_item_ids=[ver["item_id"]],
        )
        result = self._call(
            "rsm_analyze_coverage", {"request": json.dumps(no_task)}
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_analyze_coverage_result_identical_to_gateway(self):
        req, ver, _ = self._coverage_fixture()
        doc = self._coverage_doc(
            requirement_item_ids=[req["item_id"]],
            verification_item_ids=[ver["item_id"]],
        )
        direct = self.gw.analyze_coverage(json.dumps(doc))
        via_mcp = self._call(
            "rsm_analyze_coverage", {"request": json.dumps(doc)}
        )
        self.assertEqual(via_mcp, direct)

    def test_analyze_coverage_read_only(self):
        req, ver, _ = self._coverage_fixture()
        before = self._persistent_state()
        doc = self._coverage_doc(
            requirement_item_ids=[req["item_id"]],
            verification_item_ids=[ver["item_id"]],
        )
        self._call("rsm_analyze_coverage", {"request": json.dumps(doc)})
        self._call("rsm_analyze_coverage", {"request": "{broken"})
        self.assertEqual(self._persistent_state(), before)

    # -- rsm_analyze_dependency_validity -----------------------------------

    def _validity_doc(self, **overrides) -> dict:
        doc = {"schema_version": 1, "task_id": self.task_id}
        doc.update(overrides)
        return doc

    def _validity_fixture(self):
        decision = self.rsm.add_item(
            idempotency_key="dv-dec", task_id=self.task_id,
            item_type="DECISION", content="decision",
        )
        prereq = self.rsm.add_item(
            idempotency_key="dv-pre", task_id=self.task_id,
            item_type="FACT", content="prereq",
        )
        rel = self.rsm.create_relationship(
            idempotency_key="dv-rel",
            source_item_id=decision["item_id"],
            target_item_id=prereq["item_id"],
            relation_type="REQUIRES", reason="req", actor="agent-1",
        )
        return decision, prereq, rel

    def test_analyze_dependency_validity_schema_single_request(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(
            t for t in tools if t.name == "rsm_analyze_dependency_validity"
        )
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_analyze_dependency_validity_success_response(self):
        decision, prereq, rel = self._validity_fixture()
        result = self._call(
            "rsm_analyze_dependency_validity",
            {"request": json.dumps(self._validity_doc())},
        )
        self.assertEqual(result["kind"], "DEPENDENCY_VALIDITY_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["relation_type"], "REQUIRES")
        self.assertEqual(result["decision_count"], 1)
        self.assertEqual(
            result["state_counts"]["ALL_PREREQUISITES_ACTIVE"], 1
        )
        row = result["decisions"][0]
        self.assertEqual(row["decision_item_id"], decision["item_id"])
        self.assertEqual(row["state"], "ALL_PREREQUISITES_ACTIVE")
        p = row["prerequisites"][0]
        self.assertEqual(p["relationship_id"], rel["relationship_id"])
        self.assertEqual(p["prerequisite_item_id"], prereq["item_id"])
        self.assertEqual(p["prerequisite_status"], "ACTIVE")
        self.assertIsNone(p["finding"])
        self.assertNotIn("error", result)

    def test_analyze_dependency_validity_error_documents(self):
        for raw in ("{broken", "[1,2]", '"text"'):
            result = self._call(
                "rsm_analyze_dependency_validity", {"request": raw}
            )
            self.assertIn("error", result, raw)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Fehlende Pflichtfelder / unbekannte Felder.
        for doc in (
            {"task_id": self.task_id},
            {"schema_version": 1},
            {"schema_version": 1, "task_id": self.task_id, "x": 1},
        ):
            result = self._call(
                "rsm_analyze_dependency_validity",
                {"request": json.dumps(doc)},
            )
            self.assertIn("error", result, doc)
        # Unbekannte Task → TASK_NOT_FOUND.
        result = self._call(
            "rsm_analyze_dependency_validity",
            {"request": json.dumps(self._validity_doc(task_id="nope"))},
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_analyze_dependency_validity_result_identical_to_gateway(self):
        self._validity_fixture()
        doc = self._validity_doc()
        direct = self.gw.analyze_dependency_validity(json.dumps(doc))
        via_mcp = self._call(
            "rsm_analyze_dependency_validity",
            {"request": json.dumps(doc)},
        )
        self.assertEqual(via_mcp, direct)

    def test_analyze_dependency_validity_read_only(self):
        self._validity_fixture()
        before = self._persistent_state()
        self._call(
            "rsm_analyze_dependency_validity",
            {"request": json.dumps(self._validity_doc())},
        )
        self._call(
            "rsm_analyze_dependency_validity", {"request": "{broken"}
        )
        self.assertEqual(self._persistent_state(), before)

    # -- rsm_analyze_coverage_completeness -------------------------------

    def _completeness_doc(self, **overrides) -> dict:
        doc = {"schema_version": 1, "task_id": self.task_id}
        doc.update(overrides)
        return doc

    def _completeness_fixture(self):
        req = self.rsm.add_item(
            idempotency_key="cc-req", task_id=self.task_id,
            item_type="REQUIREMENT", content="requirement",
        )
        ver = self.rsm.add_item(
            idempotency_key="cc-ver", task_id=self.task_id,
            item_type="VERIFICATION", content="verification",
        )
        rel = self.rsm.create_relationship(
            idempotency_key="cc-rel",
            source_item_id=ver["item_id"],
            target_item_id=req["item_id"],
            relation_type="VERIFIES", reason="verifies", actor="agent-1",
        )
        return req, ver, rel

    def test_analyze_coverage_completeness_schema_single_request(self):
        tools = asyncio.run(self.server.list_tools())
        tool = next(
            t
            for t in tools
            if t.name == "rsm_analyze_coverage_completeness"
        )
        schema = tool.inputSchema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema.get("required"), ["request"])
        self.assertEqual(set(schema["properties"]), {"request"})
        self.assertEqual(schema["properties"]["request"]["type"], "string")

    def test_analyze_coverage_completeness_success_response(self):
        req, ver, rel = self._completeness_fixture()
        result = self._call(
            "rsm_analyze_coverage_completeness",
            {"request": json.dumps(self._completeness_doc())},
        )
        self.assertEqual(result["kind"], "COVERAGE_COMPLETENESS_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["relation_type"], "VERIFIES")
        self.assertEqual(result["requirement_count"], 1)
        self.assertEqual(result["assessed_count"], 1)
        self.assertEqual(result["covered_count"], 0)
        self.assertEqual(result["uncovered_count"], 1)
        self.assertEqual(result["not_applicable_count"], 0)
        entry = result["requirements"][0]
        self.assertEqual(entry["requirement_item_id"], req["item_id"])
        self.assertEqual(entry["requirement_status"], "ACTIVE")
        self.assertEqual(entry["state"], "UNCOVERED")
        link = entry["links"][0]
        self.assertEqual(link["relationship_id"], rel["relationship_id"])
        self.assertEqual(link["verification_item_id"], ver["item_id"])
        self.assertEqual(link["verification_status"], "ACTIVE")
        self.assertEqual(result["consistency"], "single_read_snapshot")
        self.assertEqual(
            result["contract_versions"],
            {"coverage_completeness_analysis": 1},
        )
        self.assertEqual(
            result["trust"]["content_trust"], "NO_AGENT_CONTENT"
        )
        self.assertTrue(result["limitations"])
        self.assertNotIn("error", result)

    def test_analyze_coverage_completeness_error_documents(self):
        for raw in ("{broken", "[1,2]", '"text"'):
            result = self._call(
                "rsm_analyze_coverage_completeness",
                {"request": raw},
            )
            self.assertIn("error", result, raw)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Fehlende Pflichtfelder / unbekannte Felder.
        for doc in (
            {"task_id": self.task_id},
            {"schema_version": 1},
            {"schema_version": 1, "task_id": self.task_id, "x": 1},
        ):
            result = self._call(
                "rsm_analyze_coverage_completeness",
                {"request": json.dumps(doc)},
            )
            self.assertIn("error", result, doc)
        # Falsche schema_version.
        result = self._call(
            "rsm_analyze_coverage_completeness",
            {"request": json.dumps(self._completeness_doc(schema_version=2))},
        )
        self.assertEqual(
            result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION"
        )
        # Unbekannte Task → TASK_NOT_FOUND.
        result = self._call(
            "rsm_analyze_coverage_completeness",
            {"request": json.dumps(self._completeness_doc(task_id="nope"))},
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_analyze_coverage_completeness_result_identical_to_gateway(self):
        self._completeness_fixture()
        doc = self._completeness_doc()
        direct = self.gw.analyze_coverage_completeness(json.dumps(doc))
        via_mcp = self._call(
            "rsm_analyze_coverage_completeness",
            {"request": json.dumps(doc)},
        )
        self.assertEqual(via_mcp, direct)

    def test_analyze_coverage_completeness_read_only(self):
        self._completeness_fixture()
        before = self._persistent_state()
        self._call(
            "rsm_analyze_coverage_completeness",
            {"request": json.dumps(self._completeness_doc())},
        )
        self._call(
            "rsm_analyze_coverage_completeness", {"request": "{broken"}
        )
        self.assertEqual(self._persistent_state(), before)

    def test_all_tools_share_single_gateway_instance(self):
        names = [
            "rsm_analyze_coverage",
            "rsm_analyze_coverage_completeness",
            "rsm_analyze_dependency_validity",
            "rsm_analyze_item_graph",
            "rsm_create_task",
            "rsm_fork_task",
            "rsm_get_context",
            "rsm_verify_replay",
            "rsm_list_tasks",
            "rsm_submit_change_request",
            "rsm_execute_change_request",
        ]
        gateways = []
        for name in names:
            tool = self.server._tool_manager.get_tool(name)
            self.assertIsNotNone(tool)
            fn = tool.fn
            self.assertIn("gateway", fn.__code__.co_freevars)
            idx = fn.__code__.co_freevars.index("gateway")
            gateways.append(fn.__closure__[idx].cell_contents)
        self.assertIs(gateways[0], gateways[1])
        self.assertIs(gateways[1], gateways[2])
        self.assertIsInstance(gateways[0], AgentGateway)


class MCPStdioIntegrationTests(unittest.TestCase):
    """Paket C T13/T14 — echter stdio-ClientSession gegen ``python -m
    rsm.mcp_server --db <file>`` mit unabhängiger SQLite-Kontrolle."""

    REPO_ROOT = Path(__file__).resolve().parent.parent

    def _run_session(self, db_path: Path, task_id: str, key: str):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.REPO_ROOT)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "rsm.mcp_server", "--db", str(db_path)],
            env=env,
            cwd=str(self.REPO_ROOT),
        )

        async def session():
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session_:
                    await session_.initialize()
                    tools = await session_.list_tools()
                    names = sorted(t.name for t in tools.tools)
                    results = {}
                    results["context"] = await session_.call_tool(
                        "rsm_get_context",
                        {
                            "request": json.dumps(
                                {
                                    "schema_version": 1,
                                    "kind": "CURRENT",
                                    "task_id": task_id,
                                }
                            )
                        },
                    )
                    results["execute"] = await session_.call_tool(
                        "rsm_execute_change_request",
                        {
                            "request": json.dumps(
                                {
                                    "schema_version": 1,
                                    "operation": "ADD_ITEM",
                                    "task_id": task_id,
                                    "actor": "agent-stdio",
                                    "fields": {
                                        "task_id": task_id,
                                        "item_type": "FACT",
                                        "content": "stdio-exec-item",
                                    },
                                    "idempotency_key": key,
                                }
                            )
                        },
                    )
                    results["bad_args"] = await session_.call_tool(
                        "rsm_execute_change_request", {"request": 123}
                    )
                    results["verify"] = await session_.call_tool(
                        "rsm_verify_replay",
                        {
                            "request": json.dumps(
                                {
                                    "schema_version": 1,
                                    "task_id": task_id,
                                }
                            )
                        },
                    )
                    exe_env = json.loads(results["execute"].content[0].text)
                    item_id = exe_env["result"]["item_id"]
                    results["analyze"] = await session_.call_tool(
                        "rsm_analyze_item_graph",
                        {
                            "request": json.dumps(
                                {
                                    "schema_version": 1,
                                    "task_id": task_id,
                                    "item_id": item_id,
                                    "analysis": "DEPENDENCIES",
                                }
                            )
                        },
                    )
                    results["list_tasks"] = await session_.call_tool(
                        "rsm_list_tasks",
                        {"request": json.dumps({"schema_version": 1})},
                    )
                    results["submit"] = await session_.call_tool(
                        "rsm_submit_change_request",
                        {
                            "request": json.dumps(
                                {
                                    "schema_version": 1,
                                    "operation": "ADD_ITEM",
                                    "task_id": task_id,
                                    "actor": "agent-stdio",
                                    "fields": {
                                        "task_id": task_id,
                                        "item_type": "FACT",
                                        "content": "submit-only",
                                    },
                                }
                            )
                        },
                    )
                    return names, results

        return asyncio.run(session())

    def _run_resource_session(self, db_path: Path):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.REPO_ROOT)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "rsm.mcp_server", "--db", str(db_path)],
            env=env,
            cwd=str(db_path.parent),
        )

        async def session():
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session_:
                    await session_.initialize()
                    resources = await session_.list_resources()
                    templates = await session_.list_resource_templates()
                    contract = await session_.read_resource(
                        AnyUrl(REQUEST_CONTRACT_URI)
                    )
                    tools = await session_.list_tools()
                    return resources, templates, contract, tools

        return asyncio.run(session())

    def test_stdio_resource_discovery_and_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rsm.db"
            store = SQLiteStore(str(db_path))
            try:
                rsm = ReasoningStateManager(store, FixedClock())
                task = rsm.create_task(
                    idempotency_key="resource-task", title="resource"
                )
                task_id = task["task_id"]
                events_before = len(rsm.get_events(task_id=task_id))
                snapshot_before = rsm.get_snapshot(task_id=task_id)
                idempotency_before = store.connection.execute(
                    "SELECT COUNT(*) c FROM idempotency_records"
                ).fetchone()["c"]
            finally:
                store.close()

            resources, templates, contract, tools = (
                self._run_resource_session(db_path)
            )

            self.assertEqual(len(resources.resources), 1)
            resource = resources.resources[0]
            self.assertEqual(str(resource.uri), REQUEST_CONTRACT_URI)
            self.assertEqual(resource.mimeType, "text/markdown")
            self.assertEqual(templates.resourceTemplates, [])
            self.assertEqual(
                sorted(tool.name for tool in tools.tools),
                [
                    "rsm_analyze_coverage",
                    "rsm_analyze_coverage_completeness",
                    "rsm_analyze_dependency_validity",
                    "rsm_analyze_item_graph",
                    "rsm_create_task",
                    "rsm_execute_change_request",
                    "rsm_fork_task",
                    "rsm_get_context",
                    "rsm_list_tasks",
                    "rsm_submit_change_request",
                    "rsm_verify_replay",
                ],
            )

            self.assertEqual(len(contract.contents), 1)
            content = contract.contents[0]
            self.assertIsInstance(content, TextResourceContents)
            self.assertEqual(str(content.uri), REQUEST_CONTRACT_URI)
            self.assertEqual(content.mimeType, "text/markdown")
            self.assertEqual(
                content.text,
                REQUEST_CONTRACT_PATH.read_text(encoding="utf-8"),
            )

            store2 = SQLiteStore(str(db_path))
            try:
                rsm2 = ReasoningStateManager(store2, FixedClock())
                events_after = rsm2.get_events(task_id=task_id)
                snapshot_after = rsm2.get_snapshot(task_id=task_id)
                idempotency_after = store2.connection.execute(
                    "SELECT COUNT(*) c FROM idempotency_records"
                ).fetchone()["c"]
                self.assertEqual(len(events_after), events_before)
                self.assertEqual(
                    snapshot_after.task["last_event_seq"],
                    snapshot_before.task["last_event_seq"],
                )
                self.assertEqual(
                    len(snapshot_after.items), len(snapshot_before.items)
                )
                self.assertEqual(idempotency_after, idempotency_before)
                self.assertTrue(rsm2.verify_replay(task_id=task_id).consistent)
            finally:
                store2.close()

    def test_stdio_execute_full_path_with_independent_db_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rsm.db"
            store = SQLiteStore(str(db_path))
            try:
                rsm = ReasoningStateManager(store, FixedClock())
                task = rsm.create_task(
                    idempotency_key="stdio-task", title="stdio"
                )
                task_id = task["task_id"]
                events_before = len(rsm.get_events(task_id=task_id))
                snapshot_before = rsm.get_snapshot(task_id=task_id)
                items_before = len(snapshot_before.items)
            finally:
                store.close()

            names, results = self._run_session(
                db_path, task_id, "stdio-exec-key"
            )

            # T14: Tool-Inventar und bestehende Tools über stdio.
            self.assertEqual(
                names,
                [
                    "rsm_analyze_coverage",
                    "rsm_analyze_coverage_completeness",
                    "rsm_analyze_dependency_validity",
                    "rsm_analyze_item_graph",
                    "rsm_create_task",
                    "rsm_execute_change_request",
                    "rsm_fork_task",
                    "rsm_get_context",
                    "rsm_list_tasks",
                    "rsm_submit_change_request",
                    "rsm_verify_replay",
                ],
            )
            ctx = results["context"]
            self.assertFalse(ctx.isError)
            # dict-Return wird als JSON-Text-Content transportiert
            # (structuredContent ist für `-> dict` nicht gesetzt).
            self.assertIsNone(ctx.structuredContent)
            ctx_doc = json.loads(ctx.content[0].text)
            self.assertEqual(ctx_doc["task_id"], task_id)
            sub = results["submit"]
            self.assertFalse(sub.isError)
            self.assertTrue(json.loads(sub.content[0].text)["valid"])

            # T7: Transportfehler bleibt Framework-Fehler.
            bad = results["bad_args"]
            self.assertTrue(bad.isError)
            self.assertIsNone(bad.structuredContent)

            # Execute-Ergebnis: vollständiges Envelope, isError=False.
            exe = results["execute"]
            self.assertFalse(exe.isError)
            env = json.loads(exe.content[0].text)
            self.assertTrue(env["executed"])
            self.assertFalse(env["replayed"])
            self.assertIsNone(env["error"])
            self.assertEqual(env["operation"], "ADD_ITEM")
            self.assertEqual(env["idempotency_key"], "stdio-exec-key")

            # rsm_verify_replay über stdio: erfolgreich, gleicher Snapshot.
            ver = results["verify"]
            self.assertFalse(ver.isError)
            ver_doc = json.loads(ver.content[0].text)
            self.assertEqual(ver_doc["kind"], "REPLAY_VERIFICATION")
            self.assertIs(ver_doc["consistent"], True)
            self.assertEqual(ver_doc["task_id"], task_id)
            self.assertEqual(
                ver_doc["evaluated_at_sequence"],
                env["executed_at_sequence"],
            )

            # rsm_list_tasks über stdio: read-only Discovery-Listing.
            lst = results["list_tasks"]
            self.assertFalse(lst.isError)
            lst_doc = json.loads(lst.content[0].text)
            self.assertEqual(lst_doc["kind"], "TASK_LIST")
            self.assertEqual(lst_doc["count"], 1)
            self.assertEqual(lst_doc["tasks"][0]["task_id"], task_id)
            self.assertIs(lst_doc["has_more"], False)

            # rsm_analyze_item_graph über stdio: read-only Graph-Analyse.
            ana = results["analyze"]
            self.assertFalse(ana.isError)
            ana_doc = json.loads(ana.content[0].text)
            self.assertEqual(ana_doc["kind"], "ITEM_GRAPH_ANALYSIS")
            self.assertEqual(ana_doc["task_id"], task_id)
            self.assertEqual(ana_doc["analysis"], "DEPENDENCIES")
            self.assertEqual(
                ana_doc["evaluated_at_sequence"],
                env["executed_at_sequence"],
            )
            self.assertEqual(ana_doc["complete"], True)

            # Unabhängige Persistenzprüfung (neue Verbindung, gleicher File).
            store2 = SQLiteStore(str(db_path))
            try:
                rsm2 = ReasoningStateManager(store2, FixedClock())
                snap = rsm2.get_snapshot(task_id=task_id)
                events = rsm2.get_events(task_id=task_id)
                # Genau +1 Event: ADD_ITEM-Execute; Submit ist read-only.
                self.assertEqual(len(events), events_before + 1)
                self.assertEqual(len(snap.items), items_before + 1)
                item = [
                    i for i in snap.items
                    if i.get("content") == "stdio-exec-item"
                ]
                self.assertEqual(len(item), 1)
                # Submit-Dokument erzeugte keine Item-Mutation:
                submit_items = [
                    i for i in snap.items
                    if i.get("content") == "submit-only"
                ]
                self.assertEqual(len(submit_items), 0)

                replay = rsm2.verify_replay(task_id=task_id)
                self.assertTrue(replay.consistent)
                idem = store2.connection.execute(
                    "SELECT COUNT(*) c FROM idempotency_records "
                    "WHERE idempotency_key = ?",
                    ("stdio-exec-key",),
                ).fetchone()["c"]
                self.assertEqual(idem, 1)
            finally:
                store2.close()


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


class MCPServerStartFailureTests(unittest.TestCase):
    """Serverstart mit unbrauchbarem --db-Pfad: kontrollierter Abbruch
    mit klarer Fehlermeldung, ohne Traceback und ohne MCP-Server."""

    REPO_ROOT = Path(__file__).resolve().parent.parent

    def _run_server(self, db_arg: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "rsm.mcp_server", "--db", db_arg],
            cwd=self.REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _assert_clean_start_failure(self, proc: subprocess.CompletedProcess) -> None:
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("rsm-mcp", proc.stderr)
        self.assertIn("--db", proc.stderr)

    def test_missing_parent_directory_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "does-not-exist" / "state.db"
            proc = self._run_server(str(bad))
            self._assert_clean_start_failure(proc)

    def test_directory_as_db_path_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run_server(tmp)
            self._assert_clean_start_failure(proc)

    def test_non_sqlite_file_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "not-a-db.txt"
            bad.write_text("this is not a sqlite database", encoding="utf-8")
            proc = self._run_server(str(bad))
            self._assert_clean_start_failure(proc)


if __name__ == "__main__":
    unittest.main()
