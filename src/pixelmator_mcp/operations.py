"""Shared synchronous dispatcher for MCP tools and saved workflow steps."""

from __future__ import annotations

import base64
import contextlib
import math
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Mapping

from .filesystem import FilePolicy, PathPolicyError, atomic_publish, sha256_file
from .target import AppTarget, TargetResolutionError, resolve_app

if TYPE_CHECKING:
    from .workflows import RunContext


class OperationError(RuntimeError):
    """An operation failed with a stable, user-facing code."""

    def __init__(self, code: str, message: str, details: Mapping[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


_FORMAT_EXTENSION = {
    "png": (".png", "png"),
    "jpeg": (".jpg", "jpeg"),
    "jpg": (".jpg", "jpeg"),
    "tiff": (".tif", "tiff"),
    "tif": (".tif", "tiff"),
}
_SUPPORTED_INPUT_SUFFIXES = {".pxd", ".psd", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".heic", ".webp"}
_MAX_SCRIPT_TEXT = 500_000


def configured_file_policy() -> FilePolicy:
    """Build the shared path policy from configured local file roots."""
    def roots(name: str) -> tuple[Path, ...]:
        raw = os.environ.get(name, "")
        return tuple(Path(item.strip()).expanduser() for item in raw.split(os.pathsep) if item.strip())

    return FilePolicy(
        input_roots=roots("PIXELMATOR_MCP_INPUT_ROOTS"),
        output_roots=roots("PIXELMATOR_MCP_OUTPUT_ROOTS"),
    )


def _path_error(exc: PathPolicyError) -> OperationError:
    return OperationError(exc.code, exc.message, exc.details)


def _raise_operation_error(exc: BaseException) -> OperationError:
    code = getattr(exc, "code", None) or "native_operation_failed"
    message = getattr(exc, "message", None) or str(exc)
    details = getattr(exc, "details", None)
    if not isinstance(details, Mapping):
        details = {}
    return OperationError(str(code), str(message), details)


def _resolve_target(params: Mapping[str, object] | None = None) -> AppTarget:
    pin: object = None
    if params:
        pin = params.get("app_path")
    try:
        return resolve_app(pin if isinstance(pin, str) and pin else None)
    except TargetResolutionError as exc:
        raise OperationError(exc.code, exc.message, exc.details) from exc


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise OperationError(
            "unsupported_platform",
            "Pixelmator Pro editing and native UI control require macOS.",
            {"platform": sys.platform},
        )


def _candidate_path(value: object, *, parameter: str) -> Path:
    if not isinstance(value, (str, os.PathLike)) or not str(value):
        raise OperationError("invalid_path", f"{parameter} must be a non-empty local path.", {"parameter": parameter})
    path = Path(value).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise OperationError("input_not_found", f"The {parameter} path does not exist or cannot be resolved.", {"path": str(path)}) from exc
    package = resolved.is_dir() and resolved.suffix.casefold() == ".pxd"
    if not resolved.is_file() and not package:
        raise OperationError("input_not_file", f"The {parameter} path must be a regular file or Finder .pxd package.", {"path": str(resolved)})
    if resolved.suffix.casefold() not in _SUPPORTED_INPUT_SUFFIXES:
        raise OperationError("unsupported_format", "This file type is not supported by the Pixelmator adapter.", {"path": str(resolved), "extension": resolved.suffix})
    if package:
        _validate_pxd_package(resolved)
    return resolved


def _validate_pxd_package(root: Path) -> None:
    import stat

    for entry in root.rglob("*"):
        try:
            mode = entry.lstat().st_mode
        except OSError as exc:
            raise OperationError("unsafe_package", "Could not inspect the .pxd package tree.", {"path": str(entry)}) from exc
        if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise OperationError("unsafe_package", "A .pxd package cannot contain symlinks or special files.", {"path": str(entry)})


def _copy_path(source: Path, destination: Path) -> None:
    if source.is_dir():
        if source.suffix.casefold() != ".pxd":
            raise OperationError("input_not_file", "Only Finder .pxd packages can be directory inputs.", {"path": str(source)})
        _validate_pxd_package(source)
        shutil.copytree(source, destination, symlinks=False)
    else:
        shutil.copy2(source, destination)


@contextlib.contextmanager
def _private_document(path: Path, *, working_path: Path | None = None) -> Iterator[Path]:
    """Yield a job-owned file/package copy unless a workflow owns one already."""
    if working_path is not None:
        working = _candidate_path(working_path, parameter="working_path")
        yield working
        return
    with tempfile.TemporaryDirectory(prefix="pixelmator-mcp-") as temp_dir:
        working = FilePolicy.create_working_copy(path, Path(temp_dir) / "private-copy")
        yield working


def _context_working_path(context: RunContext | None) -> Path | None:
    if context is None:
        return None
    value = getattr(context, "working_path", None)
    if value is None:
        value = getattr(context, "working_copy", None)
    if value is None:
        raise OperationError("invalid_run_context", "Workflow context has no working document path.")
    return Path(value)


def _input_path(params: Mapping[str, object], context: RunContext | None) -> Path:
    context_path = _context_working_path(context)
    if context_path is not None:
        return _candidate_path(context_path, parameter="working_path")
    value = params.get("input_path", params.get("path", params.get("input")))
    try:
        resolved = configured_file_policy().resolve_input(value)
    except PathPolicyError as exc:
        raise _path_error(exc) from exc
    return _candidate_path(resolved, parameter="path")


def _resolve_output(value: object, source: Path) -> Path:
    try:
        return configured_file_policy().resolve_output(value, inputs=(source,), must_be_new=True)
    except PathPolicyError as exc:
        raise _path_error(exc) from exc


def _script_run(target: AppTarget, script: str, args: list[str], *, mutating: bool, context: RunContext | None = None) -> str:
    from .macos.applescript import run_script

    try:
        return run_script(
            target,
            script,
            args,
            timeout=90.0 if mutating else 45.0,
            mutating=mutating,
            cancel_event=getattr(context, "cancel_event", None) if context else None,
        )
    except Exception as exc:
        raise _raise_operation_error(exc) from exc


def _decode_b64(value: str) -> str:
    if not value:
        return ""
    try:
        return base64.b64decode(value.encode("ascii"), validate=True).decode("utf-8", errors="replace")
    except (ValueError, UnicodeEncodeError):
        return ""


def _parse_optional_number(value: str) -> float | None:
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _parse_document_info(stdout: str, *, path: Path, include_text: bool) -> dict[str, object]:
    output = stdout.strip("\r\n")
    # AppleScript's default human-readable style returns strings as raw text.
    # Support a surrounding quoted form too, so older osascript versions do
    # not turn one output line into a compiler-style representation.
    if output.startswith('"') and output.endswith('"'):
        output = output[1:-1].replace('\\n', '\n').replace('\\t', '\t').replace('\\"', '"').replace('\\\\', '\\')
    lines = output.splitlines()
    document: dict[str, object] | None = None
    raw_layers: list[dict[str, object]] = []
    for line in lines:
        fields = line.split("\t")
        if fields[0] == "DOC" and len(fields) >= 5:
            document = {
                "name": _decode_b64(fields[4]),
                "width": _parse_optional_number(fields[1]),
                "height": _parse_optional_number(fields[2]),
                "resolution": _parse_optional_number(fields[3]),
            }
        elif fields[0] == "L" and len(fields) >= 11:
            path_parts = [_decode_b64(part) for part in fields[2].split(".")]
            index_parts: list[int] = []
            try:
                index_parts = [int(part) for part in fields[1].split("/") if part]
            except ValueError:
                index_parts = []
            bounds_values = [_parse_optional_number(fields[index]) for index in (6, 7, 8, 9)]
            bounds = None
            if all(value is not None for value in bounds_values):
                x, y, width, height = bounds_values
                bounds = {"x": x, "y": y, "width": width, "height": height}
            layer: dict[str, object] = {
                "layer_path": path_parts,
                "index_path": index_parts,
                "name": _decode_b64(fields[3]),
                "type": _decode_b64(fields[4]),
                "visible": fields[5].casefold() == "true" if fields[5] else None,
                "bounds": bounds,
            }
            if include_text:
                layer["text"] = _decode_b64(fields[10])
            raw_layers.append(layer)
    if document is None:
        raise OperationError("outcome_unknown", "Pixelmator Pro returned no document metadata.", {"path": str(path), "native_output": stdout[-1200:]})
    name_counts: dict[str, int] = {}
    for layer in raw_layers:
        layer_name = str(layer["name"])
        name_counts[layer_name] = name_counts.get(layer_name, 0) + 1
    for layer in raw_layers:
        layer["duplicate_name"] = name_counts.get(str(layer["name"]), 0) > 1
    package = path.is_dir() and path.suffix.casefold() == ".pxd"
    return {
        "path": str(path),
        "document": document,
        "canvas": {"width": document["width"], "height": document["height"]},
        "layer_count": len(raw_layers),
        "layers": raw_layers,
        "source_kind": "pxd_package" if package else "file",
        "text_included": include_text,
        "description": f"Inspected {document.get('name') or path.name}: {document.get('width')} by {document.get('height')} pixels, {len(raw_layers)} layer(s).",
    }


def _document_info_native(target: AppTarget, path: Path, include_text: bool, context: RunContext | None = None) -> dict[str, object]:
    stdout = _script_run(
        target,
        "document_info.applescript",
        [str(target.path), str(path), "1" if include_text else "0"],
        mutating=False,
        context=context,
    )
    return _parse_document_info(stdout, path=path, include_text=include_text)


def _operation_document_info(params: Mapping[str, object], context: RunContext | None, target: AppTarget) -> dict[str, object]:
    source = _input_path(params, context)
    include_text = bool(params.get("include_text", False))
    working_path = _context_working_path(context)
    with _private_document(source, working_path=working_path) as working:
        result = _document_info_native(target, working, include_text, context)
    result["source_path"] = str(source)
    result["target"] = target.as_dict()
    return result


def _decode_image_dimensions(path: Path) -> tuple[str, int, int] | None:
    try:
        with path.open("rb") as stream:
            header = stream.read(32)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24:
                width, height = struct.unpack(">II", header[16:24])
                return "png", width, height
            if header[:2] != b"\xff\xd8":
                return None
            stream.seek(2)
            while True:
                marker_start = stream.read(1)
                if not marker_start:
                    return None
                if marker_start != b"\xff":
                    continue
                marker_bytes = stream.read(1)
                while marker_bytes == b"\xff":
                    marker_bytes = stream.read(1)
                if not marker_bytes:
                    return None
                marker = marker_bytes[0]
                if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
                    continue
                length_bytes = stream.read(2)
                if len(length_bytes) != 2:
                    return None
                length = struct.unpack(">H", length_bytes)[0]
                if length < 2:
                    return None
                if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                    data = stream.read(5)
                    if len(data) != 5:
                        return None
                    height, width = struct.unpack(">HH", data[1:5])
                    return "jpeg", width, height
                stream.seek(length - 2, os.SEEK_CUR)
    except OSError:
        return None


def _image_info(path: Path) -> dict[str, object]:
    if not path.is_file() or path.stat().st_size == 0:
        raise OperationError("output_invalid", "Pixelmator Pro did not create a non-empty export.", {"path": str(path)})
    info = _decode_image_dimensions(path)
    if info is None:
        # sips covers TIFF/HEIF/WebP variants that are not parsed by the
        # portable PNG/JPEG header reader.
        if sys.platform == "darwin":
            try:
                completed = subprocess.run(
                    ["/usr/bin/sips", "-g", "format", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if completed.returncode == 0:
                    lines = completed.stdout.splitlines()
                    values = {line.split(":", 1)[0].strip(): line.split(":", 1)[1].strip() for line in lines if ":" in line}
                    width = int(values["pixelWidth"])
                    height = int(values["pixelHeight"])
                    fmt = values.get("format", path.suffix.lstrip(".")).casefold()
                    fmt = "jpeg" if fmt in {"jpeg", "jpg"} else fmt
                    return {"format": fmt, "width": width, "height": height, "size_bytes": path.stat().st_size}
            except (OSError, subprocess.TimeoutExpired, KeyError, ValueError):
                pass
        raise OperationError("output_invalid", "The exported image format or dimensions could not be verified.", {"path": str(path)})
    fmt, width, height = info
    return {"format": fmt, "width": width, "height": height, "size_bytes": path.stat().st_size}


def _format_for_output(path: Path, value: object | None) -> tuple[str, str]:
    if value is None:
        key = path.suffix.casefold().lstrip(".")
    elif isinstance(value, str):
        key = value.casefold().lstrip(".")
    else:
        raise OperationError("unsupported_format", "Export format must be a string.")
    if key not in _FORMAT_EXTENSION:
        raise OperationError("unsupported_format", "The first release supports PNG, JPEG, and TIFF exports.", {"format": key})
    expected_ext, applescript_format = _FORMAT_EXTENSION[key]
    if path.suffix.casefold() not in {expected_ext, ".jpeg" if key in {"jpeg", "jpg"} else expected_ext, ".tiff" if key in {"tiff", "tif"} else expected_ext}:
        raise OperationError("format_extension_mismatch", "The output path extension does not match the selected export format.", {"path": str(path), "format": key})
    return applescript_format, key


def _resize_dimensions(current_width: int, current_height: int, width: int, height: int | None, preserve_aspect: bool) -> tuple[int, int]:
    if width <= 0 or current_width <= 0 or current_height <= 0 or (height is not None and height <= 0):
        raise OperationError("invalid_dimensions", "Resize dimensions must be positive integers.")
    if not preserve_aspect:
        return width, height if height is not None else current_height
    if height is None:
        scale = width / current_width
    else:
        scale = min(width / current_width, height / current_height)
    return max(1, int(round(current_width * scale))), max(1, int(round(current_height * scale)))


def _prepare_edit_args(edits: object, document_info: dict[str, object]) -> tuple[list[str], tuple[int, int]]:
    if not isinstance(edits, list):
        raise OperationError("invalid_edits", "edits must be an ordered list.")
    document = document_info.get("document")
    if not isinstance(document, dict):
        raise OperationError("document_info_failed", "The working document size could not be read before processing.")
    try:
        current_width = int(float(document["width"]))
        current_height = int(float(document["height"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise OperationError("document_info_failed", "Pixelmator Pro returned invalid canvas dimensions.") from exc
    flattened: list[str] = []
    for index, edit in enumerate(edits):
        if not isinstance(edit, Mapping):
            raise OperationError("invalid_edit", "Each edit must be an object.", {"step": index})
        operation = edit.get("op")
        if operation == "resize":
            try:
                requested_width = int(edit["width"])
                requested_height = int(edit["height"]) if edit.get("height") is not None else None
            except (KeyError, TypeError, ValueError) as exc:
                raise OperationError("invalid_dimensions", "resize requires a positive width and an optional height.", {"step": index}) from exc
            preserve = bool(edit.get("preserve_aspect", True))
            current_width, current_height = _resize_dimensions(current_width, current_height, requested_width, requested_height, preserve)
            flattened.extend(["resize", str(current_width), str(current_height), "lanczos"])
        elif operation == "replace_text":
            layer_path = edit.get("layer_path")
            text_value = edit.get("text")
            if not isinstance(layer_path, list) or not layer_path or not all(isinstance(part, str) and part for part in layer_path):
                raise OperationError("invalid_layer_path", "replace_text requires a non-empty list of layer names.", {"step": index})
            if not isinstance(text_value, str):
                raise OperationError("invalid_text", "replace_text requires a string value.", {"step": index})
            if len(text_value) > _MAX_SCRIPT_TEXT:
                raise OperationError("invalid_text", "The replacement text is too long.", {"step": index})
            flattened.extend(["replace_text", str(len(layer_path)), *layer_path, text_value])
        else:
            raise OperationError("unsupported_operation", "Only resize and replace_text edits are supported in process_image.", {"step": index, "op": operation})
    return flattened, (current_width, current_height)


def _process_image(params: Mapping[str, object], context: RunContext | None, target: AppTarget) -> dict[str, object]:
    source = _input_path(params, context)
    output_value = params.get("output_path", params.get("output"))
    output_path = _resolve_output(output_value, source)
    format_name, requested_format = _format_for_output(output_path, None)
    edits = params.get("edits", [])
    policy = configured_file_policy()
    staging_path = policy.staging_path(output_path, uuid.uuid4().hex, 0)
    try:
        with _private_document(source) as working:
            info = _document_info_native(target, working, False, context)
            flattened, expected_size = _prepare_edit_args(edits, info)
            stdout = _script_run(
                target,
                "process_image.applescript",
                [str(target.path), str(working), str(staging_path), format_name, str(len(edits)), *flattened],
                mutating=True,
                context=context,
            )
        result_info = _image_info(staging_path)
        if result_info["format"] not in {requested_format, "jpeg" if requested_format == "jpg" else requested_format, "tiff" if requested_format == "tif" else requested_format}:
            raise OperationError("output_invalid", "Pixelmator Pro exported a different format than requested.", {"requested": requested_format, "actual": result_info["format"]})
        if tuple((int(result_info["width"]), int(result_info["height"]))) != expected_size:
            # Some Pixelmator formats apply pixel-density/rounding rules. A size
            # mismatch is still explicit and can be inspected rather than hidden.
            if any(edit.get("op") == "resize" for edit in edits if isinstance(edit, Mapping)):
                raise OperationError("output_dimensions_mismatch", "The exported image dimensions do not match the requested resize.", {"expected": {"width": expected_size[0], "height": expected_size[1]}, "actual": {"width": result_info["width"], "height": result_info["height"]}})
        output_hash = sha256_file(staging_path)
        try:
            atomic_publish(staging_path, output_path, expected_sha256=output_hash)
        except PathPolicyError as exc:
            raise _path_error(exc) from exc
        return {
            "output": {"path": str(output_path), **result_info},
            "document": {"source_path": str(source), "working_copy_used": True},
            "completed_edits": len(edits),
            "summary": f"Exported {output_path.name} ({result_info['width']} × {result_info['height']} {result_info['format'].upper()}).",
            "native_result": stdout.strip(),
        }
    finally:
        # Clean only the unique staging name. Never delete the caller's target,
        # even when Pixelmator reports an ambiguous result or publication fails.
        try:
            staging_path.unlink(missing_ok=True)
        except OSError:
            pass


def _replace_text(params: Mapping[str, object], context: RunContext | None, target: AppTarget) -> dict[str, object]:
    source = _input_path(params, context)
    layer_path = params.get("layer_path")
    text_value = params.get("text")
    if not isinstance(layer_path, list) or not layer_path or not all(isinstance(part, str) and part for part in layer_path):
        raise OperationError("invalid_layer_path", "replace_text requires a non-empty list of layer names.")
    if not isinstance(text_value, str) or len(text_value) > _MAX_SCRIPT_TEXT:
        raise OperationError("invalid_text", "replace_text requires a bounded string value.")
    context_path = _context_working_path(context)
    with _private_document(source, working_path=context_path) as working:
        output = _script_run(
            target,
            "replace_text.applescript",
            [str(target.path), str(working), text_value, str(len(layer_path)), *layer_path],
            mutating=True,
            context=context,
        )
        info = _document_info_native(target, working, True, context)
    matched = [layer for layer in info.get("layers", []) if isinstance(layer, dict) and layer.get("layer_path") == layer_path]
    if len(matched) != 1 or matched[0].get("text") != text_value:
        raise OperationError("outcome_unknown", "The working document did not verify the requested text after saving.", {"layer_path": layer_path})
    return {
        "document": {"path": str(working), "width": info["document"]["width"], "height": info["document"]["height"]},
        "layer_path": layer_path,
        "text_verified": True,
        "summary": f"Replaced text in {' / '.join(layer_path)}.",
        "native_result": output.strip(),
    }


def _resize(params: Mapping[str, object], context: RunContext | None, target: AppTarget) -> dict[str, object]:
    source = _input_path(params, context)
    try:
        requested_width = int(params["width"])
        requested_height = int(params["height"]) if params.get("height") is not None else None
    except (KeyError, TypeError, ValueError) as exc:
        raise OperationError("invalid_dimensions", "resize requires a positive width and an optional height.") from exc
    if requested_width <= 0 or (requested_height is not None and requested_height <= 0):
        raise OperationError("invalid_dimensions", "Resize dimensions must be positive integers.")
    algorithm = params.get("algorithm", "lanczos")
    if algorithm not in {"lanczos", "bilinear", "nearest", "ml super resolution"}:
        raise OperationError("unsupported_algorithm", "Unsupported resize algorithm.", {"algorithm": algorithm})
    preserve = bool(params.get("preserve_aspect", True))
    context_path = _context_working_path(context)
    with _private_document(source, working_path=context_path) as working:
        info = _document_info_native(target, working, False, context)
        document = info.get("document")
        if not isinstance(document, dict):
            raise OperationError("document_info_failed", "Could not read document dimensions before resizing.")
        try:
            current_width = int(float(document["width"]))
            current_height = int(float(document["height"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise OperationError("document_info_failed", "Pixelmator Pro returned invalid canvas dimensions.") from exc
        output_width, output_height = _resize_dimensions(current_width, current_height, requested_width, requested_height, preserve)
        stdout = _script_run(
            target,
            "resize.applescript",
            [str(target.path), str(working), str(output_width), str(output_height), str(algorithm)],
            mutating=True,
            context=context,
        )
        after = _document_info_native(target, working, False, context)
    document_after = after.get("document")
    if not isinstance(document_after, dict) or (int(float(document_after.get("width", 0))), int(float(document_after.get("height", 0)))) != (output_width, output_height):
        raise OperationError("outcome_unknown", "Pixelmator Pro did not verify the requested canvas size after resizing.", {"expected": {"width": output_width, "height": output_height}, "native_result": stdout.strip()})
    return {
        "document": {"path": str(working), **document_after},
        "summary": f"Resized the working document to {output_width} × {output_height} pixels.",
        "native_result": stdout.strip(),
    }


def _export(params: Mapping[str, object], context: RunContext | None, target: AppTarget) -> dict[str, object]:
    source = _input_path(params, context)
    output_value = params.get("path", params.get("output_path"))
    if output_value is None and context is not None:
        output_value = getattr(context, "output_path", None) or getattr(context, "destination_path", None)
    output_path = _resolve_output(output_value, source)
    requested_value = params.get("format")
    format_name, requested_format = _format_for_output(output_path, requested_value)
    context_owns_staging = context is not None
    export_path = output_path
    if not context_owns_staging:
        export_path = configured_file_policy().staging_path(output_path, uuid.uuid4().hex, 0)
    context_path = _context_working_path(context)
    try:
        with _private_document(source, working_path=context_path) as working:
            stdout = _script_run(
                target,
                "export.applescript",
                [str(target.path), str(working), str(export_path), format_name],
                mutating=True,
                context=context,
            )
        result_info = _image_info(export_path)
        if result_info["format"] not in {requested_format, "jpeg" if requested_format == "jpg" else requested_format, "tiff" if requested_format == "tif" else requested_format}:
            raise OperationError("output_invalid", "Pixelmator Pro exported a different format than requested.", {"requested": requested_format, "actual": result_info["format"]})
        if not context_owns_staging:
            try:
                atomic_publish(export_path, output_path, expected_sha256=sha256_file(export_path))
            except PathPolicyError as exc:
                raise _path_error(exc) from exc
        return {"output": {"path": str(output_path), **result_info}, "summary": f"Exported {output_path.name}.", "native_result": stdout.strip()}
    finally:
        if not context_owns_staging:
            try:
                export_path.unlink(missing_ok=True)
            except OSError:
                pass


def _preview(params: Mapping[str, object], context: RunContext | None, target: AppTarget) -> dict[str, object]:
    source = _input_path(params, context)
    max_dimension = int(params.get("max_dimension", 1024))
    if not 64 <= max_dimension <= 2048:
        raise OperationError("invalid_dimensions", "max_dimension must be between 64 and 2048.")
    context_path = _context_working_path(context)
    with _private_document(source, working_path=context_path) as working:
        info = _document_info_native(target, working, False, context)
        doc = info.get("document")
        if not isinstance(doc, dict):
            raise OperationError("document_info_failed", "Could not read the document size before creating a preview.")
        try:
            width = int(float(doc["width"]))
            height = int(float(doc["height"]))
        except (TypeError, ValueError, KeyError) as exc:
            raise OperationError("document_info_failed", "Pixelmator Pro returned invalid canvas dimensions.") from exc
        with tempfile.TemporaryDirectory(prefix="pixelmator-preview-") as temp_dir:
            preview_path = Path(temp_dir) / "preview.png"
            if max(width, height) > max_dimension:
                scale = max_dimension / max(width, height)
                preview_width = max(1, int(round(width * scale)))
                preview_height = max(1, int(round(height * scale)))
                stdout = _script_run(
                    target,
                    "process_image.applescript",
                    [str(target.path), str(working), str(preview_path), "png", "1", "resize", str(preview_width), str(preview_height), "lanczos"],
                    mutating=True,
                    context=context,
                )
            else:
                stdout = _script_run(target, "export.applescript", [str(target.path), str(working), str(preview_path), "png"], mutating=False, context=context)
            preview_info = _image_info(preview_path)
            png = preview_path.read_bytes()
            encoded = base64.b64encode(png).decode("ascii")
    image = {
        "png_base64": encoded,
        "width": preview_info["width"],
        "height": preview_info["height"],
        "mime_type": "image/png",
        "description": f"Pixelmator Pro document preview, {preview_info['width']} × {preview_info['height']} pixels.",
    }
    return {
        "image": image,
        "width": preview_info["width"],
        "height": preview_info["height"],
        "description": image["description"],
        "native_result": stdout.strip(),
    }


def _ui_observe(params: Mapping[str, object], target: AppTarget) -> dict[str, object]:
    from .macos.accessibility import observe_window

    try:
        result = observe_window(
            target,
            capture=bool(params.get("capture", False)),
            max_tree_nodes=int(params.get("max_tree_nodes", 120)),
        )
        if bool(params.get("capture", False)):
            result.setdefault("permissions", {})
            if isinstance(result["permissions"], dict):
                from .macos.runtime import screen_recording_permission

                result["permissions"]["screen_recording"] = screen_recording_permission()
        return result
    except Exception as exc:
        raise _raise_operation_error(exc) from exc


def _ui_act(params: Mapping[str, object], target: AppTarget) -> dict[str, object]:
    from .macos.accessibility import act_on_observation

    try:
        return act_on_observation(target, dict(params))
    except Exception as exc:
        raise _raise_operation_error(exc) from exc


def _app_status(params: Mapping[str, object]) -> dict[str, object]:
    platform_data: dict[str, object] = {"system": sys.platform, "macos_version": None}
    empty_permissions = {
        "automation": {"state": "unknown", "reason": "macOS exposes no non-prompting Apple Events permission query; a real operation determines this state."},
        "accessibility": "unknown",
        "screen_recording": "unknown",
    }
    if sys.platform != "darwin":
        resolution_error: dict[str, object] | None = None
        try:
            target = _resolve_target(params)
            target_data: dict[str, object] | None = target.as_dict()
        except OperationError as exc:
            target_data = None
            resolution_error = {"code": exc.code, "message": exc.message, "details": exc.details}
        return {
            "platform": platform_data,
            "available": False,
            "diagnostic": "The native Pixelmator adapters require a logged-in macOS session.",
            "target": target_data,
            "capabilities": {"available_operations": [], "native_backend": "unsupported_platform"},
            "gui_session": {"state": "unavailable", "locked": None},
            "permissions": empty_permissions,
            "resolution_error": resolution_error,
            "summary": "Pixelmator editing and computer use are unavailable on this platform.",
        }

    try:
        import platform

        platform_data["macos_version"] = platform.mac_ver()[0] or None
        target = _resolve_target(params)
    except OperationError as exc:
        from .macos.runtime import gui_session_state

        state, locked = gui_session_state()
        return {
            "platform": platform_data,
            "available": False,
            "target": None,
            "capabilities": {"available_operations": [], "native_backend": "not_resolved"},
            "gui_session": {"state": state, "locked": locked},
            "permissions": empty_permissions,
            "resolution_error": {"code": exc.code, "message": exc.message, "details": exc.details},
            "summary": exc.message,
        }

    from .macos.applescript import probe_dictionary
    from .macos.runtime import accessibility_permission, gui_session_state, running_target, screen_recording_permission

    probe = probe_dictionary(target)
    accessibility = accessibility_permission()
    screen_recording = screen_recording_permission()
    session_state, locked = gui_session_state()
    processes = []
    try:
        processes = [app.as_dict() for app in running_target(target.path, target.bundle_id)]
    except Exception:
        pass
    operation_status = dict(probe.operations)
    operation_status["preview"] = "available" if operation_status.get("export") == "advertised" else "unknown"
    operation_status["ui_observe"] = "available" if accessibility == "granted" else ("permission_required" if accessibility == "denied" else "unknown")
    operation_status["ui_act"] = "available" if accessibility == "granted" else ("permission_required" if accessibility == "denied" else "unknown")
    if screen_recording == "denied":
        operation_status["window_capture"] = "permission_required"
    elif screen_recording == "granted":
        operation_status["window_capture"] = "available"
    else:
        operation_status["window_capture"] = "unknown"
    available_ops = [name for name, state in operation_status.items() if state == "available" or state == "advertised"]
    return {
        "platform": platform_data,
        "available": True,
        "target": target.as_dict(),
        "running_processes": processes,
        "capabilities": {
            "build": target.build,
            "scripting_dictionary": probe.as_dict(),
            "operations": operation_status,
            "available_operations": available_ops,
        },
        "gui_session": {"state": session_state, "locked": locked},
        "permissions": {
            "automation": {"state": "unknown", "reason": "Automation is checked only when an Apple Event is sent so status never prompts the user."},
            "accessibility": accessibility,
            "screen_recording": screen_recording,
        },
        "summary": f"Resolved standalone Pixelmator Pro {target.version or ''} at {target.path}.",
    }


def dispatch_operation(op: str, params: dict[str, object], *, context: RunContext | None = None) -> dict[str, object]:
    """Run one validated operation for both direct MCP calls and workflows."""
    if not isinstance(params, dict):
        raise OperationError("invalid_arguments", "Operation arguments must be an object.")
    if op == "app_status":
        return _app_status(params)
    _require_macos()
    target = _resolve_target(params)
    handlers = {
        "document_info": _operation_document_info,
        "process_image": _process_image,
        "preview": _preview,
        "replace_text": _replace_text,
        "resize": _resize,
        "export": _export,
    }
    if op in handlers:
        try:
            return handlers[op](params, context, target)
        except OperationError:
            raise
        except Exception as exc:
            raise _raise_operation_error(exc) from exc
    if op == "ui_observe":
        return _ui_observe(params, target)
    if op == "ui_act":
        return _ui_act(params, target)
    raise OperationError("unknown_operation", f"Unsupported operation: {op}", {"operation": op})

