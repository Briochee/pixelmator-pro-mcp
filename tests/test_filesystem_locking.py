from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pixelmator_mcp.filesystem import AppLock, InteractiveLeaseManager, LockBusy


class LockingTests(unittest.TestCase):
    def test_app_lock_contends_across_processes_and_releases_after_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            lock_path = root / "app.lock"
            ready_path = root / "locked.ready"
            script = (
                "import sys,time; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[2]); "
                "from pixelmator_mcp.filesystem import AppLock; "
                "handle=AppLock(sys.argv[1]).acquire(timeout=2); "
                "Path(sys.argv[3]).write_text('ready'); time.sleep(1.0); handle.release()"
            )
            env = os.environ.copy()
            existing_pythonpath = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(SRC) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
            process = subprocess.Popen(
                [sys.executable, "-c", script, str(lock_path), str(SRC), str(ready_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=env,
            )
            try:
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and not ready_path.exists():
                    if process.poll() is not None:
                        stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
                        self.fail(f"Lock holder exited early with {process.returncode}: {stderr}")
                    time.sleep(0.01)
                self.assertTrue(ready_path.exists(), "Subprocess never acquired the lock")
                with self.assertRaises(LockBusy):
                    AppLock(lock_path).acquire(timeout=0.05)
                process.wait(timeout=4.0)
                handle = AppLock(lock_path).acquire(timeout=0.5)
                handle.release()
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=2.0)
                if process.stderr:
                    process.stderr.close()

    def test_lease_renewal_ignores_stale_timer_and_active_operation(self):
        with tempfile.TemporaryDirectory() as temporary:
            lock = AppLock(Path(temporary) / "app.lock")
            leases = InteractiveLeaseManager(lock, ttl_seconds=1.0)
            leases.acquire("session-1")
            time.sleep(0.65)
            leases.renew("session-1")
            time.sleep(0.5)  # The first timer has fired, but the renewed lease is current.
            self.assertTrue(leases.has_lease("session-1"))
            with leases.operation("session-1"):
                time.sleep(1.1)  # Expiry cannot release a lock during a native action.
                self.assertTrue(leases.has_lease("session-1"))
                self.assertTrue(leases.release("session-1"))
                self.assertTrue(leases.has_lease("session-1"))
            self.assertFalse(leases.has_lease("session-1"))


if __name__ == "__main__":
    unittest.main()
