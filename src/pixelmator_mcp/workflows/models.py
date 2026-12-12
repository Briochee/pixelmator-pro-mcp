"""Typed runtime data used by saved workflows."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class WorkflowError(RuntimeError):
    """Stable, user-facing workflow failure."""

    def __init__(self, code: str, message: str, *, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class IdempotencyConflict(WorkflowError):
    def __init__(self, request_key: str, existing_run_id: str):
        super().__init__(
            "idempotency_conflict",
            "The request key was already used with different workflow arguments",
            details={"request_key": request_key, "existing_run_id": existing_run_id},
        )


@dataclass(frozen=True, slots=True)
class Recipe:
    id: str
    schema_version: int
    parameters: dict[str, dict[str, Any]]
    steps: tuple[dict[str, Any], ...]
    input: dict[str, Any] | None = None
    target_document: str | None = None
    outputs: tuple[dict[str, Any], ...] = ()
    source: Path | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PlannedStep:
    index: int
    op: str
    params: dict[str, Any]
    step_id: str


@dataclass(frozen=True, slots=True)
class WorkflowPlan:
    recipe: Recipe
    arguments: dict[str, Any]
    source_path: Path | None
    steps: tuple[PlannedStep, ...]
    outputs: tuple[Path, ...]
    required_capabilities: tuple[str, ...]
    requires_ui: bool
    document_owner: str
    preview: dict[str, Any]


@dataclass(slots=True)
class RunContext:
    """Execution-scoped context passed to direct operation functions.

    File recipes own only their copied working document. UI recipes explicitly
    target the user's active document and never claim ownership of that open
    document. An operation must close only documents it opened itself.
    """

    run_id: str
    working_dir: Path
    source_path: Path | None
    working_path: Path | None
    output_path: Path | None
    destination_path: Path | None
    cancel_event: threading.Event
    step_index: int | None = None
    step_id: str | None = None
    document_owner: str = "workflow_private_copy"
    owner_id: str | None = None
    ui_identity: dict[str, object] | None = None
    ui_steps_total: int = 0

    @property
    def working_copy(self) -> Path | None:
        """Compatibility alias used by adapters that call it a working copy."""
        return self.working_path
