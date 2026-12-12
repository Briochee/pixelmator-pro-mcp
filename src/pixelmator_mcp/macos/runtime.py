"""Lazy PyObjC access to the logged-in macOS GUI session."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class RunningApp:
    pid: int
    bundle_id: str | None
    path: str | None
    active: bool
    hidden: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "pid": self.pid,
            "bundle_id": self.bundle_id,
            "path": self.path,
            "active": self.active,
            "hidden": self.hidden,
        }


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise OSError("The native macOS adapter is available only on macOS.")


def _app_path(app: Any) -> str | None:
    try:
        url = app.bundleURL()
        if url is None:
            return None
        path = url.path()
        return str(Path(str(path)).resolve(strict=False))
    except Exception:
        return None


def _path_key(path: str | os.PathLike[str] | None) -> str | None:
    if path is None:
        return None
    return os.path.normcase(str(Path(path).expanduser().resolve(strict=False)))


def running_applications(bundle_id: str | None = None) -> list[RunningApp]:
    """Return live app identity using NSWorkspace's PID and bundle URL data."""
    _require_macos()
    try:
        from AppKit import NSWorkspace
    except ImportError as exc:  # pragma: no cover - Mac dependency only
        raise RuntimeError("PyObjC Cocoa is missing; install the macOS extra.") from exc

    workspace = NSWorkspace.sharedWorkspace()
    results: list[RunningApp] = []
    for app in workspace.runningApplications() or ():
        try:
            current_bundle_id = app.bundleIdentifier()
            if bundle_id is not None and current_bundle_id != bundle_id:
                continue
            results.append(
                RunningApp(
                    pid=int(app.processIdentifier()),
                    bundle_id=str(current_bundle_id) if current_bundle_id else None,
                    path=_app_path(app),
                    active=bool(app.isActive()),
                    hidden=bool(app.isHidden()),
                )
            )
        except Exception:
            continue
    return results


def running_target(path: str | os.PathLike[str], bundle_id: str) -> list[RunningApp]:
    wanted_path = _path_key(path)
    return [
        app
        for app in running_applications(bundle_id)
        if _path_key(app.path) == wanted_path
    ]


def verify_target_process(path: str | os.PathLike[str], bundle_id: str, pid: int) -> RunningApp:
    """Require the selected bundle to be the only live process with this ID.

    Apple Events are addressed by bundle identity, even when a script uses an
    application-file alias. If another copy with the same bundle ID is open,
    fail before dispatch rather than risk sending a mutation to that copy.
    """
    wanted_path = _path_key(path)
    matches = running_applications(bundle_id)
    if len(matches) != 1:
        raise RuntimeError("More than one process with the selected bundle identifier is running; refusing Apple Event dispatch.")
    process = matches[0]
    if process.pid != int(pid) or _path_key(process.path) != wanted_path:
        raise RuntimeError("The running process with this bundle identifier does not match the selected app path and PID.")
    return process


