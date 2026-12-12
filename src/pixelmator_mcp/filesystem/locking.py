"""Cross-process Pixelmator and interactive UI locks."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


class LockBusy(TimeoutError):
    def __init__(self, path: Path, timeout: float | None):
        super().__init__(f"Pixelmator is busy; lock is held at {path}")
        self.code = "app_busy"
        self.path = path
        self.timeout = timeout


_local_locks: dict[str, threading.Lock] = {}
_local_locks_guard = threading.Lock()


def _local_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(str(path.resolve(strict=False))).casefold()
    with _local_locks_guard:
        return _local_locks.setdefault(key, threading.Lock())


def user_state_dir() -> Path:
    """Return the shared per-user directory used by independent clients."""
    configured = os.environ.get("PIXELMATOR_MCP_STATE_DIR")
    if configured:
        return Path(configured).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "pixelmator-mcp"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "pixelmator-mcp"
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local" / "state") / "pixelmator-mcp"


class LockHandle:
    """An acquired OS-backed lock. Release it exactly once or use a context."""

    def __init__(self, path: Path, stream, local_lock: threading.Lock, owner: str | None):
        self.path = path
        self._stream = stream
        self._local_lock = local_lock
        self.owner = owner
        self._released = False
        self._release_guard = threading.Lock()

    def release(self) -> None:
        with self._release_guard:
            if self._released:
                return
            self._released = True
            try:
                self._unlock()
            finally:
                try:
                    self._stream.close()
                finally:
                    self._local_lock.release()

    def _unlock(self) -> None:
        self._stream.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)

    def __enter__(self) -> "LockHandle":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.release()


class AppLock:
    """Serialize Pixelmator activity between client server processes."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else user_state_dir() / "pixelmator.lock"

    def acquire(self, timeout: float | None = None, *, owner: str | None = None) -> LockHandle:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        local = _local_lock(self.path)
        started = time.monotonic()
        if timeout is None:
            local.acquire()
        elif not local.acquire(timeout=max(0.0, timeout)):
            raise LockBusy(self.path, timeout)

        stream = None
        try:
            stream = self.path.open("a+b")
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            while True:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except (BlockingIOError, OSError) as error:
                    elapsed = time.monotonic() - started
                    if timeout is not None and elapsed >= timeout:
                        raise LockBusy(self.path, timeout) from error
                    time.sleep(0.05)
            self._write_owner(stream, owner)
            return LockHandle(self.path, stream, local, owner)
        except BaseException:
            if stream is not None:
                stream.close()
            local.release()
            raise

    @staticmethod
    def _write_owner(stream, owner: str | None) -> None:
        record = json.dumps({"pid": os.getpid(), "owner": owner, "locked_at": time.time()}, separators=(",", ":")).encode("utf-8")
        stream.seek(0)
        stream.truncate()
        stream.write(record)
        stream.flush()
        os.fsync(stream.fileno())

    @contextmanager
    def hold(self, timeout: float | None = None, *, owner: str | None = None) -> Iterator[LockHandle]:
        handle = self.acquire(timeout, owner=owner)
        try:
            yield handle
        finally:
            handle.release()


@dataclass(slots=True)
class _Lease:
    handle: LockHandle
    timer: threading.Timer | None
    expires_monotonic: float
    generation: int = 0
    active_operations: int = 0
    release_requested: bool = False


