"""PID-scoped Accessibility observations and guarded actions."""

from __future__ import annotations

import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..target import AppTarget
from .runtime import (
    RunningApp,
    accessibility_permission,
    app_process_by_pid,
    frontmost_application,
    gui_session_state,
    running_target,
)


OBSERVATION_TTL_SECONDS = 30.0
MAX_AX_DEPTH = 8
MAX_AX_VALUE_LENGTH = 600


class NativeUIError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


@dataclass(slots=True)
class UIObservation:
    observation_id: str
    target_path: str
    bundle_id: str
    pid: int
    window_id: int
    title: str
    document_id: str | None
    bounds: dict[str, float]
    sheet_identity: str | None
    observed_at: float
    captured: bool
    scale_x: float
    scale_y: float
    app_element: Any = field(repr=False)
    window_element: Any = field(repr=False)
    element_ids: dict[str, Any] = field(repr=False)
    tree: dict[str, object] = field(repr=False)
    image: dict[str, object] | None = None


_OBSERVATIONS: dict[str, UIObservation] = {}
_OBSERVATION_LOCK = threading.RLock()


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise NativeUIError("unsupported_platform", "Accessibility control is available only on macOS.", {"platform": sys.platform})


def _frameworks() -> tuple[Any, Any]:
    _require_macos()
    try:
        import ApplicationServices as AS
        import Quartz
    except ImportError as exc:  # pragma: no cover - Mac dependency only
        raise NativeUIError(
            "ui_backend_unavailable",
            "The optional PyObjC Accessibility backend is unavailable. Install the macOS extra.",
        ) from exc
    return AS, Quartz


def _ax_constant(AS: Any, name: str) -> str:
    return str(getattr(AS, name, name.removeprefix("kAX").removesuffix("Attribute")))


def _tuple_result(value: Any) -> tuple[int | None, Any]:
    if isinstance(value, tuple):
        if len(value) >= 2:
            try:
                return int(value[0]), value[1]
            except (TypeError, ValueError):
                return None, value[-1]
    return None, value


def _ax_error_code(value: Any) -> int | None:
    if isinstance(value, tuple) and value:
        try:
            return int(value[0])
        except (TypeError, ValueError):
            return None
    if isinstance(value, int):
        return int(value)
    return None


def _as_sequence(value: Any) -> list[Any]:
    """Convert CFArray/NSArray proxies without relying on their Python type."""
    if value is None or isinstance(value, (str, bytes, bytearray)):
        return []
    try:
        return list(value)
    except (TypeError, ValueError):
        return []


def _as_mapping(value: Any) -> dict[str, Any]:
    """Convert CFDictionary/NSDictionary proxies without isinstance(dict)."""
    if value is None:
        return {}
    try:
        items = value.items()
        return {str(key): item for key, item in items}
    except Exception:
        try:
            return {str(key): value[key] for key in value.keys()}
        except Exception:
            try:
                return dict(value)
            except Exception:
                return {}


def _copy_attr(AS: Any, element: Any, attr: str, default: Any = None) -> Any:
    try:
        fn = AS.AXUIElementCopyAttributeValue
        try:
            returned = fn(element, attr, None)
        except TypeError:
            returned = fn(element, attr)
        error, value = _tuple_result(returned)
        if error not in (None, 0):
            return default
        return value if value is not None else default
    except Exception:
        return default


def _copy_actions(AS: Any, element: Any) -> list[str]:
    try:
        returned = AS.AXUIElementCopyActionNames(element, None)
        error, actions = _tuple_result(returned)
        if error not in (None, 0) or actions is None:
            return []
        return [str(action) for action in _as_sequence(actions)]
    except Exception:
        return []


def _perform(AS: Any, element: Any, action_name: str) -> None:
    try:
        result = AS.AXUIElementPerformAction(element, action_name)
        error = _ax_error_code(result)
        if error not in (None, 0):
            if error == getattr(AS, "kAXErrorNotTrusted", -25211):
                raise NativeUIError("permission_denied", "macOS denied Accessibility control for this client.", {"required_permission": "accessibility"})
            raise NativeUIError("stale_observation", "The Accessibility element is no longer available; observe again.", {"ax_error": error})
    except NativeUIError:
        raise
    except Exception as exc:
        raise NativeUIError("action_failed", "Accessibility could not perform the requested action.", {"reason": str(exc)}) from exc


def _set_value(AS: Any, element: Any, value: str) -> None:
    try:
        result = AS.AXUIElementSetAttributeValue(element, _ax_constant(AS, "kAXValueAttribute"), value)
        error = _ax_error_code(result)
        if error not in (None, 0):
            if error == getattr(AS, "kAXErrorNotTrusted", -25211):
                raise NativeUIError("permission_denied", "macOS denied Accessibility control for this client.", {"required_permission": "accessibility"})
            raise NativeUIError("action_failed", "The selected Accessibility element does not accept a value.", {"ax_error": error})
    except NativeUIError:
        raise
    except Exception as exc:
        raise NativeUIError("action_failed", "Accessibility could not set the element value.", {"reason": str(exc)}) from exc


