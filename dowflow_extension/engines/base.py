"""Shared engine contracts and errors."""

from __future__ import annotations


class EngineError(RuntimeError):
    """An engine could not provide a usable result."""

    def __init__(self, message: str, *, kind: str = "error", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status

    def as_dict(self) -> dict[str, object]:
        return {"message": str(self), "kind": self.kind, "status": self.status}
