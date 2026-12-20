"""Phase 9.0 Performance-Baseline — Orchestrator.

Ausführung::

    python -m benchmarks.run [--scenarios klein,mittel,gross] [--reps 30]

Erzeugt/liest Datensätze unter ``temp/bench/data/`` (gitignored) und
schreibt maschinenlesbare Ergebnisse nach
``temp/bench/results/<ts>.json`` (gitignored). Misst ausschließlich —
keine Produktionsänderungen.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from benchmarks import datasets, measure
from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway, ContextLimits
from rsm.canonical import canonical_json

_RESULTS_DIR = REPO_ROOT / "temp" / "bench" / "results"


def _open(db_path: Path):
    store = SQLiteStore(str(db_path))
    return store, ReasoningStateManager(store)


def _persistent_state(rsm, store, task_id):
    return {
        "events": rsm.get_events(task_id=task_id),
        "snapshot": rsm.get_snapshot(task_id),
        "watermark": rsm.get_snapshot(task_id).task["last_event_seq"],
        "idempotency": store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0],
    }


def _bench_core(db_path: Path, task_id: str, as_of: int, reps: int, cold_reps: int):
    """A: reconstruct_*, B: get_snapshot — warm (gleicher Manager) + optional cold."""
    store, rsm = _open(db_path)
    out = {}

    variants = {
        "reconstruct_current": lambda: rsm.reconstruct_context(task_id=task_id),
        "reconstruct_current_with_history": lambda: rsm.reconstruct_context(
            task_id=task_id, include_events=True
        ),
        "reconstruct_historical": lambda: rsm.reconstruct_historical_context(
            task_id=task_id, as_of_sequence=as_of
        ),
        "get_snapshot": lambda: rsm.get_snapshot(task_id),
    }
    for name, fn in variants.items():
        warm, _ = measure.time_reps(fn, warmup=3, reps=reps)
        # Cold (optional): neue Store-Verbindung + Manager, genau ein Aufruf.
        cold = None
        if cold_reps > 0:
            cold_samples = []
            for _ in range(cold_reps):
                s2, r2 = _open(db_path)
                t0 = time.perf_counter()
                if name == "reconstruct_current":
                    r2.reconstruct_context(task_id=task_id)
                elif name == "reconstruct_current_with_history":
                    r2.reconstruct_context(task_id=task_id, include_events=True)
                elif name == "reconstruct_historical":
                    r2.reconstruct_historical_context(task_id=task_id, as_of_sequence=as_of)
                else:
                    r2.get_snapshot(task_id)
                cold_samples.append((time.perf_counter() - t0) * 1000.0)
                s2.close()
            cold = measure.summarize(cold_samples)
        mem = measure.peak_memory_bytes(fn, reps=3)
        out[name] = {
            "warm": warm,
            "cold_new_connection": cold,
            "peak_traced_bytes": mem,
        }
    store.close()
    return out


def _bench_gateway(db_path: Path, task_id: str, reps: int, cold_reps: int, limits=None):
    """C: AgentGateway.get_context — voll + Serialisierungs-Teilkosten."""
    store, rsm = _open(db_path)
    gw = AgentGateway(rsm, limits=limits)
    request = {"schema_version": 1, "kind": "CURRENT", "task_id": task_id}
    request_json = json.dumps(request)

    def call():
        return gw.get_context(request_json)

    warm, samples = measure.time_reps(call, warmup=3, reps=reps)

    # Serialisierung als Teilkosten-Näherung: canonical_json des Ergebnisdokuments.
    result = call()
    ser_samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        canonical_json(result)
        ser_samples.append((time.perf_counter() - t0) * 1000.0)
    serialization = measure.summarize(ser_samples)

    is_error = isinstance(result, dict) and "error" in result
    doc_bytes = len(canonical_json(result).encode("utf-8")) if not is_error else None

    cold = None
    cold_flags = []
    if cold_reps > 0:
        cold_samples = []
        for _ in range(cold_reps):
            s2, r2 = _open(db_path)
            gw2 = AgentGateway(r2, limits=limits)
            t0 = time.perf_counter()
            res = gw2.get_context(request_json)
            cold_samples.append((time.perf_counter() - t0) * 1000.0)
            cold_flags.append(isinstance(res, dict) and "error" in res)
            s2.close()
        cold = measure.summarize(cold_samples)

    mem = measure.peak_memory_bytes(call, reps=3)
    store.close()
    return {
        "warm": warm,
        "cold_new_connection": cold,
        "cold_error_results": sum(cold_flags) if cold_reps > 0 else None,
        "serialization_canonical_json": serialization,
        "result_is_error": is_error,
        "result_doc_bytes": doc_bytes,
        "peak_traced_bytes": mem,
        "limits": "default" if limits is None else "extended",
    }


# Wrapper für MCP-Messung mit reduziertem Server-Logging (keine
# Produktionsänderung): setzt den "mcp"-Logger vor dem Modulstart auf
# WARNING; configure_logging(INFO) setzt nur den Root-Level und unterdrückt
# die bereits gesetzte Child-Level nicht.
_MCP_WARN_WRAPPER = (
    "import sys, logging, runpy; "
    "logging.getLogger('mcp').setLevel(logging.WARNING); "
    "sys.argv=['rsm-mcp','--db',sys.argv[1]]; "
    "runpy.run_module('rsm.mcp_server', run_name='__main__')"
)


async def _bench_mcp(db_path: Path, task_id: str, reps: int, log_level: str = "default"):
    """D: echte stdio-Session; E2E-Walltime pro tools/call.

    ``log_level='warning'`` spawn den Server über einen -c-Wrapper, der den
    mcp-Logger vor Modulstart auf WARNING setzt (Servercode unverändert).
    """
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    if log_level == "warning":
        command_args = ["-c", _MCP_WARN_WRAPPER, str(db_path)]
    else:
        command_args = ["-m", "rsm.mcp_server", "--db", str(db_path)]
    params = StdioServerParameters(
        command=sys.executable,
        args=command_args,
        cwd=str(REPO_ROOT),
    )
    request_json = json.dumps({"schema_version": 1, "kind": "CURRENT", "task_id": task_id})
    samples = []
    cold_ms = None
    errors = 0
    parsed_ok = 0

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            # Cold: erster Call der Session
            t0 = time.perf_counter()
            r = await session.call_tool("rsm_get_context", {"request": request_json})
            cold_ms = (time.perf_counter() - t0) * 1000.0
            for _ in range(3):  # warmup
                await session.call_tool("rsm_get_context", {"request": request_json})
            for _ in range(reps):
                t0 = time.perf_counter()
                res = await session.call_tool(
                    "rsm_get_context", {"request": request_json}
                )
                samples.append((time.perf_counter() - t0) * 1000.0)
                if res.isError:
                    errors += 1
                else:
                    try:
                        doc = json.loads(res.content[0].text)
                        if "error" not in doc:
                            parsed_ok += 1
                    except Exception:
                        pass
    return {
        "log_level": log_level,
        "cold_first_call_ms": round(cold_ms, 3),
        "warm": measure.summarize(samples),
        "tool_isError_count": errors,
        "successful_documents": parsed_ok,
    }


def run_scenario(name: str, reps: int, cold_reps: int, data_dir: Path | None) -> dict:
    print(f"=== Szenario '{name}' ===", flush=True)
    t_fixture = time.perf_counter()
    cached = datasets.dataset_exists(name, data_dir)
    manifest = datasets.build_dataset(name, data_dir, progress=True)
    fixture_seconds = time.perf_counter() - t_fixture
    db_path = Path(manifest["db_path"])
    task_id = manifest["task_id"]
    as_of = manifest["event_watermark"]

    store, rsm = _open(db_path)
    before = _persistent_state(rsm, store, task_id)
    replay_before = rsm.verify_replay(task_id)
    rss_before = measure.rss_bytes()
    store.close()

    result = {
        "scenario": name,
        "manifest": manifest,
        "fixture": {
            "cached": cached,
            "seconds": round(fixture_seconds, 3),
        },
        "environment": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "cold_definition": (
                "neue SQLiteStore-Verbindung + ReasoningStateManager pro Rep, "
                "ein Aufruf; OS-Dateicache nicht kontrollierbar (kein echter "
                "Cold-Cache-Test)"
            ),
            "warm_definition": "wiederholte Aufrufe auf demselben Manager/Store",
        },
    }

    print("  A/B: reconstruct + snapshot ...", flush=True)
    result["core"] = _bench_core(db_path, task_id, as_of, reps, cold_reps)

    print("  C: AgentGateway.get_context ...", flush=True)
    result["gateway"] = _bench_gateway(db_path, task_id, reps, cold_reps)
    # Erweitertes Limit nur für Hotspot-Analyse, falls Default-Limit greift.
    if result["gateway"]["result_is_error"]:
        ext = ContextLimits(
            max_items=100_000,
            max_evidence=100_000,
            max_item_evidence_links=200_000,
            max_relationships=100_000,
            max_history_events=1_000_000,
            max_context_document_bytes=268_435_456,
            max_request_bytes=1_048_576,
        )
        print("  C2: Gateway mit erweiterten Limits (Hotspot-Analyse) ...", flush=True)
        result["gateway_extended_limits"] = _bench_gateway(
            db_path, task_id, reps, cold_reps, limits=ext
        )

    print("  D: MCP stdio E2E (Default-Logging) ...", flush=True)
    result["mcp_stdio"] = {
        "default_logging": asyncio.run(_bench_mcp(db_path, task_id, reps))
    }
    print("  D2: MCP stdio E2E (Logging WARNING) ...", flush=True)
    result["mcp_stdio"]["warning_logging"] = asyncio.run(
        _bench_mcp(db_path, task_id, reps, log_level="warning")
    )

    store, rsm = _open(db_path)
    after = _persistent_state(rsm, store, task_id)
    replay_after = rsm.verify_replay(task_id)
    rss_after = measure.rss_bytes()
    store.close()

    unchanged = (
        before["events"] == after["events"]
        and before["snapshot"] == after["snapshot"]
        and before["watermark"] == after["watermark"]
        and before["idempotency"] == after["idempotency"]
    )
    result["correctness"] = {
        "persistent_state_unchanged": unchanged,
        "replay_consistent_before": replay_before.consistent,
        "replay_consistent_after": replay_after.consistent,
        "replay_event_count": replay_after.event_count,
        "rss_before_bytes": rss_before,
        "rss_after_bytes": rss_after,
        "rss_delta_bytes": rss_after - rss_before,
    }
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    return result


def _fmt(stats: dict | None) -> str:
    if not stats:
        return "–"
    return (
        f"{stats['median_ms']:.2f} / {stats['min_ms']:.2f} / {stats['max_ms']:.2f}"
    )


def _write_markdown(path: Path, payload: dict) -> None:
    """Erzeugt einen lesbaren Markdown-Bericht aus den JSON-Ergebnissen."""
    lines = [
        "# RSM Phase 9.0 – Performance Baseline",
        "",
        f"- Erstellt: {payload['generated_at']}",
        f"- Messwiederholungen: {payload['reps']} (Warm-up: 3)",
        "- Cold Runs: weggelassen (OS-Dateicache nicht kontrollierbar)",
        "",
    ]
    for r in payload["results"]:
        m = r["manifest"]
        c = m["counts"]
        lines += [
            f"## Szenario `{r['scenario']}`",
            "",
            f"- Items: {c['items']}, Evidence: {c['evidence']}, "
            f"Links: {c['item_evidence_links']}, Relationships: {c['relationships']}",
            f"- Events/Watermark: {c['events']}, Idempotency: {c['idempotency_records']}",
            f"- DB-Größe: {m['db_size_bytes']:,} Bytes",
            f"- Fixture: {'cached' if r['fixture']['cached'] else 'neu erstellt'} "
            f"({r['fixture']['seconds']:.2f} s)",
            "",
            "| Messpunkt | Warm median/min/max (ms) | Peak traced (MB) |",
            "|---|---|---|",
        ]
        for key, label in (
            ("reconstruct_current", "reconstruct_context"),
            ("reconstruct_current_with_history", "reconstruct_context+history"),
            ("reconstruct_historical", "reconstruct_historical_context"),
            ("get_snapshot", "get_snapshot"),
        ):
            v = r["core"][key]
            mem_mb = v["peak_traced_bytes"]["median_bytes"] / 1e6
            lines.append(f"| {label} | {_fmt(v['warm'])} | {mem_mb:.1f} |")
        g = r["gateway"]
        lines.append(
            f"| AgentGateway.get_context | {_fmt(g['warm'])} | "
            f"{g['peak_traced_bytes']['median_bytes'] / 1e6:.1f} |"
        )
        lines.append(
            f"| └ canonical_json(result) | "
            f"{_fmt(g['serialization_canonical_json'])} | – |"
        )
        lines += [
            f"| Context-Dokument | {g['result_doc_bytes']:,} Bytes | – |",
            "",
            "| MCP-Variante | E2E median/min/max (ms) | Fehler |",
            "|---|---|---|",
        ]
        for variant in ("default_logging", "warning_logging"):
            mcp = r["mcp_stdio"].get(variant)
            if not mcp:
                continue
            lines.append(
                f"| rsm_get_context ({variant}) | {_fmt(mcp['warm'])} | "
                f"{mcp['tool_isError_count']} |"
            )
        corr = r["correctness"]
        lines += [
            "",
            f"- Korrektheit: state_unchanged={corr['persistent_state_unchanged']}, "
            f"replay_consistent={corr['replay_consistent_after']}, "
            f"RSS-Delta={corr['rss_delta_bytes'] / 1e6:.1f} MB",
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(prog="benchmarks.run")
    parser.add_argument(
        "--scenarios",
        default="klein,mittel,gross",
        help="Kommagetrennte Szenarien",
    )
    parser.add_argument("--reps", type=int, default=10)
    parser.add_argument("--cold-reps", type=int, default=0)
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Verzeichnis für DBs (Default: temp/bench/data)",
    )
    parser.add_argument(
        "--out-dir",
        default=str(_RESULTS_DIR),
        help="Ergebnisverzeichnis (Default: temp/bench/results)",
    )
    args = parser.parse_args()

    names = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    unknown = [n for n in names if n not in datasets.SCENARIOS]
    if unknown:
        print(f"Unbekannte Szenarien: {unknown}. Verfügbar: {list(datasets.SCENARIOS)}")
        return 2

    data_dir = (
        Path(args.data_dir)
        if args.data_dir
        else datasets.DEFAULT_DATA_DIR
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    all_results = []
    for name in names:
        all_results.append(
            run_scenario(name, args.reps, args.cold_reps, data_dir)
        )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"baseline_{stamp}.json"
    md_path = out_dir / f"baseline_{stamp}.md"
    payload = {
        "benchmark": "rsm-phase-9.0-baseline",
        "generated_at": stamp,
        "reps": args.reps,
        "cold_reps": args.cold_reps,
        "results": all_results,
    }
    out_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    _write_markdown(md_path, payload)
    print(f"\nErgebnisse geschrieben: {out_path}")
    print(f"Bericht: {md_path}")
    for r in all_results:
        c = r["correctness"]
        print(
            f"  {r['scenario']}: state_unchanged={c['persistent_state_unchanged']} "
            f"replay={c['replay_consistent_after']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