def _ax_value_point(AS: Any, value: Any) -> tuple[float, float] | None:
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        try:
            return float(value[0]), float(value[1])
        except (TypeError, ValueError):
            pass
    try:
        if hasattr(value, "pointValue"):
            point = value.pointValue()
            return float(point.x), float(point.y)
    except Exception:
        pass
    try:
        fn = getattr(AS, "AXValueGetValue")
        point_type = getattr(AS, "kAXValueCGPointType")
        returned = fn(value, point_type, None)
        ok, point = _tuple_result(returned)
        if point is not None:
            if hasattr(point, "x"):
                return float(point.x), float(point.y)
            if isinstance(point, (tuple, list)) and len(point) >= 2:
                return float(point[0]), float(point[1])
    except Exception:
        pass
    return None


def _ax_value_size(AS: Any, value: Any) -> tuple[float, float] | None:
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        try:
            return float(value[0]), float(value[1])
        except (TypeError, ValueError):
            pass
    try:
        if hasattr(value, "sizeValue"):
            size = value.sizeValue()
            return float(size.width), float(size.height)
    except Exception:
        pass
    try:
        fn = getattr(AS, "AXValueGetValue")
        size_type = getattr(AS, "kAXValueCGSizeType")
        returned = fn(value, size_type, None)
        _, size = _tuple_result(returned)
        if size is not None:
            if hasattr(size, "width"):
                return float(size.width), float(size.height)
            if isinstance(size, (tuple, list)) and len(size) >= 2:
                return float(size[0]), float(size[1])
    except Exception:
        pass
    return None


def _window_list(Quartz: Any) -> list[dict[str, Any]]:
    try:
        info = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly,
            Quartz.kCGNullWindowID,
        ) or []
    except Exception:
        return []
    return [mapped for mapped in (_as_mapping(item) for item in _as_sequence(info)) if mapped]


def _cg_bounds(window_info: dict[str, Any]) -> dict[str, float] | None:
    bounds = _as_mapping(window_info.get("kCGWindowBounds"))
    if not bounds:
        return None
    try:
        x = float(bounds.get("X", 0))
        y = float(bounds.get("Y", 0))
        width = float(bounds.get("Width", 0))
        height = float(bounds.get("Height", 0))
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return {"x": x, "y": y, "width": width, "height": height}


def _label_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        text = str(value)
    else:
        try:
            text = str(value)
        except Exception:
            text = ""
    return text[:MAX_AX_VALUE_LENGTH]


def _build_node(
    AS: Any,
    element: Any,
    ids: dict[str, Any],
    counter: list[int],
    limit: int,
    depth: int,
) -> dict[str, object] | None:
    if counter[0] >= limit or depth > MAX_AX_DEPTH:
        return None
    counter[0] += 1
    element_id = f"e{counter[0]}"
    ids[element_id] = element
    role = _label_value(_copy_attr(AS, element, _ax_constant(AS, "kAXRoleAttribute"), "unknown"))
    title = _label_value(_copy_attr(AS, element, _ax_constant(AS, "kAXTitleAttribute"), ""))
    description = _label_value(_copy_attr(AS, element, _ax_constant(AS, "kAXDescriptionAttribute"), ""))
    help_text = _label_value(_copy_attr(AS, element, _ax_constant(AS, "kAXHelpAttribute"), ""))
    value = _copy_attr(AS, element, _ax_constant(AS, "kAXValueAttribute"), None)
    sequence_value = _as_sequence(value)
    if sequence_value:
        value = [_label_value(item) for item in sequence_value[:32]]
    elif not isinstance(value, (str, int, float, bool)):
        value = None
    elif isinstance(value, str):
        value = value[:MAX_AX_VALUE_LENGTH]
    label = title or description or help_text or (str(value)[:160] if isinstance(value, str) else "")
    enabled = _copy_attr(AS, element, _ax_constant(AS, "kAXEnabledAttribute"), None)
    node: dict[str, object] = {
        "element_id": element_id,
        "role": role,
        "label": label,
        "title": title,
        "description": description,
        "value": value,
        # PyObjC may bridge NSNumber/CFBoolean as objects that are not Python
        # bool instances. Preserve an unknown value only when AX returned nil.
        "enabled": bool(enabled) if enabled is not None else None,
        "actions": _copy_actions(AS, element),
        "children": [],
    }
    children = _copy_attr(AS, element, _ax_constant(AS, "kAXChildrenAttribute"), [])
    children = _as_sequence(children)
    child_nodes = node["children"]
    assert isinstance(child_nodes, list)
    for child in children:
        if counter[0] >= limit:
            break
        child_node = _build_node(AS, child, ids, counter, limit, depth + 1)
        if child_node is not None:
            child_nodes.append(child_node)
    return node


def _sheet_identity(AS: Any, window_element: Any) -> str | None:
    sheets = _copy_attr(AS, window_element, _ax_constant(AS, "kAXSheetsAttribute"), [])
    sheets = _as_sequence(sheets)
    if not sheets:
        return None
    labels = []
    for sheet in sheets[:4]:
        label = _label_value(_copy_attr(AS, sheet, _ax_constant(AS, "kAXTitleAttribute"), ""))
        role = _label_value(_copy_attr(AS, sheet, _ax_constant(AS, "kAXRoleAttribute"), "sheet"))
        labels.append(f"{role}:{label}")
    return "|".join(labels)


