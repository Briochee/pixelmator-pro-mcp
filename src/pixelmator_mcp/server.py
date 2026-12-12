"""MCP tool registration and stdio server setup."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

from .models import ImageEdit, NormalizedPoint, UIActionKind

logger = logging.getLogger(__name__)

Dispatcher = Callable[..., dict[str, object]]


def _runtime_defaults() -> tuple[Dispatcher, Any, Any, Any]:
    """Load platform adapters only when a server is constructed."""
    from .filesystem import AppLock, InteractiveLeaseManager
    from .operations import configured_file_policy, dispatch_operation
    from .workflows import WorkflowRegistry, WorkflowRunner

    lock = AppLock()
    leases = InteractiveLeaseManager(lock, ttl_seconds=60)
    recipe_dir = os.environ.get("PIXELMATOR_MCP_RECIPE_DIR")
    registry = WorkflowRegistry(recipe_dir=Path(recipe_dir) if recipe_dir else None)
    runner = WorkflowRunner(registry, dispatch_operation, lock=lock, filesystem=configured_file_policy())
    return dispatch_operation, runner, lock, leases


def _exception_payload(exc: Exception) -> dict[str, object]:
    code = getattr(exc, "code", None) or "operation_failed"
    message = str(getattr(exc, "message", None) or exc)
    details = getattr(exc, "details", None)
    error: dict[str, object] = {"code": str(code), "message": message}
    if isinstance(details, Mapping) and details:
        error["details"] = dict(details)
    return error


def _tool_error(exc: Exception) -> CallToolResult:
    error = _exception_payload(exc)
    logger.info("Tool operation failed (%s): %s", error["code"], error["message"])
    images: list[ImageContent] = []
    structured = _sanitize_image_data({"error": error}, images)
    blocks: list[TextContent | ImageContent] = [TextContent(text=f"{error['code']}: {error['message']}")]
    blocks.extend(images)
    return CallToolResult(
        content=blocks,
        structured_content=structured,
        is_error=True,
    )


def _brief(value: Mapping[str, object]) -> str:
    description = value.get("description")
    if isinstance(description, str) and description:
        return description
    for key in ("summary", "message"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    return json.dumps(value, ensure_ascii=False, default=str)


def _image_block(value: object) -> ImageContent | None:
    if isinstance(value, str):
        encoded = value
    elif isinstance(value, Mapping):
        encoded = value.get("png_base64") or value.get("base64") or value.get("data")
    else:
        return None
    if not isinstance(encoded, str) or not encoded:
        return None
    if encoded.startswith("data:image/"):
        _, _, encoded = encoded.partition(",")
    try:
        base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None
    return ImageContent(data=encoded, mime_type="image/png")


def _sanitize_image_data(value: object, images: list[ImageContent], *, image_context: bool = False) -> object:
    if image_context and isinstance(value, str):
        image = _image_block(value)
        if image is not None:
            images.append(image)
        return None
    if isinstance(value, Mapping):
        cleaned: dict[str, object] = {}
        local_image_context = image_context or "png_base64" in value or "mime_type" in value or "mimeType" in value
        for key, child in value.items():
            if key == "image":
                sanitized = _sanitize_image_data(child, images, image_context=True)
                if sanitized is not None:
                    cleaned[str(key)] = sanitized
                continue
            if key == "png_base64" or (local_image_context and key in {"base64", "data"}):
                image = _image_block(child)
                if image is not None:
                    images.append(image)
                continue
            sanitized = _sanitize_image_data(child, images, image_context=False)
            cleaned[str(key)] = sanitized
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_image_data(item, images) for item in value]
    return value


def _tool_result(value: Mapping[str, object], *, image_keys: tuple[str, ...] = ()) -> CallToolResult:
    images: list[ImageContent] = []
    structured = _sanitize_image_data(value, images)
    if not isinstance(structured, Mapping):
        structured = {"result": structured}
    blocks: list[TextContent | ImageContent] = [TextContent(text=_brief(structured))]
    blocks.extend(images)
    return CallToolResult(content=blocks, structured_content=structured)


def _operation_error(dispatcher: Dispatcher, name: str, params: dict[str, object]) -> dict[str, object]:
    return dispatcher(name, params)


def create_server(
    *,
    dispatcher: Dispatcher | None = None,
    workflow_runner: Any | None = None,
    app_lock: Any | None = None,
    lease_manager: Any | None = None,
) -> MCPServer:
    """Build the MCP server, optionally injecting fake backends for tests."""
    if dispatcher is None or workflow_runner is None or app_lock is None or lease_manager is None:
        default_dispatcher, default_runner, default_lock, default_leases = _runtime_defaults()
        dispatcher = dispatcher or default_dispatcher
        workflow_runner = workflow_runner or default_runner
        app_lock = app_lock or default_lock
        lease_manager = lease_manager or default_leases

    owner = f"mcp-{os.getpid()}-{uuid.uuid4().hex}"
    server = MCPServer("Pixelmator Pro MCP", version="0.1.0")

    def call_operation(name: str, params: dict[str, object], *, locked: bool = True) -> dict[str, object]:
        if not locked or name == "app_status":
            return _operation_error(dispatcher, name, params)
        with app_lock.hold(timeout=0, owner=owner):
            return _operation_error(dispatcher, name, params)

    @server.tool(
        description="Report the selected standalone Pixelmator Pro installation, capabilities, GUI availability, and permission state.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def app_status() -> CallToolResult:
        try:
            return _tool_result(call_operation("app_status", {}, locked=False))
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Inspect a saved Pixelmator document. Text content is omitted unless explicitly requested.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def document_info(path: str, include_text: bool = False) -> CallToolResult:
        try:
            params: dict[str, object] = {"path": path, "include_text": include_text}
            from .models import DocumentInfoInput

            checked = DocumentInfoInput.model_validate(params)
            return _tool_result(call_operation("document_info", checked.model_dump()))
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Edit a private working copy, then export it to a new path. Supports ordered resize and named text replacement edits.",
        annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=False),
    )
    def process_image(
        input_path: str,
        edits: list[ImageEdit],
        output_path: str,
    ) -> CallToolResult:
        try:
            from .models import ProcessImageInput

            checked = ProcessImageInput.model_validate(
                {"input_path": input_path, "edits": edits, "output_path": output_path}
            )
            params = checked.model_dump(mode="json")
            return _tool_result(call_operation("process_image", params))
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Create a bounded PNG preview from a saved document or image. The image is returned as MCP image content.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def preview(path: str, max_dimension: int = 1024) -> CallToolResult:
        try:
            from .models import PreviewInput

            checked = PreviewInput.model_validate({"path": path, "max_dimension": max_dimension})
            return _tool_result(
                call_operation("preview", checked.model_dump()), image_keys=("image",)
            )
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="List locally installed JSON workflows and their parameter schemas.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def workflow_list() -> CallToolResult:
        try:
            result = workflow_runner.list_workflows()
            return _tool_result({"workflows": result, "summary": f"Found {len(result)} workflow(s)."})
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Validate a workflow and preview its resolved steps, required capabilities, and output collisions without editing files.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def workflow_validate(recipe_id: str, arguments: dict[str, object] | None = None) -> CallToolResult:
        try:
            from .models import WorkflowValidateInput

            checked = WorkflowValidateInput.model_validate(
                {"recipe_id": recipe_id, "arguments": arguments or {}}
            )
            return _tool_result(workflow_runner.validate_workflow(checked.recipe_id, checked.arguments))
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Start a previously validated workflow, or run parameter rows as a batch. A request key makes retries return the same run.",
        annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False),
    )
    def workflow_run(
        recipe_id: str,
        arguments: dict[str, object] | None = None,
        request_key: str | None = None,
        rows: list[dict[str, object]] | None = None,
    ) -> CallToolResult:
        try:
            from .models import WorkflowRunInput

            checked = WorkflowRunInput.model_validate(
                {"recipe_id": recipe_id, "arguments": arguments or {}, "request_key": request_key, "rows": rows}
            )
            if checked.rows is not None:
                result = workflow_runner.start_workflow_batch(
                    checked.recipe_id, checked.rows, request_key=checked.request_key
                )
            else:
                result = workflow_runner.start_workflow(
                    checked.recipe_id, checked.arguments, request_key=checked.request_key
                )
            return _tool_result(result)
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Read the current persisted state of a workflow run.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def run_status(run_id: str) -> CallToolResult:
        try:
            return _tool_result(workflow_runner.get_run(run_id))
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Request cancellation at the workflow's next documented safe boundary.",
        annotations=ToolAnnotations(destructive_hint=False, idempotent_hint=True),
    )
    def run_cancel(run_id: str) -> CallToolResult:
        try:
            return _tool_result(workflow_runner.cancel_run(run_id))
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Observe the selected Pixelmator window and a bounded Accessibility tree. Screen capture is opt-in.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def ui_observe(capture: bool = False, max_tree_nodes: int = 120) -> CallToolResult:
        acquired = False
        try:
            from .models import UIObserveInput

            checked = UIObserveInput.model_validate(
                {"capture": capture, "max_tree_nodes": max_tree_nodes}
            )
            lease_manager.acquire(owner, timeout=0)
            acquired = True
            with lease_manager.operation(owner):
                result = dispatcher("ui_observe", checked.model_dump())
            return _tool_result(result)
        except Exception as exc:
            if acquired:
                try:
                    lease_manager.release(owner)
                except Exception:
                    logger.exception("Could not release failed UI observation lease")
            return _tool_error(exc)

    @server.tool(
        description="Perform one guarded action against a fresh Pixelmator observation. Foreground UI input is explicit and may change the open document.",
        annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False),
    )
    def ui_act(
        observation_id: str,
        action: UIActionKind,
        element_id: str | None = None,
        value: str | None = None,
        menu_path: list[str] | None = None,
        point: NormalizedPoint | None = None,
        start: NormalizedPoint | None = None,
        end: NormalizedPoint | None = None,
        button: str = "left",
        expected: dict[str, object] | None = None,
    ) -> CallToolResult:
        try:
            from .models import UIActInput

            checked = UIActInput.model_validate(
                {
                    "observation_id": observation_id,
                    "action": action,
                    "element_id": element_id,
                    "value": value,
                    "menu_path": menu_path,
                    "point": point,
                    "start": start,
                    "end": end,
                    "button": button,
                    "expected": expected,
                }
            )
            lease_manager.require(owner)
            with lease_manager.operation(owner):
                result = dispatcher("ui_act", checked.model_dump(exclude_none=True))
            return _tool_result(result)
        except Exception as exc:
            return _tool_error(exc)

    @server.tool(
        description="Finish the current observe-and-act sequence and release the Pixelmator UI lease immediately.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
    )
    def ui_release() -> CallToolResult:
        try:
            lease_manager.release(owner)
            return _tool_result({"released": True, "summary": "Pixelmator UI lease released."})
        except Exception as exc:
            return _tool_error(exc)

    return server


def serve() -> None:
    """Run the configured server over stdio."""
    logging.basicConfig(
        level=os.environ.get("PIXELMATOR_MCP_LOG_LEVEL", "WARNING").upper(),
        format="%(levelname)s %(name)s: %(message)s",
        stream=__import__("sys").stderr,
    )
    create_server().run(transport="stdio")


if __name__ == "__main__":
    serve()
