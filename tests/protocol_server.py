"""Fake stdio server used by protocol integration tests."""

from __future__ import annotations

import base64
import json
import sys
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pixelmator_mcp.server import create_server


class FakeError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class FakeLock:
    @contextmanager
    def hold(self, timeout: float | None = None, owner: str | None = None):
        yield self


class FakeLeases:
    def __init__(self):
        self.owner: str | None = None

    def acquire(self, owner: str, timeout: float = 0):
        if self.owner not in (None, owner):
            raise FakeError("app_busy", "Another process owns the UI lease.")
        self.owner = owner

    def require(self, owner: str):
        if self.owner != owner:
            raise FakeError("stale_observation", "The UI lease is missing or expired.")

    @contextmanager
    def operation(self, owner: str):
        self.require(owner)
        yield

    def release(self, owner: str):
        self.require(owner)
        self.owner = None


class FakeWorkflowRunner:
    def list_workflows(self):
        return [{"id": "social-card", "schema_version": 1}]

    def validate_workflow(self, recipe_id: str, arguments: dict[str, object]):
        return {"valid": True, "recipe_id": recipe_id, "steps": [], "required_capabilities": []}

    def start_workflow(self, recipe_id: str, arguments: dict[str, object], request_key: str | None = None):
        return {"run_id": "run-fake", "status": "queued", "request_key": request_key}

    def get_run(self, run_id: str):
        return {"run_id": run_id, "status": "completed", "outputs": []}

    def cancel_run(self, run_id: str):
        return {"run_id": run_id, "status": "cancelled"}


def _fixture(name: str) -> str:
    return files("pixelmator_mcp.resources").joinpath("fixtures", name).read_text(encoding="utf-8").strip()


def dispatch(op: str, params: dict[str, object]) -> dict[str, object]:
    if op == "app_status":
        return {
            "target": {"path": "/Applications/Pixelmator Pro.app", "bundle_id": "com.pixelmatorteam.pixelmator.x", "version": "test"},
            "capabilities": {"document_info": True},
            "permissions": {"automation": "unknown", "accessibility": "unknown", "screen_recording": "unknown"},
        }
    if op == "document_info":
        if params.get("path") == "error":
            raise FakeError("wrong_edition", "The target is not the standalone app.", {"path": "error"})
        if params.get("path") == "image-error":
            raise FakeError(
                "outcome_unknown",
                "Pixelmator acted but the result could not be confirmed.",
                {"observation": {"image": {"png_base64": _fixture("protocol_preview.b64"), "width": 1, "height": 1}}},
            )
        return json.loads(_fixture("protocol_document.json"))
    if op == "process_image":
        return {"output": {"path": params["output_path"], "format": "png", "width": 1200, "height": 675}}
    if op == "preview":
        return {"image": _fixture("protocol_preview.b64"), "width": 1, "height": 1, "description": "Fixture document preview."}
    if op == "ui_observe":
        result: dict[str, object] = {"observation_id": "observation-fake", "target": {"pid": 10}, "window": {"id": 3}, "ax_tree": []}
        if params.get("capture"):
            result["image"] = {"png_base64": _fixture("protocol_preview.b64"), "width": 1, "height": 1}
        return result
    if op == "ui_act":
        return {
            "action": params["action"],
            "verified": True,
            "observation_id": "observation-next",
            "observation": {
                "observation_id": "observation-next",
                "image": {"png_base64": _fixture("protocol_preview.b64"), "width": 1, "height": 1},
            },
        }
    raise FakeError("unsupported_operation", f"Unknown operation {op}.")


def main() -> None:
    create_server(
        dispatcher=dispatch,
        workflow_runner=FakeWorkflowRunner(),
        app_lock=FakeLock(),
        lease_manager=FakeLeases(),
    ).run(transport="stdio")


if __name__ == "__main__":
    main()