def _window_identity(
    AS: Any,
    Quartz: Any,
    pid: int,
    app_element: Any,
) -> tuple[Any, int, str, dict[str, float], str | None, str | None]:
    windows = _copy_attr(AS, app_element, _ax_constant(AS, "kAXWindowsAttribute"), [])
    windows = _as_sequence(windows)
    if not windows:
        raise NativeUIError("no_window", "Pixelmator Pro has no accessible document window.")
    main_window = _copy_attr(AS, app_element, _ax_constant(AS, "kAXMainWindowAttribute"), None)
    focused_window = _copy_attr(AS, app_element, _ax_constant(AS, "kAXFocusedWindowAttribute"), None)
    selected = main_window if main_window is not None else focused_window if focused_window is not None else windows[0]

    title = _label_value(_copy_attr(AS, selected, _ax_constant(AS, "kAXTitleAttribute"), ""))
    position = _ax_value_point(AS, _copy_attr(AS, selected, _ax_constant(AS, "kAXPositionAttribute"), None))
    size = _ax_value_size(AS, _copy_attr(AS, selected, _ax_constant(AS, "kAXSizeAttribute"), None))
    ax_window_id = _copy_attr(AS, selected, "AXWindowNumber", None)
    try:
        ax_window_id = int(ax_window_id) if ax_window_id is not None else None
    except (TypeError, ValueError):
        ax_window_id = None

    candidates = []
    for window_info in _window_list(Quartz):
        try:
            if int(window_info.get("kCGWindowOwnerPID", -1)) != int(pid):
                continue
            if int(window_info.get("kCGWindowLayer", 0)) != 0:
                continue
            bounds = _cg_bounds(window_info)
            if bounds is None:
                continue
            window_id = int(window_info.get("kCGWindowNumber", -1))
            window_title = str(window_info.get("kCGWindowName", "") or "")
            score = 0.0
            if ax_window_id is not None and window_id == ax_window_id:
                score += 100000
            if title and window_title == title:
                score += 10000
            if position and size:
                ax_x, ax_y = position
                ax_width, ax_height = size
                score -= abs(bounds["x"] - ax_x) + abs(bounds["y"] - ax_y)
                score -= abs(bounds["width"] - ax_width) + abs(bounds["height"] - ax_height)
            score += bounds["width"] * bounds["height"] / 1000000
            candidates.append((score, window_id, window_title, bounds))
        except (TypeError, ValueError):
            continue
    if not candidates:
        raise NativeUIError("window_not_found", "Could not match the Pixelmator Accessibility window to a native window ID.")

    matches = []
    if ax_window_id is not None:
        matches = [candidate for candidate in candidates if candidate[1] == ax_window_id]
        if len(matches) > 1:
            raise NativeUIError("ambiguous_window", "Accessibility returned a window number that matches multiple native windows.")
    if not matches and position and size:
        ax_x, ax_y = position
        ax_width, ax_height = size
        matches = [
            candidate
            for candidate in candidates
            if abs(candidate[3]["x"] - ax_x) <= 3
            and abs(candidate[3]["y"] - ax_y) <= 3
            and abs(candidate[3]["width"] - ax_width) <= 3
            and abs(candidate[3]["height"] - ax_height) <= 3
        ]
    if not matches and title:
        matches = [candidate for candidate in candidates if candidate[2] and candidate[2] == title]
    if len(matches) > 1:
        raise NativeUIError("ambiguous_window", "More than one native window matches the selected Accessibility window.", {"title": title})
    if len(matches) == 0:
        raise NativeUIError("window_not_found", "The selected Accessibility window could not be matched uniquely to a native window ID.", {"title": title})
    _, window_id, window_title, bounds = matches[0]
    document_id = _label_value(_copy_attr(AS, selected, "AXDocument", "")) or None
    return selected, window_id, title or window_title, bounds, _sheet_identity(AS, selected), document_id


def _make_tree(AS: Any, app_element: Any, window_element: Any, limit: int) -> tuple[dict[str, object], dict[str, Any]]:
    ids: dict[str, Any] = {}
    counter = [0]
    root_id = f"e{counter[0] + 1}"
    ids[root_id] = app_element
    counter[0] += 1
    root: dict[str, object] = {
        "element_id": root_id,
        "role": _label_value(_copy_attr(AS, app_element, _ax_constant(AS, "kAXRoleAttribute"), "AXApplication")),
        "label": _label_value(_copy_attr(AS, app_element, _ax_constant(AS, "kAXTitleAttribute"), "Pixelmator Pro")),
        "children": [],
    }
    children = root["children"]
    assert isinstance(children, list)
    menu_bar = _copy_attr(AS, app_element, _ax_constant(AS, "kAXMenuBarAttribute"), None)
    if menu_bar is not None and counter[0] < limit:
        menu_node = _build_node(AS, menu_bar, ids, counter, limit, 1)
        if menu_node:
            menu_node["tree_kind"] = "menu_bar"
            children.append(menu_node)
    if counter[0] < limit:
        window_node = _build_node(AS, window_element, ids, counter, limit, 1)
        if window_node:
            window_node["tree_kind"] = "window"
            children.append(window_node)
    return root, ids


