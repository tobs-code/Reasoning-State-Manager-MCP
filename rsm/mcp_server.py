"""Phase 8 — optionaler MCP-Referenzadapter (docs/rsm-phase-8-draft.md §11.3).

Reine Transport- und Übersetzungsschicht: leitet MCP-Argumente unverändert an
genau eine AgentGateway-Methode weiter und reicht das Ergebnis serialisiert
zurück. Keine Fachlogik, keine Storage-Zugriffe, keine Zustandsänderungen.

Sicherheitsgrenze: stdio ist der einzige implementierte Transport. Er
reduziert die Netzwerkangriffsfläche, ersetzt aber weder Authentifizierung
noch Autorisierung. Ein lokaler MCP-Client kann weiterhin fehlerhafte und
ressourcenintensive Anfragen senden; die verbindlichen Schutzmechanismen sind
ausschließlich die AgentGateway-Validierung und die ContextLimits.
"""

from __future__ import annotations

import argparse
import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rsm.agent import ContextLimits
    from rsm.core import ReasoningStateManager


def build_server(
    manager: "ReasoningStateManager",
    *,
    limits: "ContextLimits | None" = None,
) -> Any:
    """Erzeugt den MCP-Server mit genau drei RSM-Tools.

    Args:
        manager: ReasoningStateManager für den AgentGateway.
        limits: Optionale ContextLimits für den AgentGateway.

    Returns:
        Konfigurierter FastMCP-Server.

    Raises:
        RuntimeError: Wenn das optionale MCP-SDK nicht installiert ist.
    """
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "Das optionale MCP-SDK ist nicht installiert. "
            "Installation: pip install -r requirements-mcp.txt"
        ) from exc

    from rsm.agent import AgentGateway

    gateway = AgentGateway(manager, limits=limits)
    server = FastMCP("rsm")

    @server.tool()
    def rsm_get_context(request: str) -> dict:
        """Stellt einen strukturierten RSM-Kontext für eine Task bereit.

        `request` ist ein JSON-serialisiertes ContextRequest-Dokument (Pfad A:
        Duplikat-Keys, NaN/Infinity und nicht-objektive Roots werden abgelehnt).
        Die Antwort ist das Gateway-Kontextdokument oder ein strukturiertes
        RequestError-Dokument. Ein erfolgreicher Aufruf ist read-only.
        """
        return gateway.get_context(request)

    @server.tool()
    def rsm_submit_change_request(request: str) -> dict:
        """Reicht eine strukturierte Änderungsanfrage an den RSM ein.

        `request` ist ein JSON-serialisiertes ChangeRequest-Dokument (Pfad A).
        Die Antwort ist der Gateway-Validierungsbericht (inkl. Check-Matrix)
        oder ein strukturiertes RequestError-Dokument. `valid=true` bedeutet
        nur fachliche Validierung — keine ausgeführte Zustandsänderung.
        """
        return gateway.submit_change_request(request)

    @server.tool()
    def rsm_execute_change_request(request: str) -> dict:
        """Führt einen strukturierten Change Request autoritativ aus.

        `request` ist ein JSON-serialisiertes ChangeRequest-Dokument (Pfad A:
        Duplikat-Keys, NaN/Infinity und nicht-objektive Roots werden abgelehnt).
        Die Antwort ist das Gateway-Execute-Envelope: `executed`/`replayed`,
        `result`, `validation` und `error`. Fachliche Ablehnungen
        (VALIDATION_ERROR, STALE_CONTEXT, IDEMPOTENCY_CONFLICT u. a.) sind
        Daten im Envelope, keine Transportfehler. Ein Aufruf kann eine
        persistente Zustandsänderung auslösen.
        """
        return gateway.execute_change_request(request)

    return server


def main(argv: list[str] | None = None) -> int:
    """Startet den MCP-Server über stdio.

    Args:
        argv: Optionale Argumentliste (Standard: sys.argv).

    Returns:
        Exit-Code des Prozesses.
    """
    parser = argparse.ArgumentParser(
        prog="rsm-mcp",
        description="RSM MCP-Server (stdio). Exponiert genau drei Tools: "
        "rsm_get_context, rsm_submit_change_request und "
        "rsm_execute_change_request.",
    )
    parser.add_argument(
        "--db",
        required=True,
        help="Pfad zur SQLite-Datenbank des Reasoning State Manager",
    )
    args = parser.parse_args(argv)

    from rsm.clock import SystemClock
    from rsm.core import ReasoningStateManager
    from rsm.storage import SQLiteStore

    with SQLiteStore(args.db) as store:
        manager = ReasoningStateManager(store, SystemClock())
        server = build_server(manager)
        asyncio.run(server.run_stdio_async())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
