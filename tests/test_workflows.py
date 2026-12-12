from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pixelmator_mcp.filesystem import AppLock, FilePolicy, PathPolicyError, sha256_path
from pixelmator_mcp.workflows import IdempotencyConflict, RunStore, WorkflowError, WorkflowRegistry, WorkflowRunner


def make_png(width: int = 1200, height: int = 675) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        checksum = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = (b"\x00" + (b"\x00" * width)) * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


PNG_BYTES = make_png()


def json_digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def png_dimensions(data: bytes) -> tuple[int, int]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError("Missing PNG signature")
    offset = 8
    dimensions = None
    saw_idat = False
    saw_iend = False
    end = offset
    while offset < len(data):
        if offset + 12 > len(data):
            raise AssertionError("Truncated PNG chunk")
        size = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        end = offset + 12 + size
        if end > len(data):
            raise AssertionError("Truncated PNG payload")
        payload = data[offset + 8 : offset + 8 + size]
        expected_crc = struct.unpack(">I", data[offset + 8 + size : end])[0]
        if zlib.crc32(kind + payload) & 0xFFFFFFFF != expected_crc:
            raise AssertionError(f"Invalid {kind!r} CRC")
        if kind == b"IHDR":
            dimensions = struct.unpack(">II", payload[:8])
        elif kind == b"IDAT":
            saw_idat = True
            zlib.decompress(payload)
        elif kind == b"IEND":
            saw_iend = True
            break
        offset = end
    if dimensions is None or not saw_idat or not saw_iend or end != len(data):
        raise AssertionError("Incomplete PNG structure")
    return dimensions


def make_pxd(root: Path, name: str = "layered template.pxd", headline: str = "Original") -> Path:
    package = root / name
    data_dir = package / "Data"
    data_dir.mkdir(parents=True)
    (data_dir / "document.json").write_text(json.dumps({"headline": headline}, ensure_ascii=False), encoding="utf-8")
    (package / "metadata.json").write_text('{"width":1600,"height":900}', encoding="utf-8")
    return package