def _clean_expired(now: float) -> None:
    expired = [key for key, observation in _OBSERVATIONS.items() if now - observation.observed_at > OBSERVATION_TTL_SECONDS]
    for key in expired:
        _OBSERVATIONS.pop(key, None)


def observe_window(target: AppTarget, *, capture: bool = False, max_tree_nodes: int = 120) -> dict[str, object]:
    _require_macos()
    permission = accessibility_permission()
    if permission != "granted":
        raise NativeUIError(
            "permission_denied" if permission == "denied" else "permission_unknown",
            "Accessibility permission is required to inspect Pixelmator Pro controls. Grant it to the host running this server in System Settings > Privacy & Security > Accessibility.",
            {"required_permission": "accessibility", "state": permission},
        )
    session_state, locked = gui_session_state()
    if session_state == "locked" or locked is True:
        raise NativeUIError("locked_session", "The macOS session is locked. Unlock it before observing the Pixelmator window.")
    if session_state == "unavailable":
        raise NativeUIError("gui_session_unavailable", "No logged-in macOS GUI session is available.")
    if session_state == "unknown" or locked is not False:
        raise NativeUIError("gui_session_unknown", "The current macOS GUI session could not be verified; UI observation is disabled until it can be checked.")

    processes = running_target(target.path, target.bundle_id)
    if len(processes) != 1:
        if not processes:
            raise NativeUIError("target_not_running", "The selected standalone Pixelmator Pro app is not running.", {"path": str(target.path)})
        raise NativeUIError("ambiguous_process", "More than one process is running from the selected Pixelmator Pro installation.", {"processes": [item.as_dict() for item in processes]})
    process = processes[0]
    AS, Quartz = _frameworks()
    try:
        app_element = AS.AXUIElementCreateApplication(process.pid)
        window_element, window_id, title, bounds, sheet, document_id = _window_identity(AS, Quartz, process.pid, app_element)
    except NativeUIError:
        raise
    except Exception as exc:
        raise NativeUIError("ax_query_failed", "Could not inspect the Pixelmator Accessibility tree.", {"reason": str(exc)}) from exc

    tree, ids = _make_tree(AS, app_element, window_element, max(1, min(int(max_tree_nodes), 500)))
    observation_id = secrets.token_urlsafe(18)
    observation = UIObservation(
        observation_id=observation_id,
        target_path=str(target.path.resolve(strict=False)),
        bundle_id=target.bundle_id,
        pid=process.pid,
        window_id=window_id,
        title=title,
        document_id=document_id,
        bounds=bounds,
        sheet_identity=sheet,
        observed_at=time.monotonic(),
        captured=False,
        scale_x=1.0,
        scale_y=1.0,
        app_element=app_element,
        window_element=window_element,
        element_ids=ids,
        tree=tree,
    )

    image_value: dict[str, object] | None = None
    if capture:
        from .capture import capture_window

        image_value = capture_window(process.pid, window_id, max_dimension=1280)
        image_width = int(image_value["width"])
        image_height = int(image_value["height"])
        observation.captured = True
        observation.scale_x = image_width / max(1.0, bounds["width"])
        observation.scale_y = image_height / max(1.0, bounds["height"])
        observation.image = image_value

    with _OBSERVATION_LOCK:
        _clean_expired(time.monotonic())
        _OBSERVATIONS[observation_id] = observation

    frontmost = frontmost_application()
    focused = bool(frontmost and frontmost.pid == process.pid and frontmost.path and os.path.normcase(frontmost.path) == os.path.normcase(str(target.path.resolve(strict=False))))
    result: dict[str, object] = {
        "observation_id": observation_id,
        "target": {"path": str(target.path), "bundle_id": target.bundle_id, "pid": process.pid},
        "window": {
            "id": window_id,
            "title": title,
            "document_id": document_id,
            "bounds": bounds,
            "content_rect": {"x": 0.0, "y": 0.0, "width": bounds["width"], "height": bounds["height"]},
            "scale": {"x": observation.scale_x, "y": observation.scale_y},
            "sheet": sheet,
            "modal_dialog": sheet is not None,
        },
        "focused": focused,
        "expires_in_seconds": OBSERVATION_TTL_SECONDS,
        "ax_tree": tree,
        "permissions": {"accessibility": permission, "screen_recording": "unknown"},
    }
    if image_value is not None:
        result["image"] = image_value
    return result


def get_observation(observation_id: str) -> UIObservation:
    now = time.monotonic()
    with _OBSERVATION_LOCK:
        _clean_expired(now)
        observation = _OBSERVATIONS.get(observation_id)
    if observation is None:
        raise NativeUIError("stale_observation", "This observation has expired or is unknown. Observe again before acting.")
    return observation


def _consume_observation(observation_id: str) -> None:
    with _OBSERVATION_LOCK:
        _OBSERVATIONS.pop(observation_id, None)