class InteractiveLeaseManager:
    """Hold the cross-process lock for an observe/act sequence.

    A lease belongs to one client session. Calls from that owner renew the
    idle deadline; a timer drops the kernel lock if the session goes quiet.
    Process death also releases the lock directly through the operating
    system.
    """

    def __init__(self, app_lock: AppLock | None = None, *, ttl_seconds: float = 60.0):
        self.app_lock = app_lock or AppLock()
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self._leases: dict[str, _Lease] = {}
        self._mutex = threading.RLock()

    def acquire(self, owner: str, *, timeout: float = 0.0) -> dict[str, object]:
        if not owner:
            raise ValueError("A lease owner/session ID is required")
        with self._mutex:
            existing = self._leases.get(owner)
            if existing:
                return self._renew_locked(owner, existing)
        handle = self.app_lock.acquire(timeout, owner=owner)
        with self._mutex:
            # A concurrent call for this same owner can only occur in-process.
            existing = self._leases.get(owner)
            if existing:
                handle.release()
                return self._renew_locked(owner, existing)
            return self._install(owner, handle)

    def renew(self, owner: str) -> dict[str, object]:
        with self._mutex:
            existing = self._leases.get(owner)
            if not existing:
                raise LockBusy(self.app_lock.path, 0.0)
            return self._renew_locked(owner, existing)

    def _renew_locked(self, owner: str, lease: _Lease) -> dict[str, object]:
        if lease.expires_monotonic <= time.monotonic() and lease.active_operations == 0:
            self._discard_locked(owner, lease)
            raise LockBusy(self.app_lock.path, 0.0)
        if lease.timer is not None:
            lease.timer.cancel()
            lease.timer = None
        lease.generation += 1
        lease.expires_monotonic = time.monotonic() + self.ttl_seconds
        if lease.active_operations == 0:
            self._arm_locked(owner, lease)
        return self._summary(owner, lease)

    def _install(self, owner: str, handle: LockHandle) -> dict[str, object]:
        lease = _Lease(handle, None, time.monotonic() + self.ttl_seconds)
        self._leases[owner] = lease
        self._arm_locked(owner, lease)
        return self._summary(owner, lease)

    def _summary(self, owner: str, lease: _Lease) -> dict[str, object]:
        remaining = max(0.0, lease.expires_monotonic - time.monotonic())
        return {"owner": owner, "ttl_seconds": self.ttl_seconds, "expires_at": time.time() + remaining}

    def _arm_locked(self, owner: str, lease: _Lease) -> None:
        generation = lease.generation
        timer = threading.Timer(self.ttl_seconds, self._expire, args=(owner, generation))
        timer.daemon = True
        lease.timer = timer
        timer.start()

    def _expire(self, owner: str, generation: int) -> None:
        with self._mutex:
            lease = self._leases.get(owner)
            if not lease or lease.generation != generation:
                return
            if lease.active_operations:
                # The active call owns the lock until its own finally block.
                lease.timer = None
                return
            remaining = lease.expires_monotonic - time.monotonic()
            if remaining > 0:
                lease.timer = threading.Timer(remaining, self._expire, args=(owner, generation))
                lease.timer.daemon = True
                lease.timer.start()
                return
            self._discard_locked(owner, lease)

    def _discard_locked(self, owner: str, lease: _Lease) -> None:
        if self._leases.get(owner) is not lease:
            return
        self._leases.pop(owner, None)
        if lease.timer is not None:
            lease.timer.cancel()
            lease.timer = None
        if lease.active_operations:
            lease.release_requested = True
        else:
            lease.handle.release()

    def require(self, owner: str) -> dict[str, object]:
        """Require and refresh an existing owner's interactive lease."""
        return self.renew(owner)

    @contextmanager
    def operation(self, owner: str) -> Iterator[dict[str, object]]:
        """Pin an existing lease until one native operation has returned."""
        self.require(owner)
        with self._mutex:
            lease = self._leases.get(owner)
            if lease is None:
                raise LockBusy(self.app_lock.path, 0.0)
            if lease.timer is not None:
                lease.timer.cancel()
                lease.timer = None
            lease.active_operations += 1
            lease.generation += 1
            summary = self._summary(owner, lease)
        try:
            yield summary
        finally:
            with self._mutex:
                current = self._leases.get(owner)
                if current is lease:
                    current.active_operations = max(0, current.active_operations - 1)
                    if current.active_operations == 0:
                        if current.release_requested:
                            self._discard_locked(owner, current)
                        else:
                            current.expires_monotonic = time.monotonic() + self.ttl_seconds
                            current.generation += 1
                            self._arm_locked(owner, current)

    def release(self, owner: str) -> bool:
        with self._mutex:
            existing = self._leases.get(owner)
        if not existing:
            return False
        with self._mutex:
            if existing.active_operations:
                existing.release_requested = True
                if existing.timer is not None:
                    existing.timer.cancel()
                    existing.timer = None
                return True
            self._discard_locked(owner, existing)
        return True

    def has_lease(self, owner: str) -> bool:
        with self._mutex:
            existing = self._leases.get(owner)
            return bool(existing and (existing.expires_monotonic > time.monotonic() or existing.active_operations > 0))
