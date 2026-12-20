class RSMError(Exception):
    """Base class for public RSM errors."""


class ValidationError(RSMError):
    pass


class NotFoundError(RSMError):
    pass


class TaskNotFound(NotFoundError):
    pass


class ItemNotFound(NotFoundError):
    pass


class EvidenceNotFound(NotFoundError):
    pass


class RelationshipNotFound(NotFoundError):
    pass


class InvalidTransition(RSMError):
    pass


class VersionConflict(RSMError):
    pass


class IdempotencyConflict(RSMError):
    pass


class CrossTaskReferenceError(RSMError):
    pass


class DuplicateRelation(RSMError):
    pass


class DuplicateRelationship(RSMError):
    pass


class InvalidRelationshipChange(RSMError):
    pass


class MissingEvidenceOrReason(RSMError):
    pass


class StorageBusy(RSMError):
    pass


class StorageError(RSMError):
    pass


class IntegrityViolation(RSMError):
    pass


class RuleEvaluationError(RSMError):
    """Ausführungsfehler einer externen Konfliktregel (Phase 6).

    Führt die registrierte ``rule_id``/``rule_version`` der fehlerhaften Regel.
    Die ursprüngliche Exception bleibt über ``raise ... from exc`` als Ursache
    erhalten; sie wird nicht verschluckt oder stillschweigend konvertiert.
    """

    def __init__(self, rule_id: str, rule_version: int) -> None:
        super().__init__(f"conflict rule {rule_id!r} v{rule_version} failed during evaluation")
        self.rule_id = rule_id
        self.rule_version = rule_version


class PolicyEvaluationError(RSMError):
    """Ausführungsfehler innerhalb der Policy-Auswertung (Phase 7.1).

    Trägt die vollständige Policy-/Rule-Identität des Fehlerorts. Die
    ursprüngliche Exception bleibt über ``raise ... from exc`` als Ursache
    erhalten; sie wird nicht verschluckt oder stillschweigend konvertiert.
    """

    def __init__(self, policy_id: str, policy_version: int, rule_id: str, rule_version: int) -> None:
        super().__init__(
            f"policy {policy_id!r} v{policy_version} rule {rule_id!r} v{rule_version} "
            "failed during evaluation"
        )
        self.policy_id = policy_id
        self.policy_version = policy_version
        self.rule_id = rule_id
        self.rule_version = rule_version


class SimulationError(RSMError):
    """Unerwarteter interner Fehler innerhalb der Simulationsverarbeitung
    (Phase 7.3, Master §13.1).

    Ausschließlich für Fehler in der Simulationslogik selbst reserviert —
    niemals für reguläre negative Simulationsergebnisse (die sind
    Report-Daten), niemals für ``ValidationError`` (Eingabevertrag) oder
    ``IntegrityViolation`` (Datenintegrität). Trägt optional den
    Change-Kontext; beide Felder sind ``None``, wenn der Fehler keinem
    einzelnen Change zuordenbar ist. Die Ursache bleibt über
    ``raise ... from exc`` erhalten.
    """

    def __init__(self, sequence: int | None, item_id: str | None) -> None:
        super().__init__(
            f"simulation failed internally (sequence={sequence}, item_id={item_id})"
        )
        self.sequence = sequence
        self.item_id = item_id


class StaleApprovalError(RSMError):
    """Approval-Snapshot-Wasserstand veraltet (Phase 7.4, Master §12.2
    Check 10, §13.1, D15).

    Ausschließlich für ``approval.snapshot_sequence !=
    task["last_event_seq"]`` des übergebenen Snapshots. Kein
    ``ValidationError``-Workaround, kein stiller Retry, keine
    Auto-Aktualisierung.
    """