def _current_window(observation: UIObservation) -> tuple[Any, dict[str, float], str | None]:
    processes = running_target(observation.target_path, observation.bundle_id)
    if len(processes) != 1 or processes[0].pid != observation.pid:
        raise NativeUIError("target_changed", "The Pixelmator process changed after this observation. Observe again.")
    AS, Quartz = _frameworks()
    app_element = AS.AXUIElementCreateApplication(observation.pid)
    window_element, window_id, title, bounds, sheet, document_id = _window_identity(AS, Quartz, observation.pid, app_element)
    if window_id != observation.window_id:
        raise NativeUIError("stale_observation", "The selected Pixelmator window changed. Observe again before acting.")
    if any(abs(bounds[key] - observation.bounds[key]) > 2 for key in ("x", "y", "width", "height")):
        raise NativeUIError("stale_observation", "The Pixelmator window moved or resized after this observation. Observe again before acting.")
    if sheet != observation.sheet_identity:
        raise NativeUIError("modal_dialog", "A dialog or sheet appeared or changed after this observation. Observe again before acting.", {"previous_sheet": observation.sheet_identity, "current_sheet": sheet})
    if document_id != observation.document_id:
        raise NativeUIError("stale_observation", "The selected Pixelmator document changed after this observation. Observe again before acting.", {"previous_document_id": observation.document_id, "current_document_id": document_id})
    if observation.title and title != observation.title:
        raise NativeUIError(
            "stale_observation",
            "The selected Pixelmator document window title changed after this observation. Observe again before acting.",
            {"previous_title": observation.title, "current_title": title},
        )
    return window_element, bounds, sheet


def _guard_focus(observation: UIObservation) -> tuple[Any, dict[str, float], str | None]:
    _require_macos()
    session_state, locked = gui_session_state()
    if session_state == "locked" or locked is True:
        raise NativeUIError("locked_session", "The macOS session locked after this observation.")
    if session_state in {"unknown", "unavailable"} or locked is not False:
        raise NativeUIError("gui_session_unknown", "The macOS GUI session could not be verified after this observation.")
    frontmost = frontmost_application()
    if not frontmost or frontmost.pid != observation.pid or not frontmost.path or os.path.normcase(frontmost.path) != os.path.normcase(observation.target_path):
        raise NativeUIError("focus_lost", "Pixelmator Pro is no longer the foreground app. Observe again after restoring focus.")
    return _current_window(observation)


def _find_labeled_element(AS: Any, root: Any, label: str, *, max_depth: int = 8) -> Any | None:
    visited = 0
    matches: list[Any] = []

    def walk(node: Any, depth: int) -> None:
        nonlocal visited
        if depth > max_depth or visited > 1500:
            return
        visited += 1
        values = [
            _copy_attr(AS, node, _ax_constant(AS, "kAXTitleAttribute"), ""),
            _copy_attr(AS, node, _ax_constant(AS, "kAXDescriptionAttribute"), ""),
            _copy_attr(AS, node, _ax_constant(AS, "kAXHelpAttribute"), ""),
        ]
        if any(_label_value(value).casefold() == label.casefold() for value in values):
            matches.append(node)
            return
        children = _as_sequence(_copy_attr(AS, node, _ax_constant(AS, "kAXChildrenAttribute"), []))
        for child in children:
            walk(child, depth + 1)

    walk(root, 0)
    if len(matches) > 1:
        raise NativeUIError("ambiguous_selector", "More than one Accessibility element matches this menu label.", {"label": label})
    return matches[0] if matches else None


def _select_menu_path(AS: Any, observation: UIObservation, path: list[str]) -> dict[str, object]:
    menu_bar = _copy_attr(AS, observation.app_element, _ax_constant(AS, "kAXMenuBarAttribute"), None)
    if menu_bar is None:
        raise NativeUIError("element_not_found", "Pixelmator Pro did not expose an Accessibility menu bar.")
    current_root = menu_bar
    selected: Any | None = None
    menu_opened = False
    for index, label in enumerate(path):
        selected = _find_labeled_element(AS, current_root, label)
        if selected is None:
            if menu_opened:
                raise NativeUIError(
                    "outcome_unknown",
                    "A parent menu was opened, but the requested item was not found. Observe the current window before retrying.",
                    {"menu_path": path, "missing_label": label},
                )
            raise NativeUIError("element_not_found", "A requested menu item was not found.", {"menu_path": path, "missing_label": label})
        enabled = _copy_attr(AS, selected, _ax_constant(AS, "kAXEnabledAttribute"), True)
        if enabled is not None and not bool(enabled):
            raise NativeUIError("action_failed", "The requested menu item is disabled.", {"menu_path": path, "disabled_label": label})
        try:
            _guard_focus(observation)
        except NativeUIError as exc:
            if menu_opened:
                raise NativeUIError(
                    "outcome_unknown",
                    "Focus or window state changed after a parent menu opened. Observe the current window before retrying.",
                    {"menu_path": path, "reason": exc.message},
                ) from exc
            raise
        if index < len(path) - 1:
            try:
                _perform(AS, selected, "AXPress")
            except NativeUIError as exc:
                raise NativeUIError(
                    "outcome_unknown",
                    "Menu navigation was attempted. Observe the current window before retrying.",
                    {"menu_path": path, "failed_label": label, "reason": exc.message},
                ) from exc
            menu_opened = True
            time.sleep(0.12)
            current_root = selected
        else:
            try:
                _perform(AS, selected, "AXPress")
            except NativeUIError as exc:
                raise NativeUIError(
                    "outcome_unknown",
                    "The requested menu item was pressed but its result is uncertain. Observe the current window before retrying.",
                    {"menu_path": path, "failed_label": label, "reason": exc.message},
                ) from exc
    return {"menu_path": path, "selected": path[-1] if path else ""}


