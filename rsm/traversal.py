"""Internal deterministic BFS traversal for Phase-5 graph analyses.

Pure and SQLite-independent: callers supply the start item and an adjacency
mapping of ``item_id -> ((neighbor_item_id, relationship_id), ...)`` that is
already restricted to the active, analysis-relevant edges.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NamedTuple


class TraversalEntry(NamedTuple):
    item_id: str
    distance: int
    path_item_ids: tuple[str, ...]
    path_relationship_ids: tuple[str, ...]


def traverse(
    start_item_id: str,
    adjacency: Mapping[str, Sequence[tuple[str, str]]],
    *,
    max_depth: int | None = None,
    max_nodes: int | None = None,
) -> tuple[tuple[TraversalEntry, ...], bool]:
    """Level-synchronous BFS with per-level canonicalization.

    Returns the confirmed entries in result order and the ``complete`` flag.
    ``max_nodes`` counts the start item as a confirmed node.
    """
    entries, complete, _reasons = traverse_detailed(
        start_item_id, adjacency, max_depth=max_depth, max_nodes=max_nodes
    )
    return entries, complete


def traverse_detailed(
    start_item_id: str,
    adjacency: Mapping[str, Sequence[tuple[str, str]]],
    *,
    max_depth: int | None = None,
    max_nodes: int | None = None,
) -> tuple[tuple[TraversalEntry, ...], bool, tuple[str, ...]]:
    """Wie ``traverse``, liefert zusätzlich die kanonischen Truncation-Gründe.

    Rückgabe: ``(entries, complete, incomplete_reasons)`` mit
    ``incomplete_reasons`` als sortiertes, dedupliziertes Tupel über
    ``{"max_depth", "max_nodes"}`` — leer genau dann, wenn ``complete``
    wahr ist. ``"max_nodes"`` steht für mindestens einen durch die
    Knotenkapazität verworfenen Kandidaten; ``"max_depth"`` für einen am
    Tiefenlimit stehen gebliebenen expandierbaren Knoten mit noch
    unbestätigten Nachbarn.
    """
    confirmed: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
        start_item_id: ((start_item_id,), ()),
    }
    expanded: set[str] = set()
    entries: list[TraversalEntry] = []
    frontier = [start_item_id]
    depth = 0
    excluded = False

    while frontier and (max_depth is None or depth < max_depth):
        candidates: dict[str, list[tuple[tuple[str, ...], tuple[str, ...]]]] = {}
        for node in frontier:
            expanded.add(node)
            parent_items, parent_rels = confirmed[node]
            for neighbor, relationship_id in adjacency.get(node, ()):
                if neighbor in confirmed:
                    continue
                candidates.setdefault(neighbor, []).append(
                    (parent_items + (neighbor,), parent_rels + (relationship_id,))
                )

        stage: list[tuple[int, str, tuple[str, ...], tuple[str, ...]]] = []
        for target, paths in candidates.items():
            best_items, best_rels = min(paths, key=lambda path: (path[0], path[1]))
            stage.append((depth + 1, target, best_items, best_rels))
        stage.sort(key=lambda item: (item[0], item[2], item[3], item[1]))

        capacity = None if max_nodes is None else max_nodes - len(confirmed)
        next_frontier: list[str] = []
        for distance, target, path_items, path_rels in stage:
            if capacity is not None and capacity <= 0:
                excluded = True
                continue
            confirmed[target] = (path_items, path_rels)
            entries.append(TraversalEntry(target, distance, path_items, path_rels))
            next_frontier.append(target)
            if capacity is not None:
                capacity -= 1

        frontier = next_frontier
        depth += 1

    depth_cut = False
    for node in confirmed:
        if node in expanded:
            continue
        for neighbor, _relationship_id in adjacency.get(node, ()):
            if neighbor not in confirmed:
                depth_cut = True
                break
        if depth_cut:
            break

    complete = not excluded and not depth_cut
    reasons = tuple(
        reason
        for reason, truncated in (("max_depth", depth_cut), ("max_nodes", excluded))
        if truncated
    )

    entries.sort(key=lambda entry: (entry.distance, entry.item_id, entry.path_item_ids, entry.path_relationship_ids))
    return tuple(entries), complete, reasons
