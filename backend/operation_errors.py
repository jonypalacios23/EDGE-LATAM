from __future__ import annotations

import uuid
from typing import Dict, Optional


class OperationalError(RuntimeError):
    """Sanitized dependency error safe to return to cron callers and logs."""

    def __init__(
        self,
        dependency: str,
        code: str,
        message: str,
        status_code: int = 503,
        retryable: bool = False,
        provider_status: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.dependency = dependency
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.provider_status = provider_status

    def as_dict(self, correlation_id: str) -> Dict[str, object]:
        return {
            "code": self.code,
            "dependency": self.dependency,
            "retryable": self.retryable,
            "provider_status": self.provider_status,
            "correlation_id": correlation_id,
        }


class SnapshotIntegrityConflict(OperationalError):
    """An existing immutable snapshot ID points to different evidence."""

    def __init__(self, snapshot_id: str) -> None:
        super().__init__(
            "snapshot_integrity",
            "SNAPSHOT_ID_CONTENT_CONFLICT",
            "Un snapshot existente tiene contenido inmutable distinto",
            status_code=409,
            retryable=False,
        )
        self.snapshot_id = snapshot_id


def correlation_id() -> str:
    return uuid.uuid4().hex