def _validate_expected(expected: object, tree: dict[str, object], window_value: object) -> bool:
    if expected is None:
        return False
    if not hasattr(expected, "get"):
        raise NativeUIError("invalid_expected", "Expected postcondition must be an object.")
    kind = str(expected.get("kind", ""))
    if kind == "window_title_contains":
        window_title = str(window_value.get("title", "")) if hasattr(window_value, "get") else ""
        wanted = str(expected.get("value", ""))
        return wanted.casefold() in window_title.casefold()
    if kind == "sheet_visible":
        sheet = window_value.get("sheet") if hasattr(window_value, "get") else None
        wanted = str(expected.get("value", ""))
        return sheet is not None and (not wanted or wanted.casefold() in str(sheet).casefold())
    if kind == "element_exists":
        wanted_label = str(expected.get("label", "")).casefold()
        wanted_role = str(expected.get("role", "")).casefold()

        def contains(node: object) -> bool:
            if not hasattr(node, "get"):
                return False
            label = str(node.get("label", "")).casefold()
            role = str(node.get("role", "")).casefold()
            if (not wanted_label or label == wanted_label) and (not wanted_role or role == wanted_role):
                return True
            return any(contains(child) for child in _as_sequence(node.get("children", [])))

        return contains(tree)
    if kind == "menu_item_enabled":
        menu_path = expected.get("menu_path")
        menu_path = _as_sequence(menu_path)
        if not menu_path or not all(isinstance(item, str) for item in menu_path):
            raise NativeUIError("invalid_expected", "menu_item_enabled requires a menu_path list.")
        current: object = tree
        for label in menu_path:
            if not hasattr(current, "get"):
                return False
            children = _as_sequence(current.get("children", []))
            matches = [
                child
                for child in children
                if hasattr(child, "get")
                and str(child.get("label", "")).casefold() == label.casefold()
            ]
            # Matching only the final label could confirm an unrelated menu
            # item with the same name. Every path segment must be unique.
            if len(matches) != 1:
                return False
            current = matches[0]
        return hasattr(current, "get") and current.get("enabled") is True
    raise NativeUIError("invalid_expected", "Unsupported UI postcondition kind.", {"kind": kind})


def _validate_expected_schema(expected: object) -> None:
    if expected is None:
        return
    if not hasattr(expected, "get"):
        raise NativeUIError("invalid_expected", "Expected postcondition must be an object.")
    kind_value = expected.get("kind")
    if not isinstance(kind_value, str) or not kind_value:
        raise NativeUIError("invalid_expected", "Expected postcondition requires a string kind.")
    kind = kind_value
    if kind in {"window_title_contains", "sheet_visible"}:
        extra = set(expected.keys()) - {"kind", "value"}
        if extra:
            raise NativeUIError("invalid_expected", "Unexpected fields in UI postcondition.", {"fields": sorted(str(item) for item in extra)})
        if "value" in expected and not isinstance(expected.get("value"), str):
            raise NativeUIError("invalid_expected", f"{kind} value must be a string.")
        if kind == "window_title_contains" and not expected.get("value", "").strip():
            raise NativeUIError("invalid_expected", "window_title_contains requires a non-empty value.")
        return
    if kind == "element_exists":
        extra = set(expected.keys()) - {"kind", "label", "role"}
        if extra:
            raise NativeUIError("invalid_expected", "Unexpected fields in UI postcondition.", {"fields": sorted(str(item) for item in extra)})
        if "label" in expected and not isinstance(expected.get("label"), str):
            raise NativeUIError("invalid_expected", "element_exists label must be a string.")
        if "role" in expected and not isinstance(expected.get("role"), str):
            raise NativeUIError("invalid_expected", "element_exists role must be a string.")
        if not expected.get("label") and not expected.get("role"):
            raise NativeUIError("invalid_expected", "element_exists requires a label or role.")
        return
    if kind == "menu_item_enabled":
        extra = set(expected.keys()) - {"kind", "menu_path"}
        if extra:
            raise NativeUIError("invalid_expected", "Unexpected fields in UI postcondition.", {"fields": sorted(str(item) for item in extra)})
        path = _as_sequence(expected.get("menu_path"))
        if not path or not all(isinstance(item, str) and item.strip() for item in path):
            raise NativeUIError("invalid_expected", "menu_item_enabled requires a menu_path list.")
        return
    raise NativeUIError("invalid_expected", "Unsupported UI postcondition kind.", {"kind": kind})


def _refresh_observation(observation: UIObservation) -> dict[str, object]:
    result = observe_window(
        AppTarget(
            path=Path(observation.target_path),
            bundle_id=observation.bundle_id,
            version=None,
            build=None,
            edition="standalone",
            name="Pixelmator Pro",
            evidence=("cached_verified_target",),
        ),
        capture=observation.captured,
        max_tree_nodes=160,
    )
    return result


