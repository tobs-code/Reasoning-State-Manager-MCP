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