def ensure_target_running(path: str | os.PathLike[str], bundle_id: str, *, timeout: float = 15.0) -> RunningApp:
    """Launch the pinned bundle path if needed, then prove its PID and path.

    ``open -n -a`` receives the canonical app path as a separate argument. It
    prevents a same-name app registered elsewhere from being selected by
    Launch Services. No Apple Event is sent until the running bundle URL agrees
    with the resolved target.
    """
    _require_macos()
    target_path = str(Path(path).expanduser().resolve(strict=True))
    current = running_target(target_path, bundle_id)
    all_matching = running_applications(bundle_id)
    if all_matching and (len(all_matching) != 1 or len(current) != 1):
        raise RuntimeError("A different or duplicate app copy with the selected bundle identifier is running; refusing Apple Event dispatch.")
    if len(current) == 1:
        return verify_target_process(target_path, bundle_id, current[0].pid)
    try:
        process = subprocess.Popen(
            ["/usr/bin/open", "-n", "-a", target_path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise RuntimeError(f"Could not launch the selected app bundle: {exc}") from exc

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = running_target(target_path, bundle_id)
        all_matching = running_applications(bundle_id)
        if all_matching and (len(all_matching) != 1 or len(current) != 1):
            raise RuntimeError("A different or duplicate app copy with the selected bundle identifier is running; refusing Apple Event dispatch.")
        if len(current) == 1:
            process.poll()  # Reap the short-lived `open` launcher when it has exited.
            return verify_target_process(target_path, bundle_id, current[0].pid)
        if process.poll() is not None and process.returncode not in (0, None):
            break
        time.sleep(0.05)
    raise RuntimeError("The launched process could not be verified against the selected app bundle path.")


def app_process_by_pid(pid: int) -> RunningApp | None:
    for app in running_applications():
        if app.pid == int(pid):
            return app
    return None


def frontmost_application() -> RunningApp | None:
    _require_macos()
    try:
        from AppKit import NSWorkspace
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("PyObjC Cocoa is missing; install the macOS extra.") from exc
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    try:
        bundle_id = app.bundleIdentifier()
        return RunningApp(
            pid=int(app.processIdentifier()),
            bundle_id=str(bundle_id) if bundle_id else None,
            path=_app_path(app),
            active=bool(app.isActive()),
            hidden=bool(app.isHidden()),
        )
    except Exception:
        return None


def accessibility_permission() -> str:
    """Read Accessibility trust without requesting or prompting for access."""
    if sys.platform != "darwin":
        return "unknown"
    try:
        import ApplicationServices as AS
    except ImportError:
        return "unknown"
    try:
        check = getattr(AS, "AXIsProcessTrustedWithOptions", None)
        if check is not None:
            options = {getattr(AS, "kAXTrustedCheckOptionPrompt", "AXTrustedCheckOptionPrompt"): False}
            return "granted" if bool(check(options)) else "denied"
        return "granted" if bool(AS.AXIsProcessTrusted()) else "denied"
    except Exception:
        return "unknown"


def screen_recording_permission() -> str:
    """Read Screen Recording trust without triggering a consent prompt."""
    if sys.platform != "darwin":
        return "unknown"
    try:
        import Quartz
    except ImportError:
        return "unknown"
    try:
        check = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
        if check is None:
            return "unknown"
        return "granted" if bool(check()) else "denied"
    except Exception:
        return "unknown"


def _session_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if numeric == 0:
        return False
    if numeric == 1:
        return True
    return None


def gui_session_state() -> tuple[str, bool | None]:
    """Return (available/locked/unavailable/unknown, lock status)."""
    if sys.platform != "darwin":
        return "unavailable", None
    try:
        import Quartz
    except ImportError:
        return "unknown", None
    try:
        session_fn = getattr(Quartz, "CGSessionCopyCurrentDictionary", None)
        session = session_fn() if session_fn else None
        if not session:
            return "unavailable", None
        # CGSession.h's exported kCGSessionOnConsoleKey contains the string
        # "kCGSSessionOnConsoleKey" (with two adjacent S characters). The lock
        # key is commonly omitted for an unlocked session, so console presence
        # is required and a missing lock key is treated as unlocked only then.
        try:
            locked = session.get("CGSSessionScreenIsLocked")
            console_key = "kCGSSessionOnConsoleKey"
            console = session.get(console_key)
        except Exception:
            locked = session.objectForKey_("CGSSessionScreenIsLocked") if hasattr(session, "objectForKey_") else None
            console = session.objectForKey_("kCGSSessionOnConsoleKey") if hasattr(session, "objectForKey_") else None
        locked_value = _session_bool(locked)
        console_value = _session_bool(console)
        if locked_value is True:
            return "locked", True
        if console_value is False:
            return "unavailable", locked_value
        if console_value is not True:
            return "unknown", locked_value
        if locked is None:
            return "available", False
        if locked_value is False:
            return "available", False
        return "unknown", locked_value
    except Exception:
        return "unknown", None