def _normalized_screen_point(observation: UIObservation, point: dict[str, object]) -> tuple[float, float]:
    try:
        nx = float(point["x"])
        ny = float(point["y"])
    except (KeyError, TypeError, ValueError) as exc:
        raise NativeUIError("invalid_point", "Pointer coordinates must contain normalized x and y values.") from exc
    if not (0 <= nx <= 1 and 0 <= ny <= 1):
        raise NativeUIError("invalid_point", "Pointer coordinates must be between 0 and 1.")
    x = observation.bounds["x"] + nx * observation.bounds["width"]
    y = observation.bounds["y"] + ny * observation.bounds["height"]
    return x, y


def _guard_screen_point(AS: Any, Quartz: Any, observation: UIObservation, x: float, y: float) -> tuple[float, float]:
    _guard_focus(observation)
    for window_info in _window_list(Quartz):
        try:
            bounds = _cg_bounds(window_info)
            if bounds is None or float(window_info.get("kCGWindowAlpha", 1.0)) <= 0.01:
                continue
            if not (bounds["x"] <= x <= bounds["x"] + bounds["width"] and bounds["y"] <= y <= bounds["y"] + bounds["height"]):
                continue
            top_pid = int(window_info.get("kCGWindowOwnerPID", -1))
            top_id = int(window_info.get("kCGWindowNumber", -1))
            if top_pid != observation.pid or top_id != observation.window_id:
                raise NativeUIError("window_obscured", "Another window is above the Pixelmator window at that point.", {"top_window_id": top_id, "top_pid": top_pid})
            return x, y
        except NativeUIError:
            raise
        except (TypeError, ValueError):
            continue
    raise NativeUIError("pointer_outside_window", "The pointer point is not inside the selected on-screen Pixelmator window.")


def _snapshot_after_action(observation: UIObservation, expected: object, action_result: dict[str, object]) -> dict[str, object]:
    try:
        refreshed = _refresh_observation(observation)
    except Exception as exc:
        raise NativeUIError(
            "outcome_unknown",
            "The action was sent, but the Pixelmator window could not be observed afterwards. Inspect it before retrying.",
            {"action": action_result.get("action"), "reason": str(exc)},
        ) from exc
    new_tree = refreshed.get("ax_tree")
    window_value = refreshed.get("window")
    refreshed_target = refreshed.get("target")
    try:
        identity_matches = (
            hasattr(refreshed_target, "get")
            and int(refreshed_target.get("pid", -1)) == observation.pid
            and hasattr(window_value, "get")
            and int(window_value.get("id", -1)) == observation.window_id
            and window_value.get("document_id") == observation.document_id
            and (observation.document_id is not None or window_value.get("title") == observation.title)
        )
    except (TypeError, ValueError):
        identity_matches = False
    if not identity_matches:
        raise NativeUIError(
            "outcome_unknown",
            "The action was sent, but the selected app, window, or document changed before verification. Inspect the fresh observation before retrying.",
            {"action": action_result.get("action"), "observation_id": refreshed.get("observation_id"), "observation": refreshed},
        )
    verified = _validate_expected(expected, new_tree, window_value) if hasattr(new_tree, "get") else False
    result = {
        **action_result,
        "verified": verified,
        "observation_id": refreshed.get("observation_id"),
        "observation": refreshed,
    }
    if expected is not None and not verified:
        raise NativeUIError(
            "outcome_unknown",
            "The action was sent, but its expected postcondition was not observed. Inspect the fresh observation before retrying.",
            {"action": action_result.get("action"), "expected": expected, "observation_id": refreshed.get("observation_id"), "observation": refreshed},
        )
    return result


