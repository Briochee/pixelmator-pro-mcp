"""Packaged AppleScript runner bound to one validated app bundle path."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from threading import Event
from typing import Iterable, Iterator

from ..target import AppTarget


class ScriptExecutionError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


@dataclass(frozen=True, slots=True)
class DictionaryProbe:
    available: bool
    build: str | None
    operations: dict[str, str]
    terms: tuple[str, ...]
    error: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "available": self.available,
            "build": self.build,
            "operations": dict(self.operations),
            "terms": list(self.terms),
            "error": self.error,
        }


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise ScriptExecutionError(
            "unsupported_platform",
            "Pixelmator AppleScript automation is available only on macOS.",
            {"platform": sys.platform},
        )


@contextmanager
def packaged_script(script_name: str) -> Iterator[Path]:
    """Yield a filesystem path for a script packaged inside the wheel."""
    resource = resources.files("pixelmator_mcp.macos").joinpath("scripts", script_name)
    try:
        with resources.as_file(resource) as script_path:
            yield Path(script_path)
    except (FileNotFoundError, ModuleNotFoundError) as exc:
        raise ScriptExecutionError(
            "packaged_script_missing",
            f"The packaged AppleScript resource is missing: {script_name}",
            {"script": script_name},
        ) from exc


def _running_target_state(target: AppTarget) -> list[object]:
    from .runtime import running_target

    return running_target(target.path, target.bundle_id)


def _error_from_output(output: str, *, mutating: bool, script: str) -> ScriptExecutionError:
    normalized = output.casefold()
    details = {"script": script}
    if "-1743" in output or "not authorized to send apple events" in normalized or "assistive access" in normalized:
        return ScriptExecutionError(
            "permission_denied",
            "macOS denied Apple Events automation for this client. Grant Automation access in System Settings, then retry.",
            details,
        )
    markers = (
        ("AMBIGUOUS_LAYER", "ambiguous_layer", "More than one sibling layer has the requested name; supply a full unique layer path."),
        ("LAYER_NOT_FOUND", "layer_not_found", "No layer matches the requested layer path."),
        ("NOT_TEXT_LAYER", "wrong_layer_type", "The requested layer is not an editable text layer."),
        ("TEXT_VERIFY_FAILED", "outcome_unknown", "Pixelmator Pro did not verify the replacement text."),
        ("UNSUPPORTED_EDIT", "unsupported_operation", "Pixelmator Pro does not support this edit operation."),
    )
    for marker, code, message in markers:
        if marker.casefold() in normalized:
            return ScriptExecutionError(code, message, details | {"native_error": output[-1200:]})
    if "-1712" in output or "timed out" in normalized:
        return ScriptExecutionError(
            "outcome_unknown" if mutating else "app_busy",
            "The Apple Event timed out. Inspect the working copy or staged output before retrying.",
            details | {"native_error": output[-1200:]},
        )
    if "-600" in output or "application isn't running" in normalized:
        return ScriptExecutionError("target_not_running", "The selected Pixelmator Pro installation could not be opened.", details | {"native_error": output[-1200:]})
    if "-1728" in output:
        return ScriptExecutionError("capability_unavailable", "The installed scripting dictionary did not handle this Apple Event.", details | {"native_error": output[-1200:]})
    return ScriptExecutionError(
        "native_operation_failed",
        "Pixelmator Pro returned an AppleScript error.",
        details | {"native_error": output[-1200:]},
    )


def run_script(
    target: AppTarget,
    script_name: str,
    arguments: Iterable[str],
    *,
    timeout: float = 60.0,
    mutating: bool = False,
    cancel_event: Event | None = None,
) -> str:
    """Run one packaged script using argv values, never generated source text."""
    _require_macos()
    from .runtime import ensure_target_running, running_target, verify_target_process

    try:
        verified_process = ensure_target_running(target.path, target.bundle_id)
        # Recheck immediately before starting osascript. Launch Services may
        # address a running process by bundle ID even when the script's app
        # reference was constructed from a path alias.
        verify_target_process(target.path, target.bundle_id, verified_process.pid)
    except RuntimeError as exc:
        raise ScriptExecutionError(
            "target_process_unverified",
            "The selected Pixelmator Pro bundle could not be tied to one running process; no Apple Event was sent.",
            {"path": str(target.path), "reason": str(exc)},
        ) from exc

    with packaged_script(script_name) as script_path:
        if not script_path.is_file():
            raise ScriptExecutionError("packaged_script_missing", f"The packaged AppleScript resource is missing: {script_name}", {"script": script_name})
        argv = ["/usr/bin/osascript", "-s", "h", str(script_path), *(str(value) for value in arguments)]
        try:
            process = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            raise ScriptExecutionError(
                "osascript_unavailable",
                "Could not start /usr/bin/osascript.",
                {"reason": str(exc)},
            ) from exc

        deadline = time.monotonic() + timeout
        stdout = stderr = ""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                process.terminate()
                try:
                    stdout, stderr = process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate()
                output = (stderr or "") + "\n" + (stdout or "")
                raise ScriptExecutionError(
                    "outcome_unknown" if mutating else "cancelled",
                    "AppleScript was stopped at a cancellation boundary.",
                    {"script": script_name, "native_error": output[-1200:]},
                )
            if time.monotonic() >= deadline:
                process.terminate()
                try:
                    stdout, stderr = process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate()
                output = (stderr or "") + "\n" + (stdout or "")
                raise ScriptExecutionError(
                    "outcome_unknown" if mutating else "app_busy",
                    "Pixelmator Pro did not finish the Apple Event before the timeout. Inspect the working copy or staged output before retrying.",
                    {"script": script_name, "timeout_seconds": timeout, "native_error": output[-1200:]},
                )
            try:
                stdout, stderr = process.communicate(timeout=min(0.1, max(0.01, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                # communicate drains both pipes while the app is working. A
                # large layer tree can exceed the operating system pipe buffer.
                pass

        if process.returncode != 0:
            raise _error_from_output((stderr or "") + "\n" + (stdout or ""), mutating=mutating, script=script_name)

        # The AppleScript target is an application-file alias, not a Launch
        # Services name. Confirm the process path after the Apple Event too.
        try:
            verify_target_process(target.path, target.bundle_id, verified_process.pid)
        except RuntimeError as exc:
            after = running_target(target.path, target.bundle_id)
            raise ScriptExecutionError(
                "outcome_unknown" if mutating else "target_process_unverified",
                "The result could not be tied to the same verified Pixelmator process that received the Apple Event.",
                {"processes": [app.as_dict() for app in after], "script": script_name, "reason": str(exc)},
            ) from exc
        return stdout or ""


def probe_dictionary(target: AppTarget, *, timeout: float = 12.0) -> DictionaryProbe:
    """Read the app's installed scripting dictionary with the system tool."""
    _require_macos()
    try:
        completed = subprocess.run(
            ["/usr/bin/sdef", str(target.path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return DictionaryProbe(False, target.build, {}, (), str(exc))
    if completed.returncode != 0:
        return DictionaryProbe(False, target.build, {}, (), (completed.stderr or "sdef failed")[-1200:])
    try:
        root = ET.fromstring(completed.stdout)
        terms = tuple(
            sorted(
                {
                    str(node.attrib.get("name", "")).strip().casefold()
                    for node in root.iter()
                    if node.tag.casefold() in {"command", "property", "class", "enumerator"}
                    and node.attrib.get("name")
                }
            )
        )
    except ET.ParseError as exc:
        return DictionaryProbe(False, target.build, {}, (), f"Could not parse sdef XML: {exc}")

    searchable = "\n".join(terms)
    operations = {
        "document_info": "advertised" if "document" in searchable and "layer" in searchable else "unknown",
        "replace_text": "advertised" if "text layer" in searchable and "text content" in searchable else "unknown",
        "resize": "advertised" if "resize image" in searchable else "unknown",
        "export": "advertised" if "export" in searchable else "unknown",
    }
    return DictionaryProbe(True, target.build, operations, terms)

