"""Target-window screenshot capture through ScreenCaptureKit."""

from __future__ import annotations

import base64
import sys
import threading
from typing import Any

from .runtime import screen_recording_permission


class CaptureError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


def _objc_value(obj: Any, name: str, default: Any = None) -> Any:
    try:
        value = getattr(obj, name)
        return value() if callable(value) else value
    except Exception:
        return default


def _as_sequence(value: Any) -> list[Any]:
    """Materialize NSArray/CFArray proxies without assuming Python list types."""
    if value is None or isinstance(value, (str, bytes, bytearray)):
        return []
    try:
        return list(value)
    except (TypeError, ValueError):
        return []


def _await_callback(starter: Any, *, timeout: float = 25.0) -> tuple[Any, Any]:
    done = threading.Event()
    result: list[Any] = [None, None]

    def completion(value: Any, error: Any = None) -> None:
        result[0] = value
        result[1] = error
        done.set()

    starter(completion)
    if not done.wait(timeout):
        raise CaptureError("capture_timeout", "ScreenCaptureKit did not complete the window capture before the timeout.")
    return result[0], result[1]


def _png_bytes(cg_image: Any) -> bytes:
    try:
        from AppKit import NSBitmapImageRep
        import AppKit
    except ImportError as exc:  # pragma: no cover
        raise CaptureError("capture_unavailable", "PyObjC Cocoa is required to encode the captured window image.") from exc
    bitmap = NSBitmapImageRep.alloc().initWithCGImage_(cg_image)
    image_type = getattr(AppKit, "NSBitmapImageFileTypePNG", getattr(AppKit, "NSPNGFileType", 4))
    data = bitmap.representationUsingType_properties_(image_type, {})
    if data is None:
        raise CaptureError("capture_failed", "The selected Pixelmator window could not be encoded as PNG.")
    return bytes(data)


def capture_window(pid: int, window_id: int, *, max_dimension: int = 1280) -> dict[str, object]:
    """Capture only the requested on-screen window and return bounded PNG data."""
    if sys.platform != "darwin":
        raise CaptureError("unsupported_platform", "ScreenCaptureKit is available only on macOS.", {"platform": sys.platform})
    state = screen_recording_permission()
    if state == "denied":
        raise CaptureError(
            "permission_denied",
            "Screen Recording permission is required for window capture. Grant it to the host running this server in System Settings > Privacy & Security > Screen Recording.",
            {"required_permission": "screen_recording", "state": state},
        )
    if state == "unknown":
        raise CaptureError(
            "permission_unknown",
            "Screen Recording permission could not be verified for this host. Check System Settings > Privacy & Security > Screen Recording, then retry.",
            {"required_permission": "screen_recording", "state": state},
        )
    try:
        import ScreenCaptureKit as SCK
    except ImportError as exc:  # pragma: no cover - Mac dependency only
        raise CaptureError("capture_unavailable", "The ScreenCaptureKit PyObjC bridge is missing. Install the macOS extra.") from exc

    content_type = getattr(SCK, "SCShareableContent", None)
    screenshot_manager = getattr(SCK, "SCScreenshotManager", None)
    stream_configuration = getattr(SCK, "SCStreamConfiguration", None)
    content_filter_type = getattr(SCK, "SCContentFilter", None)
    if not all((content_type, screenshot_manager, stream_configuration, content_filter_type)):
        raise CaptureError(
            "capture_unavailable",
            "This macOS version lacks the ScreenCaptureKit single-frame capture API. Window capture requires macOS 14 or later.",
            {"minimum_capture_version": "14"},
        )

    share_fn = getattr(content_type, "getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_", None)
    if share_fn is None:
        raise CaptureError("capture_unavailable", "The ScreenCaptureKit shareable-content API is unavailable in this PyObjC build.")
    content, error = _await_callback(lambda completion: share_fn(False, True, completion))
    if error is not None:
        reason = str(error)
        raise CaptureError("capture_failed", "ScreenCaptureKit could not list on-screen windows.", {"native_error": reason})
    windows = _as_sequence(_objc_value(content, "windows", []))
    selected_window = None
    for window in windows:
        try:
            owner = _objc_value(window, "owningApplication", None)
            owner_pid = int(_objc_value(owner, "processID", -1)) if owner is not None else -1
            native_id = int(_objc_value(window, "windowID", -1))
            visible = bool(_objc_value(window, "onScreen", _objc_value(window, "isOnScreen", True)))
        except (TypeError, ValueError):
            continue
        if owner_pid == int(pid) and native_id == int(window_id) and visible:
            selected_window = window
            break
    if selected_window is None:
        raise CaptureError("window_not_found", "The selected Pixelmator window is not available to ScreenCaptureKit.", {"pid": pid, "window_id": window_id})

    frame = _objc_value(selected_window, "frame", None)
    try:
        frame_width = float(frame.size.width)
        frame_height = float(frame.size.height)
    except Exception:
        frame_width = frame_height = float(max_dimension)
    max_dimension = max(128, min(int(max_dimension), 2048))
    source_max = max(frame_width, frame_height, 1.0)
    scale = min(1.0, max_dimension / source_max)
    width = max(1, int(round(frame_width * scale)))
    height = max(1, int(round(frame_height * scale)))

    try:
        content_filter = content_filter_type.alloc().initWithDesktopIndependentWindow_(selected_window)
        configuration = stream_configuration.alloc().init()
        configuration.setWidth_(width)
        configuration.setHeight_(height)
        configuration.setScalesToFit_(True)
        configuration.setPreservesAspectRatio_(True)
        configuration.setIgnoreShadowsSingleWindow_(True)
        configuration.setShowsCursor_(False)
    except Exception as exc:
        raise CaptureError("capture_unavailable", "Could not configure a window-only ScreenCaptureKit capture.", {"reason": str(exc)}) from exc

    capture_fn = getattr(screenshot_manager, "captureImageWithFilter_configuration_completionHandler_", None)
    if capture_fn is None:
        raise CaptureError("capture_unavailable", "This ScreenCaptureKit bridge does not expose single-frame window capture.")
    cg_image, error = _await_callback(lambda completion: capture_fn(content_filter, configuration, completion))
    if error is not None:
        reason = str(error)
        raise CaptureError("capture_failed", "ScreenCaptureKit could not capture the selected Pixelmator window.", {"native_error": reason})
    if cg_image is None:
        raise CaptureError("capture_failed", "ScreenCaptureKit returned no image for the selected Pixelmator window.")
    png = _png_bytes(cg_image)
    actual_width = int(_objc_value(cg_image, "width", width))
    actual_height = int(_objc_value(cg_image, "height", height))
    return {
        "png_base64": base64.b64encode(png).decode("ascii"),
        "width": actual_width,
        "height": actual_height,
        "mime_type": "image/png",
        "description": "A ScreenCaptureKit image containing only the selected Pixelmator Pro window.",
    }