def act_on_observation(target: AppTarget, params: dict[str, object]) -> dict[str, object]:
    _require_macos()
    permission = accessibility_permission()
    if permission != "granted":
        raise NativeUIError("permission_denied", "Accessibility permission is required to control Pixelmator Pro.", {"required_permission": "accessibility", "state": permission})
    observation_id = str(params.get("observation_id", ""))
    observation = get_observation(observation_id)
    if os.path.normcase(observation.target_path) != os.path.normcase(str(target.path.resolve(strict=False))) or observation.bundle_id != target.bundle_id:
        raise NativeUIError("stale_observation", "The observation belongs to a different Pixelmator installation.")
    _validate_expected_schema(params.get("expected"))
    action = str(params.get("action", ""))
    if action not in {"press", "select_menu", "set_value", "click", "drag"}:
        raise NativeUIError("invalid_action", "Unsupported Accessibility action.", {"action": action})
    if action == "press" and not isinstance(params.get("element_id"), str):
        raise NativeUIError("invalid_value", "press requires an element_id.")
    if action == "set_value" and (not isinstance(params.get("element_id"), str) or not isinstance(params.get("value"), str)):
        raise NativeUIError("invalid_value", "set_value requires an element_id and string value.")
    if action == "select_menu":
        menu_path_value = params.get("menu_path")
        element_id_value = params.get("element_id")
        if menu_path_value is not None:
            menu_path = _as_sequence(menu_path_value)
            if not menu_path or not all(isinstance(item, str) and item.strip() for item in menu_path):
                raise NativeUIError("invalid_value", "select_menu requires a non-empty menu_path list.")
        elif not isinstance(element_id_value, str):
            raise NativeUIError("invalid_value", "select_menu requires a menu_path or element_id.")
    if action == "click" and not hasattr(params.get("point"), "get"):
        raise NativeUIError("invalid_point", "click requires a normalized point.")
    if action == "drag" and (not hasattr(params.get("start"), "get") or not hasattr(params.get("end"), "get")):
        raise NativeUIError("invalid_point", "drag requires normalized start and end points.")
    _guard_focus(observation)
    AS, Quartz = _frameworks()
    action_result: dict[str, object] = {"action": action, "target_pid": observation.pid, "window_id": observation.window_id}

    if action == "press":
        element_id = str(params.get("element_id", ""))
        element = observation.element_ids.get(element_id)
        if element is None:
            raise NativeUIError("stale_observation", "The element id is not part of this observation.")
        _consume_observation(observation_id)
        _perform(AS, element, "AXPress")
        action_result["element_id"] = element_id
    elif action == "set_value":
        element_id = str(params.get("element_id", ""))
        element = observation.element_ids.get(element_id)
        if element is None:
            raise NativeUIError("stale_observation", "The element id is not part of this observation.")
        value = params.get("value")
        if not isinstance(value, str):
            raise NativeUIError("invalid_value", "set_value requires a string value.")
        if len(value) > 100_000:
            raise NativeUIError("invalid_value", "The requested Accessibility value is too long.")
        _consume_observation(observation_id)
        _set_value(AS, element, value)
        action_result["element_id"] = element_id
    elif action == "select_menu":
        menu_path = _as_sequence(params.get("menu_path"))
        expected = params.get("expected")
        if hasattr(expected, "get") and expected.get("kind") == "menu_item_enabled":
            expected_path = expected.get("menu_path")
            if expected_path != menu_path:
                raise NativeUIError("invalid_expected", "menu_item_enabled menu_path must match the requested action.")
        _consume_observation(observation_id)
        if menu_path:
            action_result.update(_select_menu_path(AS, observation, [str(item) for item in menu_path]))
        else:
            element_id = str(params.get("element_id", ""))
            element = observation.element_ids.get(element_id)
            if element is None:
                raise NativeUIError("stale_observation", "The element id is not part of this observation.")
            _perform(AS, element, "AXPress")
            action_result["element_id"] = element_id
    elif action in {"click", "drag"}:
        if not observation.captured:
            raise NativeUIError("capture_required", "Observe with capture=true before using pointer coordinates.")
        from .pointer import click, drag

        button = str(params.get("button", "left"))
        if button not in {"left", "right"}:
            raise NativeUIError("invalid_value", "Pointer button must be left or right.")
        if action == "click":
            point = params.get("point")
            if not hasattr(point, "get"):
                raise NativeUIError("invalid_point", "click requires a normalized point.")
            x, y = _normalized_screen_point(observation, point)
            _guard_screen_point(AS, Quartz, observation, x, y)
            _consume_observation(observation_id)
            from .pointer import PointerError

            try:
                click(x, y, button=button, pid=observation.pid, before_each=lambda event_x, event_y: _guard_screen_point(AS, Quartz, observation, event_x, event_y))
            except PointerError as exc:
                raise NativeUIError(exc.code, exc.message, exc.details) from exc
            action_result["point"] = point
        else:
            start = params.get("start")
            end = params.get("end")
            if not hasattr(start, "get") or not hasattr(end, "get"):
                raise NativeUIError("invalid_point", "drag requires normalized start and end points.")
            x1, y1 = _normalized_screen_point(observation, start)
            x2, y2 = _normalized_screen_point(observation, end)
            _guard_screen_point(AS, Quartz, observation, x1, y1)
            _guard_screen_point(AS, Quartz, observation, x2, y2)
            _consume_observation(observation_id)
            from .pointer import PointerError

            try:
                drag(x1, y1, x2, y2, button=button, pid=observation.pid, before_each=lambda event_x, event_y: _guard_screen_point(AS, Quartz, observation, event_x, event_y))
            except PointerError as exc:
                raise NativeUIError(exc.code, exc.message, exc.details) from exc
            action_result["start"] = start
            action_result["end"] = end
    else:
        raise NativeUIError("invalid_action", "Unsupported Accessibility action.", {"action": action})

    return _snapshot_after_action(observation, params.get("expected"), action_result)


def window_at_point(x: float, y: float) -> dict[str, object] | None:
    """Return the top visible native window under a screen point."""
    _require_macos()
    _, Quartz = _frameworks()
    for window_info in _window_list(Quartz):
        bounds = _cg_bounds(window_info)
        if bounds is None:
            continue
        if bounds["x"] <= x <= bounds["x"] + bounds["width"] and bounds["y"] <= y <= bounds["y"] + bounds["height"]:
            return {
                "window_id": int(window_info.get("kCGWindowNumber", -1)),
                "pid": int(window_info.get("kCGWindowOwnerPID", -1)),
                "bounds": bounds,
                "title": str(window_info.get("kCGWindowName", "") or ""),
            }
    return None

