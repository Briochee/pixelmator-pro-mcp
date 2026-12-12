"""Reproducible macOS-only fixture and native adapter smoke check.

Run with ``python -m pixelmator_mcp.macos.smoke --fixture /path/to/fixture.pxd``.
The command edits a private copy, publishes a new PNG without overwriting, and
checks the original package hash, final canvas size, and text layer.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from pixelmator_mcp.filesystem import FilePolicy, PathPolicyError, atomic_publish, sha256_file, sha256_path
from pixelmator_mcp.operations import OperationError, dispatch_operation
from pixelmator_mcp.target import AppTarget, TargetResolutionError, resolve_app
from pixelmator_mcp.workflows.models import RunContext


_HEADLINE = "Native adapter smoke check"
_LAYER_PATH = ["Card", "Headline"]


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create or verify a Pixelmator Pro native adapter fixture.")
    parser.add_argument("--fixture", type=Path, help="Path to a .pxd fixture. Used as output with --create-fixture.")
    parser.add_argument("--create-fixture", action="store_true", help="Create the nested Card/Headline .pxd fixture before testing.")
    parser.add_argument("--output", type=Path, help="New PNG destination (default: a unique sibling of the fixture).")
    parser.add_argument("--app-path", help="Pin the standalone Pixelmator Pro .app bundle; defaults to PIXELMATOR_PRO_APP_PATH or discovery.")
    parser.add_argument("--ui-menu", action="store_true", help="Also verify File > Export for Web… on the currently frontmost Pixelmator document.")
    parser.add_argument("--ui-menu-only", action="store_true", help="Run only the File > Export for Web… menu check on the currently frontmost document.")
    parser.add_argument("--capture-window", action="store_true", help="Include a bounded ScreenCaptureKit window image in the UI smoke check.")
    return parser.parse_args(argv)


def _target_or_error(app_path: str | None) -> AppTarget:
    try:
        return resolve_app(app_path)
    except TargetResolutionError as exc:
        raise OperationError(exc.code, exc.message, exc.details) from exc


def _strip_image_payloads(value: object) -> object:
    if isinstance(value, dict):
        cleaned: dict[str, object] = {}
        for key, item in value.items():
            if key in {"png_base64", "base64"}:
                cleaned["image_payload_omitted"] = True
            elif key == "data" and value.get("mime_type") == "image/png":
                cleaned["image_payload_omitted"] = True
            else:
                cleaned[str(key)] = _strip_image_payloads(item)
        return cleaned
    if isinstance(value, list):
        return [_strip_image_payloads(item) for item in value]
    return value


def _ensure_new_path(policy: FilePolicy, path: Path, *, inputs: tuple[Path, ...] = ()) -> Path:
    try:
        return policy.resolve_output(path, inputs=inputs, must_be_new=True)
    except PathPolicyError as exc:
        raise OperationError(exc.code, exc.message, exc.details) from exc


def _create_fixture(target: AppTarget, policy: FilePolicy, path: Path) -> Path:
    fixture = _ensure_new_path(policy, path)
    if fixture.suffix.casefold() != ".pxd":
        raise OperationError("invalid_fixture_path", "The fixture must use a .pxd extension.", {"path": str(fixture)})
    try:
        from pixelmator_mcp.macos.applescript import run_script

        run_script(target, "create_fixture.applescript", [str(target.path), str(fixture)], timeout=90, mutating=True)
    except Exception as exc:
        code = getattr(exc, "code", "native_operation_failed")
        message = getattr(exc, "message", str(exc))
        details = getattr(exc, "details", {})
        raise OperationError(code, message, details if isinstance(details, dict) else {}) from exc
    if not fixture.exists():
        raise OperationError("fixture_missing", "Pixelmator Pro reported fixture creation, but the .pxd package was not created.", {"path": str(fixture)})
    return fixture


def _document_smoke(target: AppTarget, fixture: Path, output: Path | None) -> dict[str, object]:
    policy = FilePolicy()
    source = policy.resolve_input(fixture)
    if source.suffix.casefold() != ".pxd":
        raise OperationError("invalid_fixture_path", "The smoke fixture must be a .pxd document.", {"path": str(source)})
    output_path = output or source.with_name(f"{source.stem}.smoke-{uuid.uuid4().hex[:8]}.png")
    destination = _ensure_new_path(policy, output_path, inputs=(source,))
    original_hash = sha256_path(source)
    run_id = uuid.uuid4().hex

    with tempfile.TemporaryDirectory(prefix="pixelmator-native-smoke-") as temporary:
        working_dir = Path(temporary) / "working"
        working = FilePolicy.create_working_copy(source, working_dir)
        context = RunContext(
            run_id=run_id,
            working_dir=working_dir,
            source_path=source,
            working_path=working,
            output_path=None,
            destination_path=destination,
            cancel_event=threading.Event(),
        )
        common = {"app_path": str(target.path)}
        replace_result = dispatch_operation(
            "replace_text",
            common | {"layer_path": _LAYER_PATH, "text": _HEADLINE},
            context=context,
        )
        resize_result = dispatch_operation(
            "resize",
            common | {"width": 1200, "preserve_aspect": True},
            context=context,
        )

        stage = FilePolicy.staging_path(destination, run_id, 2)
        try:
            export_result = dispatch_operation(
                "export",
                common | {"format": "png", "path": str(stage)},
                context=context,
            )
            document_result = dispatch_operation(
                "document_info",
                common | {"include_text": True},
                context=context,
            )
            document = document_result.get("document")
            layers = document_result.get("layers")
            matching_layers = [
                item for item in layers if isinstance(item, dict) and item.get("layer_path") == _LAYER_PATH
            ] if isinstance(layers, list) else []
            if not isinstance(document, dict) or (int(float(document.get("width", 0))), int(float(document.get("height", 0)))) != (1200, 675):
                raise OperationError("smoke_verification_failed", "The private working document did not reach 1200 × 675 pixels.", {"document": document})
            if len(matching_layers) != 1 or matching_layers[0].get("text") != _HEADLINE:
                raise OperationError("smoke_verification_failed", "The nested Card/Headline text layer did not retain the replacement text.", {"matching_layers": matching_layers})
            output_info = export_result.get("output")
            if not isinstance(output_info, dict) or output_info.get("format") != "png" or (output_info.get("width"), output_info.get("height")) != (1200, 675):
                raise OperationError("smoke_verification_failed", "The staged PNG did not verify as 1200 × 675.", {"output": output_info})
            if sha256_path(source) != original_hash:
                raise OperationError("source_changed", "The original fixture package changed during the smoke run.", {"path": str(source)})
            atomic_publish(stage, destination, expected_sha256=sha256_file(stage))
            if sha256_path(source) != original_hash:
                raise OperationError("source_changed", "The original fixture package changed before the smoke run completed.", {"path": str(source)})
            return {
                "fixture": str(source),
                "source_sha256": original_hash,
                "working_document": {"width": 1200, "height": 675, "headline_verified": True},
                "output": {"path": str(destination), "format": "png", "width": 1200, "height": 675, "size_bytes": destination.stat().st_size},
                "steps": {"replace_text": replace_result.get("text_verified"), "resize": resize_result.get("document")},
            }
        finally:
            stage.unlink(missing_ok=True)


def _ui_smoke(target: AppTarget, *, capture_window: bool, select_menu: bool) -> dict[str, object]:
    observation = dispatch_operation(
        "ui_observe",
        {"app_path": str(target.path), "capture": capture_window, "max_tree_nodes": 240},
    )
    image = observation.get("image")
    if not select_menu:
        return {
            "observed": True,
            "window": observation.get("window"),
            "capture": {
                "mime_type": image.get("mime_type"),
                "width": image.get("width"),
                "height": image.get("height"),
            } if isinstance(image, dict) else None,
        }
    observation_id = observation.get("observation_id")
    if not isinstance(observation_id, str):
        raise OperationError("ui_observe_failed", "Pixelmator did not return an observation ID.")
    result = dispatch_operation(
        "ui_act",
        {
            "app_path": str(target.path),
            "observation_id": observation_id,
            "action": "select_menu",
            "menu_path": ["File", "Export for Web…"],
            "expected": {"kind": "sheet_visible", "value": "Export"},
        },
    )
    if result.get("verified") is not True:
        raise OperationError("outcome_unknown", "The export sheet did not satisfy its postcondition.", {"result": result})
    refreshed = result.get("observation")
    refreshed_image = refreshed.get("image") if isinstance(refreshed, dict) else None
    return {
        "menu_path": ["File", "Export for Web…"],
        "verified": True,
        "window": refreshed.get("window") if isinstance(refreshed, dict) else None,
        "capture": {
            "mime_type": refreshed_image.get("mime_type"),
            "width": refreshed_image.get("width"),
            "height": refreshed_image.get("height"),
        } if isinstance(refreshed_image, dict) else None,
    }


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if sys.platform != "darwin":
        print(json.dumps({"status": "unsupported_platform", "platform": sys.platform, "message": "Run this smoke command on macOS with Pixelmator Pro installed."}, ensure_ascii=False))
        return 2
    try:
        target = _target_or_error(args.app_path)
        result: dict[str, Any] = {
            "status": "passed",
            "target": target.as_dict(),
        }
        if args.ui_menu_only:
            if args.fixture is not None or args.create_fixture or args.output is not None:
                raise OperationError("invalid_arguments", "--ui-menu-only cannot be combined with fixture or output options.")
            result["ui_menu_smoke"] = _ui_smoke(target, capture_window=args.capture_window, select_menu=True)
        elif args.fixture is None and args.capture_window:
            result["ui_observation_smoke"] = _ui_smoke(target, capture_window=True, select_menu=False)
        else:
            if args.fixture is None:
                raise OperationError("invalid_fixture_path", "Provide --fixture or use --ui-menu-only/--capture-window.")
            fixture = args.fixture.expanduser()
            if args.create_fixture:
                fixture = _create_fixture(target, FilePolicy(), fixture)
            elif not fixture.exists():
                raise OperationError("input_not_found", "The requested .pxd fixture does not exist.", {"path": str(fixture)})
            result["document_smoke"] = _document_smoke(target, fixture, args.output.expanduser() if args.output else None)
            if args.ui_menu or args.capture_window:
                result["ui_menu_smoke" if args.ui_menu else "ui_observation_smoke"] = _ui_smoke(
                    target,
                    capture_window=args.capture_window,
                    select_menu=args.ui_menu,
                )
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (OperationError, TargetResolutionError, OSError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "code": getattr(exc, "code", "native_smoke_failed"),
                    "message": getattr(exc, "message", str(exc)),
                    "details": _strip_image_payloads(getattr(exc, "details", {})),
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