def wait_for_status(runner: WorkflowRunner, run_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = runner.get_run(run_id)
        if result["status"] in {"succeeded", "partial", "failed", "cancelled", "interrupted", "outcome_unknown"}:
            return result
        time.sleep(0.01)
    raise AssertionError(f"Run {run_id} did not finish: {runner.get_run(run_id)}")


def seed_publish_ready_run(
    runner: WorkflowRunner,
    store: RunStore,
    *,
    run_id: str,
    source: Path,
    output: Path,
    stage: Path,
    worker_pid: int,
) -> str:
    plan = runner.registry.prepare(
        "social-card",
        {"template": str(source), "headline": "Recovered", "output": str(output)},
        file_policy=runner.filesystem,
    )
    manifest = plan.preview["steps"]
    stored_arguments = {
        "recipe_id": "social-card",
        "parameters": plan.preview["parameters"],
        "step_manifest": manifest,
        "step_manifest_digest": json_digest(manifest),
        "recipe_digest": json_digest(plan.recipe.raw),
    }
    store.create_run(
        run_id=run_id,
        recipe_id="social-card",
        arguments=stored_arguments,
        args_digest="recovery-digest",
        request_key=None,
        worker_pid=worker_pid,
    )
    store.set_run_status(run_id, "running", active_step=2, worker_pid=worker_pid)
    for step in manifest:
        index = step["index"]
        store.begin_step(run_id, step_index=index, step_id=step["id"], op=step["op"], params=step["params"])
        if step["op"] == "export":
            store.update_step(
                run_id,
                index,
                "publish_ready",
                result={"path": str(stage)},
                staging_path=str(stage),
                destination_path=str(output),
                output_sha256=sha256_path(stage),
                output_size=stage.stat().st_size,
            )
        else:
            store.update_step(run_id, index, "completed", result={"op": step["op"]})
    return sha256_path(stage)


class FakeOperations:
    def __init__(self):
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.replace_started = threading.Event()
        self.release_replace = threading.Event()
        self.block_replace = False
        self.ui_count = 0
        self.ui_actions: list[dict[str, object]] = []
        self.ui_verified: bool | None = True
        self.change_document_on_second_observation = False

    def __call__(self, op: str, params: dict[str, object], *, context=None) -> dict[str, object]:
        self.calls.append((op, dict(params)))
        if op == "replace_text":
            if self.block_replace:
                self.replace_started.set()
                self.release_replace.wait(3.0)
            assert context is not None and context.working_path is not None
            document = context.working_path / "Data" / "document.json"
            value = json.loads(document.read_text(encoding="utf-8"))
            value["headline"] = params["text"]
            document.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            return {"replaced": True, "layer_path": params["layer_path"]}
        if op == "resize":
            return {"width": params["width"], "preserve_aspect": params.get("preserve_aspect", True)}
        if op == "export":
            output = Path(str(params["path"]))
            output.write_bytes(PNG_BYTES)
            return {"path": str(output), "format": "png", "width": 1200, "height": 675}
        if op == "ui_observe":
            self.ui_count += 1
            document_id = "doc-a"
            if self.change_document_on_second_observation and self.ui_count > 1:
                document_id = "doc-b"
            return {
                "observation_id": f"observation-{self.ui_count}",
                "target": {"pid": 77},
                "window": {"id": 4, "document_id": document_id},
            }
        if op == "ui_act":
            self.ui_actions.append(dict(params))
            if self.ui_verified is None:
                return {"action": "select_menu"}
            return {"action": "select_menu", "verified": self.ui_verified, "expected": params.get("expected")}
        raise AssertionError(f"Unexpected operation: {op}")


def make_runner(root: Path, dispatcher: FakeOperations, *, recipe_dir: Path | None = None) -> WorkflowRunner:
    return WorkflowRunner(
        WorkflowRegistry(recipe_dir=recipe_dir),
        dispatcher,
        run_store=RunStore(root / "runs.sqlite3"),
        lock=AppLock(root / "pixelmator.lock"),
        working_root=root / "working",
        recover_on_start=False,
    )


class WorkflowRunnerTests(unittest.TestCase):
    def test_social_card_uses_private_pxd_copy_and_request_key_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            before = sha256_path(source)
            output = root / "final card.png"
            dispatcher = FakeOperations()
            runner = make_runner(root, dispatcher)
            arguments = {"template": str(source), "headline": "A quote: \"hello\" — café", "output": str(output)}

            validation = runner.validate_workflow("social-card", arguments)
            self.assertTrue(validation["valid"], validation)
            self.assertEqual(validation["document_owner"], "workflow_private_copy")
            self.assertEqual(validation["steps"][0]["params"]["text"], arguments["headline"])

            started = runner.start_workflow("social-card", arguments, request_key="poster-2026-01")
            duplicate = runner.start_workflow("social-card", arguments, request_key="poster-2026-01")
            self.assertEqual(started["run_id"], duplicate["run_id"])
            self.assertTrue(duplicate["deduplicated"])
            with self.assertRaises(IdempotencyConflict):
                runner.start_workflow("social-card", {**arguments, "headline": "Different"}, request_key="poster-2026-01")

            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "succeeded")
            self.assertTrue(output.is_file())
            self.assertTrue(output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(png_dimensions(output.read_bytes()), (1200, 675))
            self.assertEqual(sha256_path(source), before)
            self.assertTrue(result["result"]["source_unchanged"])
            self.assertEqual([op for op, _ in dispatcher.calls], ["replace_text", "resize", "export"])
            self.assertTrue(result["outputs"])

    def test_batch_keeps_valid_rows_when_one_row_is_invalid_and_retry_deduplicates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            dispatcher = FakeOperations()
            runner = make_runner(root, dispatcher)
            rows = [
                {"template": str(source), "headline": "First", "output": str(root / "first.png")},
                {"template": str(root / "missing.pxd"), "headline": "Invalid", "output": str(root / "invalid.png")},
                {"template": str(source), "headline": "Third", "output": str(root / "third.png")},
            ]
            started = runner.start_workflow_batch("social-card", rows, request_key="launch-batch-7")
            retried = runner.start_workflow_batch("social-card", rows, request_key="launch-batch-7")
            self.assertEqual(started["run_id"], retried["run_id"])
            self.assertTrue(retried["deduplicated"])

            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "partial")
            self.assertEqual([item["status"] for item in result["items"]], ["succeeded", "invalid", "succeeded"])
            self.assertEqual(result["items"][1]["error"]["code"], "input_not_found")
            self.assertTrue((root / "first.png").exists())
            self.assertTrue((root / "third.png").exists())
            self.assertFalse((root / "invalid.png").exists())

    def test_batch_preflights_case_insensitive_duplicate_destinations(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            dispatcher = FakeOperations()
            runner = make_runner(root, dispatcher)
            rows = [
                {"template": str(source), "headline": "First", "output": str(root / "Same.png")},
                {"template": str(source), "headline": "Second", "output": str(root / "same.PNG")},
            ]
            started = runner.start_workflow_batch("social-card", rows)
            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual([item["status"] for item in result["items"]], ["output_collision", "output_collision"])
            self.assertEqual(dispatcher.calls, [])

    def test_cancellation_stops_at_safe_boundary_and_releases_app_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            dispatcher = FakeOperations()
            dispatcher.block_replace = True
            runner = make_runner(root, dispatcher)
            output = root / "cancelled.png"
            started = runner.start_workflow(
                "social-card",
                {"template": str(source), "headline": "Wait", "output": str(output)},
            )
            self.assertTrue(dispatcher.replace_started.wait(2.0))
            runner.cancel_run(started["run_id"])
            dispatcher.release_replace.set()
            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "cancelled")
            self.assertFalse(output.exists())
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    handle = runner.lock.acquire(timeout=0.0, owner="test-after-cancel")
                    handle.release()
                    break
                except Exception:
                    time.sleep(0.01)
            else:
                self.fail("Workflow did not release the app lock after cancellation")

    def test_cancellation_from_second_runner_stops_after_current_step(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            dispatcher = FakeOperations()
            dispatcher.block_replace = True
            worker = make_runner(root, dispatcher)
            canceller = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=RunStore(root / "runs.sqlite3"),
                lock=AppLock(root / "pixelmator.lock"),
                working_root=root / "working",
                recover_on_start=False,
            )
            started = worker.start_workflow(
                "social-card",
                {"template": str(source), "headline": "Cancelled remotely", "output": str(root / "remote-cancel.png")},
            )
            self.assertTrue(dispatcher.replace_started.wait(2.0))
            canceller.cancel_run(started["run_id"])
            dispatcher.release_replace.set()

            result = wait_for_status(worker, started["run_id"])
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual([op for op, _ in dispatcher.calls], ["replace_text"])
            self.assertFalse((root / "remote-cancel.png").exists())

    def test_ui_workflow_requires_verified_postcondition_and_same_document(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recipe_dir = root / "recipes"
            recipe_dir.mkdir()
            recipe = {
                "schema_version": 1,
                "id": "two-menu-actions",
                "target_document": "active_gui",
                "parameters": {},
                "steps": [
                    {"op": "ui_menu", "menu_path": ["File", "Export"], "expected": {"kind": "sheet_visible"}},
                    {"op": "ui_menu", "menu_path": ["File", "Close"], "expected": {"kind": "window_title_contains", "value": "Untitled"}},
                ],
            }
            (recipe_dir / "ui.json").write_text(json.dumps(recipe), encoding="utf-8")

            dispatcher = FakeOperations()
            dispatcher.ui_verified = False
            runner = make_runner(root, dispatcher, recipe_dir=recipe_dir)
            started = runner.start_workflow("two-menu-actions", {})
            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["error"]["code"], "ui_postcondition_failed")
            self.assertEqual(len(dispatcher.ui_actions), 1)

            dispatcher = FakeOperations()
            dispatcher.change_document_on_second_observation = True
            runner = make_runner(root / "other", dispatcher, recipe_dir=recipe_dir)
            started = runner.start_workflow("two-menu-actions", {})
            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["error"]["code"], "stale_observation")
            self.assertEqual(len(dispatcher.ui_actions), 1)

    def test_missing_ui_verification_is_outcome_unknown_and_not_replayed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dispatcher = FakeOperations()
            dispatcher.ui_verified = None
            runner = make_runner(root, dispatcher)
            started = runner.start_workflow("ui-export-menu", {})
            result = wait_for_status(runner, started["run_id"])
            self.assertEqual(result["status"], "outcome_unknown")
            self.assertEqual(result["error"]["code"], "outcome_unknown")
            self.assertEqual([op for op, _ in dispatcher.calls], ["ui_observe", "ui_act"])

    def test_abandoned_publish_ready_output_is_reconciled_by_digest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = RunStore(root / "runs.sqlite3")
            lock = AppLock(root / "pixelmator.lock")
            source = make_pxd(root)
            runner = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                working_root=root / "working",
                recover_on_start=False,
            )
            run_id = "recover-me"
            output = root / "recovered.png"
            stage = root / ".recovered.staging.png"
            stage.write_bytes(PNG_BYTES)
            digest = seed_publish_ready_run(
                runner,
                store,
                run_id=run_id,
                source=source,
                output=output,
                stage=stage,
                worker_pid=999999999,
            )

            recovered = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                working_root=root / "working",
                recover_on_start=True,
            )
            status = recovered.get_run(run_id)
            self.assertEqual(status["status"], "succeeded")
            self.assertTrue(output.is_file())
            self.assertFalse(stage.exists())
            self.assertEqual(sha256_path(output), digest)

    def test_recovery_rejects_output_outside_current_roots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            allowed = root / "allowed"
            allowed.mkdir()
            other = root / "other"
            other.mkdir()
            store = RunStore(root / "runs.sqlite3")
            lock = AppLock(root / "pixelmator.lock")
            runner = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                filesystem=FilePolicy(output_roots=(allowed,)),
                working_root=root / "working",
                recover_on_start=False,
            )
            output = allowed / "recovered.png"
            stage = allowed / ".recovered.staging.png"
            stage.write_bytes(PNG_BYTES)
            seed_publish_ready_run(runner, store, run_id="outside-current-root", source=source, output=output, stage=stage, worker_pid=999999999)

            recovered = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                filesystem=FilePolicy(output_roots=(other,)),
                working_root=root / "working",
                recover_on_start=True,
            )

            status = recovered.get_run("outside-current-root")
            self.assertEqual(status["status"], "interrupted")
            self.assertFalse(output.exists())
            self.assertTrue(stage.exists())

    def test_recovery_rejects_symlink_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            store = RunStore(root / "runs.sqlite3")
            lock = AppLock(root / "pixelmator.lock")
            runner = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                working_root=root / "working",
                recover_on_start=False,
            )
            output = root / "recovered.png"
            target = root / "already-published.png"
            stage = root / ".recovered.staging.png"
            stage.write_bytes(PNG_BYTES)
            target.write_bytes(PNG_BYTES)
            seed_publish_ready_run(runner, store, run_id="symlink-destination", source=source, output=output, stage=stage, worker_pid=999999999)
            try:
                output.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation is unavailable in this environment")

            recovered = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                working_root=root / "working",
                recover_on_start=True,
            )

            status = recovered.get_run("symlink-destination")
            self.assertEqual(status["status"], "interrupted")
            self.assertTrue(output.is_symlink())
            self.assertTrue(stage.exists())

    def test_recovery_rejects_changed_parent_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            output_dir = root / "exports"
            output_dir.mkdir()
            alternate_dir = root / "alternate"
            alternate_dir.mkdir()
            store = RunStore(root / "runs.sqlite3")
            lock = AppLock(root / "pixelmator.lock")
            runner = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                filesystem=FilePolicy(output_roots=(output_dir,)),
                working_root=root / "working",
                recover_on_start=False,
            )
            output = output_dir / "recovered.png"
            stage = output_dir / ".recovered.staging.png"
            stage.write_bytes(PNG_BYTES)
            seed_publish_ready_run(runner, store, run_id="changed-parent", source=source, output=output, stage=stage, worker_pid=999999999)
            moved_dir = root / "original-exports"
            output_dir.rename(moved_dir)
            try:
                output_dir.symlink_to(alternate_dir, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Directory symlink creation is unavailable in this environment")

            recovered = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=lock,
                filesystem=FilePolicy(output_roots=(output_dir,)),
                working_root=root / "working",
                recover_on_start=True,
            )

            status = recovered.get_run("changed-parent")
            self.assertEqual(status["status"], "interrupted")
            self.assertFalse((alternate_dir / "recovered.png").exists())
            self.assertTrue((moved_dir / ".recovered.staging.png").exists())

    def test_recovery_rejects_recipe_change_after_journaling(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = make_pxd(root)
            recipe_dir = root / "recipes"
            recipe_dir.mkdir()
            recipe_data = dict(WorkflowRegistry().get("social-card").raw)
            recipe_path = recipe_dir / "social-card.json"
            recipe_path.write_text(json.dumps(recipe_data), encoding="utf-8")
            store = RunStore(root / "runs.sqlite3")
            lock = AppLock(root / "pixelmator.lock")
            registry = WorkflowRegistry(recipe_dir=recipe_dir)
            runner = WorkflowRunner(
                registry,
                FakeOperations(),
                run_store=store,
                lock=lock,
                working_root=root / "working",
                recover_on_start=False,
            )
            output = root / "recovered.png"
            stage = root / ".recovered.staging.png"
            stage.write_bytes(PNG_BYTES)
            seed_publish_ready_run(runner, store, run_id="recipe-changed", source=source, output=output, stage=stage, worker_pid=999999999)
            recipe_data["description"] = "Changed after the interrupted run was journaled."
            recipe_path.write_text(json.dumps(recipe_data), encoding="utf-8")

            recovered = WorkflowRunner(
                WorkflowRegistry(recipe_dir=recipe_dir),
                FakeOperations(),
                run_store=store,
                lock=lock,
                working_root=root / "working",
                recover_on_start=True,
            )

            status = recovered.get_run("recipe-changed")
            self.assertEqual(status["status"], "interrupted")
            self.assertFalse(output.exists())
            self.assertTrue(stage.exists())

    def test_recovery_does_not_rewrite_pending_items_of_a_live_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = RunStore(root / "runs.sqlite3")
            runner = WorkflowRunner(
                WorkflowRegistry(),
                FakeOperations(),
                run_store=store,
                lock=AppLock(root / "pixelmator.lock"),
                working_root=root / "working",
                recover_on_start=False,
            )
            batch_id = "live-batch"
            store.create_run(
                run_id=batch_id,
                recipe_id="social-card",
                arguments={"recipe_id": "social-card", "rows": [{"row": 0}]},
                args_digest="live-batch-digest",
                request_key=None,
                worker_pid=os.getpid(),
            )
            store.create_batch_items(batch_id, [{"row": 0}])
            store.set_run_status(batch_id, "pending", worker_pid=os.getpid())

            recovered = runner.recover_abandoned_runs()

            self.assertEqual(recovered, [])
            current = store.get_run(batch_id)
            self.assertEqual(current["status"], "pending")
            self.assertEqual(current["items"][0]["status"], "pending")


class FilePolicyTests(unittest.TestCase):
    def test_output_inside_pxD_and_casefold_collision_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = make_pxd(root)
            policy = FilePolicy()
            with self.assertRaises(PathPolicyError) as nested:
                policy.resolve_output(package / "nested.png", inputs=(package,))
            self.assertEqual(nested.exception.code, "input_output_alias")

            existing = root / "Existing.PNG"
            existing.write_bytes(PNG_BYTES)
            with self.assertRaises(PathPolicyError) as collision:
                policy.resolve_output(root / "existing.png")
            self.assertEqual(collision.exception.code, "output_exists")

    def test_unsafe_symlink_inside_pxD_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = make_pxd(root)
            outside = root / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            link = package / "Data" / "escape.json"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation is unavailable in this environment")
            with self.assertRaises(PathPolicyError) as unsafe:
                FilePolicy().resolve_input(package)
            self.assertEqual(unsafe.exception.code, "unsafe_package")


if __name__ == "__main__":
    unittest.main()
