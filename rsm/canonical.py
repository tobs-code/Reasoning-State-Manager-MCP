"""Canonical JSON serialization and deterministic request hashing.

Shared, dependency-free utility: used by the core (idempotency records,
replay comparison, event payloads) and by the Phase-7 policy engine
(``report_id``). Importing this module must not pull in storage, SQLite
or any other persistent component.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, UTF-8 text."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_hash(value: Any) -> str:
    """SHA-256 hex digest over the UTF-8 canonical JSON representation."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
