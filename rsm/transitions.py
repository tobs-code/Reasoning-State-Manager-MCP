from __future__ import annotations

from .errors import InvalidTransition
from .models import ItemStatus, ItemType


TRANSITIONS: dict[str, frozenset[tuple[str, str]]] = {
    ItemType.FACT: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.CONFIRMED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.CONFIRMED, ItemStatus.INVALIDATED),
    }),
    ItemType.HYPOTHESIS: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.CONFIRMED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.REJECTED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.CONFIRMED, ItemStatus.INVALIDATED),
    }),
    ItemType.DECISION: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.CONFIRMED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.CONFIRMED, ItemStatus.INVALIDATED),
        (ItemStatus.ACTIVE, ItemStatus.RESOLVED),
    }),
    ItemType.CONSTRAINT: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.CONFIRMED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.REJECTED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.CONFIRMED, ItemStatus.INVALIDATED),
    }),
    ItemType.OPEN: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.RESOLVED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.RESOLVED, ItemStatus.ACTIVE),
    }),
    ItemType.REQUIREMENT: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.CONFIRMED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.REJECTED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.CONFIRMED, ItemStatus.INVALIDATED),
    }),
    ItemType.VERIFICATION: frozenset({
        (ItemStatus.ACTIVE, ItemStatus.UNDER_REVIEW),
        (ItemStatus.UNDER_REVIEW, ItemStatus.CONFIRMED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.REJECTED),
        (ItemStatus.UNDER_REVIEW, ItemStatus.ACTIVE),
        (ItemStatus.CONFIRMED, ItemStatus.INVALIDATED),
    }),
}

FINAL_REQUIRING_SUPPORT = frozenset({
    ItemStatus.CONFIRMED,
    ItemStatus.REJECTED,
    ItemStatus.INVALIDATED,
    ItemStatus.RESOLVED,
})


def validate_transition(item_type: str, current: str, target: str) -> None:
    try:
        allowed = (current, target) in TRANSITIONS[item_type]
    except KeyError as exc:
        raise InvalidTransition(f"unknown item type: {item_type}") from exc
    if not allowed:
        raise InvalidTransition(f"transition {item_type}: {current} -> {target} is not allowed")
