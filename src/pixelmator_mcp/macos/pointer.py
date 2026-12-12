"""Low-level guarded mouse events for controls without useful AX actions."""

from __future__ import annotations

import sys
import time
from typing import Callable


class PointerError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


def _quartz():
    if sys.platform != "darwin":
        raise PointerError("unsupported_platform", "Pointer control is available only on macOS.", {"platform": sys.platform})
    try:
        import Quartz
    except ImportError as exc:  # pragma: no cover - Mac dependency only
        raise PointerError("ui_backend_unavailable", "PyObjC Quartz is missing. Install the macOS extra.") from exc
    return Quartz


def _button_types(Quartz, button: str):
    if button == "left":
        return (
            Quartz.kCGMouseButtonLeft,
            Quartz.kCGEventLeftMouseDown,
            Quartz.kCGEventLeftMouseUp,
            Quartz.kCGEventLeftMouseDragged,
        )
    if button == "right":
        return (
            Quartz.kCGMouseButtonRight,
            Quartz.kCGEventRightMouseDown,
            Quartz.kCGEventRightMouseUp,
            Quartz.kCGEventRightMouseDragged,
        )
    raise PointerError("invalid_value", "Pointer button must be left or right.")


def _post(Quartz, event_type: int, x: float, y: float, button_constant: int, *, pid: int | None = None) -> None:
    try:
        if pid is None:
            raise PointerError("pid_required", "Pointer events require a verified target PID.")
        post_to_pid = getattr(Quartz, "CGEventPostToPid", None)
        if post_to_pid is None:
            raise PointerError(
                "pid_scoped_input_unavailable",
                "This PyObjC Quartz build cannot post pointer events to one verified process; pointer input is disabled.",
            )
        event = Quartz.CGEventCreateMouseEvent(None, event_type, (float(x), float(y)), button_constant)
        if event is None:
            raise RuntimeError("CGEventCreateMouseEvent returned no event")
        post_to_pid(int(pid), event)
    except PointerError:
        raise
    except Exception as exc:
        raise PointerError("pointer_event_failed", "macOS could not post the requested pointer event.", {"reason": str(exc)}) from exc


def click(
    x: float,
    y: float,
    *,
    button: str = "left",
    pid: int | None = None,
    before_each: Callable[[float, float], object] | None = None,
) -> None:
    Quartz = _quartz()
    button_constant, down_event, up_event, _ = _button_types(Quartz, button)
    down_attempted = False
    try:
        if before_each:
            before_each(x, y)
        _post(Quartz, Quartz.kCGEventMouseMoved, x, y, button_constant, pid=pid)
        if before_each:
            before_each(x, y)
        down_attempted = True
        _post(Quartz, down_event, x, y, button_constant, pid=pid)
        if before_each:
            before_each(x, y)
        _post(Quartz, up_event, x, y, button_constant, pid=pid)
    except Exception as exc:
        if down_attempted:
            # Whether a failed mouse-down was delivered is uncertain. Always
            # send an up, then make callers inspect before trying another click.
            try:
                _post(Quartz, up_event, x, y, button_constant, pid=pid)
            except PointerError:
                pass
            raise PointerError(
                "outcome_unknown",
                "The click was interrupted after mouse-down was attempted. Inspect the window before retrying.",
                {"reason": str(exc)},
            ) from exc
        raise


def drag(
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    *,
    button: str = "left",
    pid: int | None = None,
    before_each: Callable[[float, float], object] | None = None,
    steps: int = 24,
    interval_seconds: float = 0.012,
) -> None:
    Quartz = _quartz()
    button_constant, down_event, up_event, dragged_event = _button_types(Quartz, button)
    steps = max(2, min(int(steps), 80))
    last_x, last_y = float(start_x), float(start_y)
    down_attempted = False
    try:
        if before_each:
            before_each(start_x, start_y)
        _post(Quartz, Quartz.kCGEventMouseMoved, start_x, start_y, button_constant, pid=pid)
        if before_each:
            before_each(start_x, start_y)
        down_attempted = True
        _post(Quartz, down_event, start_x, start_y, button_constant, pid=pid)
        for index in range(1, steps + 1):
            fraction = index / steps
            last_x = start_x + (end_x - start_x) * fraction
            last_y = start_y + (end_y - start_y) * fraction
            if before_each:
                before_each(last_x, last_y)
            _post(Quartz, dragged_event, last_x, last_y, button_constant, pid=pid)
            time.sleep(max(0.0, min(interval_seconds, 0.05)))
        if before_each:
            before_each(last_x, last_y)
        _post(Quartz, up_event, last_x, last_y, button_constant, pid=pid)
    except Exception as exc:
        if down_attempted:
            try:
                _post(Quartz, up_event, last_x, last_y, button_constant, pid=pid)
            except PointerError:
                pass
            raise PointerError(
                "outcome_unknown",
                "The drag was interrupted after mouse-down was attempted. Inspect the window before retrying.",
                {"reason": str(exc), "last_point": {"x": last_x, "y": last_y}},
            ) from exc
        raise

