"""Asynchronous worker orchestration over the shared synchronous operations."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from pixelmator_mcp.filesystem import AppLock, FilePolicy, InteractiveLeaseManager, LockBusy, PathPolicyError, atomic_publish, sha256_path, user_state_dir

from .models import IdempotencyConflict, RunContext, WorkflowError, WorkflowPlan
from .registry import WorkflowRegistry
from .store import RunStore


OperationDispatcher = Callable[[str, dict[str, object]], dict[str, object]]


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _step_manifest(plan: WorkflowPlan) -> list[dict[str, Any]]:
    """Return the exact resolved plan stored with a run for safe recovery."""
    return [
        {"index": step.index, "id": step.step_id, "op": step.op, "params": step.params}
        for step in plan.steps
    ]


def _run_journal_arguments(recipe, plan: WorkflowPlan) -> dict[str, Any]:
    manifest = _step_manifest(plan)
    return {
        "recipe_id": recipe.id,
        "parameters": plan.preview["parameters"],
        "step_manifest": manifest,
        "step_manifest_digest": _digest(manifest),
        "recipe_digest": _digest(recipe.raw),
    }


def _error_dict(error: BaseException) -> dict[str, Any]:
    details = getattr(error, "details", {})
    return {
        "code": getattr(error, "code", "operation_failed"),
        "message": getattr(error, "message", str(error)),
        "details": details if isinstance(details, dict) else {},
    }


def _pid_is_alive(pid: int | None) -> bool:
    if not pid or pid < 1:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        synchronize = 0x00100000
        wait_object_0 = 0
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        wait_for_single_object = kernel32.WaitForSingleObject
        wait_for_single_object.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait_for_single_object.restype = wintypes.DWORD
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        handle = open_process(synchronize, False, pid)
        if not handle:
            error_code = ctypes.get_last_error()
            return error_code not in {87, 1168}  # Unknown failures are treated as live for safety.
        try:
            return wait_for_single_object(handle, 0) != wait_object_0
        finally:
            close_handle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


class WorkflowRunner:
    """Run recipe steps through the same dispatcher used by MCP operations."""

    def __init__(
        self,
        registry: WorkflowRegistry | None = None,
        dispatcher: Callable[..., dict[str, object]] | None = None,
        *,
        run_store: RunStore | None = None,
        lock: AppLock | None = None,
        filesystem: FilePolicy | None = None,
        working_root: str | Path | None = None,
        lock_timeout: float | None = 300.0,
        recover_on_start: bool = True,
    ):
        self.registry = registry or WorkflowRegistry()
        self.dispatcher = dispatcher
        self.store = run_store or RunStore()
        self.lock = lock or AppLock()
        self.filesystem = filesystem or FilePolicy()
        self.working_root = Path(working_root) if working_root is not None else user_state_dir() / "working"
        self.lock_timeout = lock_timeout
        self._events: dict[str, threading.Event] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._mutex = threading.RLock()
        if recover_on_start:
            self.recover_abandoned_runs()

    def list_workflows(self) -> list[dict[str, object]]:
        return self.registry.list_workflows()

    def validate_workflow(self, recipe_id: str, arguments: dict[str, Any]) -> dict[str, object]:
        try:
            plan = self.registry.prepare(recipe_id, arguments, file_policy=self.filesystem)
            return {"valid": True, **plan.preview}
        except WorkflowError as error:
            collisions = []
            if error.code in {"output_exists", "output_collision", "input_output_alias"}:
                collisions.append({"code": error.code, **error.details})
            return {
                "valid": False,
                "recipe_id": recipe_id,
                "errors": [_error_dict(error)],
                "output_collisions": collisions,
            }

    def start_workflow(self, recipe_id: str, arguments: dict[str, Any], request_key: str | None = None) -> dict[str, object]:
        self._validate_request_key(request_key)
        normalized = self.registry.normalize_arguments(recipe_id, arguments)
        args_digest = _digest({"recipe_id": recipe_id, "arguments": normalized})
        existing = self._existing_request(request_key, args_digest)
        if existing:
            return {"run_id": existing, "status": self._status_of(existing), "deduplicated": True}

        plan = self.registry.prepare(recipe_id, arguments, file_policy=self.filesystem)
        run_id = uuid.uuid4().hex
        stored_arguments = _run_journal_arguments(plan.recipe, plan)
        actual_id, created = self.store.create_run(
            run_id=run_id,
            recipe_id=recipe_id,
            arguments=stored_arguments,
            args_digest=args_digest,
            request_key=request_key,
            worker_pid=os.getpid(),
        )
        if not created:
            return {"run_id": actual_id, "status": self._status_of(actual_id), "deduplicated": True}
        self.store.set_run_status(actual_id, "pending", worker_pid=os.getpid())
        cancel_event = threading.Event()
        with self._mutex:
            self._events[actual_id] = cancel_event
        worker = threading.Thread(target=self._execute_plan, args=(actual_id, plan, cancel_event), name=f"pixelmator-run-{actual_id[:8]}", daemon=True)
        with self._mutex:
            self._workers[actual_id] = worker
        worker.start()
        return {"run_id": actual_id, "status": "pending", "deduplicated": False}

    def start_workflow_batch(self, recipe_id: str, rows: list[dict[str, Any]], request_key: str | None = None) -> dict[str, object]:
        self._validate_request_key(request_key)
        if not isinstance(rows, list) or not rows:
            raise WorkflowError("invalid_arguments", "Batch rows must be a non-empty array")
        if len(rows) > 1000:
            raise WorkflowError("invalid_arguments", "A workflow batch may contain at most 1000 rows")
        recipe = self.registry.get(recipe_id)
        normalized_rows: list[Any] = []
        for row in rows:
            if isinstance(row, dict):
                try:
                    normalized_rows.append(self.registry.normalize_arguments(recipe_id, row))
                except WorkflowError:
                    normalized_rows.append(row)
            else:
                normalized_rows.append(row)
        args_digest = _digest({"recipe_id": recipe_id, "rows": normalized_rows})
        existing = self._existing_request(request_key, args_digest)
        if existing:
            run = self.store.get_run(existing) or {}
            return {"run_id": existing, "status": run.get("status", "unknown"), "item_count": len(run.get("items", [])), "deduplicated": True}

        plans: list[WorkflowPlan | None] = []
        errors: list[dict[str, Any] | None] = []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                plans.append(None)
                errors.append({"code": "invalid_arguments", "message": "Each batch row must be an object", "details": {"item": index}})
                continue
            try:
                plans.append(self.registry.prepare(recipe_id, row, file_policy=self.filesystem))
                errors.append(None)
            except WorkflowError as error:
                plans.append(None)
                errors.append(_error_dict(error))

        destinations: dict[str, list[int]] = {}
        for index, plan in enumerate(plans):
            if plan is None:
                continue
            for output in plan.outputs:
                destinations.setdefault(str(output).casefold(), []).append(index)
        for path_key, indexes in destinations.items():
            if len(indexes) < 2:
                continue
            display_path = next(str(output) for index in indexes for output in (plans[index].outputs if plans[index] else ()) if str(output).casefold() == path_key)
            for index in indexes:
                plans[index] = None
                errors[index] = {"code": "output_collision", "message": "Multiple batch rows resolve to the same output path", "details": {"path": display_path, "items": indexes}}

        run_id = uuid.uuid4().hex
        stored_arguments = {"recipe_id": recipe_id, "rows": rows}
        actual_id, created = self.store.create_run(
            run_id=run_id,
            recipe_id=recipe_id,
            arguments=stored_arguments,
            args_digest=args_digest,
            request_key=request_key,
            worker_pid=os.getpid(),
        )
        if not created:
            run = self.store.get_run(actual_id) or {}
            return {"run_id": actual_id, "status": run.get("status", "unknown"), "item_count": len(run.get("items", [])), "deduplicated": True}
        self.store.create_batch_items(actual_id, rows)
        self.store.set_run_status(actual_id, "pending", worker_pid=os.getpid())
        cancel_event = threading.Event()
        with self._mutex:
            self._events[actual_id] = cancel_event
        worker = threading.Thread(
            target=self._execute_batch,
            args=(actual_id, recipe, rows, plans, errors, cancel_event),
            name=f"pixelmator-batch-{actual_id[:8]}",
            daemon=True,
        )
        with self._mutex:
            self._workers[actual_id] = worker
        worker.start()
        return {"run_id": actual_id, "status": "pending", "item_count": len(rows), "deduplicated": False}

    def get_run(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:
            raise WorkflowError("run_not_found", f"Workflow run was not found: {run_id}", details={"run_id": run_id})
        if "items" in run:
            enriched = []
            for item in run["items"]:
                item_result = dict(item)
                child_id = item.get("child_run_id")
                if child_id:
                    child = self.store.get_run(child_id)
                    if child:
                        item_result["run"] = {key: child.get(key) for key in ("run_id", "status", "active_step", "error", "result", "steps")}
                enriched.append(item_result)
            run["items"] = enriched
        outputs = []
        for step in run.get("steps", []):
            if step.get("status") == "completed" and isinstance(step.get("result"), dict):
                output = step["result"].get("path") or step["result"].get("output_path")
                if output:
                    outputs.append(output)
        if outputs:
            run["outputs"] = outputs
        run["completed_steps"] = sum(1 for step in run.get("steps", []) if step.get("status") == "completed")
        return run

    def cancel_run(self, run_id: str) -> dict[str, object]:
        run = self.store.get_run(run_id)
        if run is None:
            raise WorkflowError("run_not_found", f"Workflow run was not found: {run_id}", details={"run_id": run_id})
        if run["status"] not in {"pending", "running"}:
            return {"run_id": run_id, "status": run["status"], "cancel_requested": False}
        self.store.request_cancel(run_id)
        with self._mutex:
            event = self._events.get(run_id)
        if event:
            event.set()
        status = self._status_of(run_id)
        return {"run_id": run_id, "status": status, "cancel_requested": True}

    def recover_abandoned_runs(self) -> list[dict[str, object]]:
        """Reconcile only runs whose worker process is no longer alive."""
        try:
            handle = self.lock.acquire(timeout=0.0, owner="workflow-recovery")
        except LockBusy:
            return []
        recovered: list[dict[str, object]] = []
        try:
            active_at_start = self.store.active_runs()
            dead_runs: list[dict[str, Any]] = []
            for run in active_at_start:
                pid = run.get("worker_pid")
                if pid == os.getpid() or _pid_is_alive(pid):
                    continue
                dead_runs.append(run)

            dead_run_ids = {str(run["run_id"]) for run in dead_runs}
            # Batch children contain the actual workflow steps. Recover them
            # before aggregating their parent batch items.
            for run in sorted((item for item in dead_runs if "items" not in item), key=lambda item: item.get("created_at", "")):
                recovered.append(self._recover_one(run))

            for run in sorted((item for item in dead_runs if "items" in item), key=lambda item: item.get("created_at", "")):
                for item in self.store.batch_items(run["run_id"]):
                    if item["status"] not in {"pending", "running"}:
                        continue
                    child = self.store.get_run(item["child_run_id"]) if item.get("child_run_id") else None
                    if child and child["status"] in {"succeeded", "failed", "cancelled", "interrupted", "outcome_unknown"}:
                        self.store.update_batch_item(run["run_id"], item["index"], child["status"], error=child.get("error"), result=child.get("result"), child_run_id=item.get("child_run_id"))
                    elif child and child["run_id"] not in dead_run_ids:
                        # A live child is never rewritten by recovery, even if
                        # its parent process metadata is inconsistent.
                        continue
                    else:
                        self.store.update_batch_item(run["run_id"], item["index"], "interrupted", error={"code": "run_interrupted", "message": "The server stopped during this batch item"}, child_run_id=item.get("child_run_id"))
                refreshed_items = self.store.batch_items(run["run_id"])
                statuses = [item["status"] for item in refreshed_items]
                if any(status in {"pending", "running"} for status in statuses):
                    continue
                successes = statuses.count("succeeded")
                if statuses and successes == len(statuses):
                    batch_status = "succeeded"
                elif successes:
                    batch_status = "partial"
                elif statuses and all(status == "cancelled" for status in statuses):
                    batch_status = "cancelled"
                else:
                    batch_status = "failed"
                self.store.set_run_status(
                    run["run_id"],
                    batch_status,
                    result={"items": refreshed_items, "recovered": True, "succeeded": successes, "failed": len(statuses) - successes},
                    finished=True,
                )
                recovered.append({"run_id": run["run_id"], "status": batch_status, "recovered": True})
            return recovered
        finally:
            handle.release()

    def _recover_one(self, run: dict[str, Any]) -> dict[str, object]:
        try:
            recipe = self.registry.get(run["recipe_id"])
        except (KeyError, WorkflowError):
            recipe = None
        manifest = run.get("arguments", {}).get("step_manifest") if isinstance(run.get("arguments"), dict) else None
        manifest_valid = self._valid_recovery_manifest(run, recipe, manifest)
        if not manifest_valid or recipe is None:
            error_code = "run_interrupted"
            message = "The stored workflow plan is missing, changed, or ambiguous; recovery did not replay it"
            self.store.set_run_status(run["run_id"], "interrupted", error={"code": error_code, "message": message}, finished=True)
            return {"run_id": run["run_id"], "status": "interrupted", "reconciled_outputs": 0, "error": error_code}

        try:
            input_paths = self._recovery_input_paths(run, recipe)
        except (WorkflowError, PathPolicyError, TypeError, ValueError):
            self.store.set_run_status(run["run_id"], "interrupted", error={"code": "run_interrupted", "message": "The workflow input could not be revalidated; recovery did not publish outputs"}, finished=True)
            return {"run_id": run["run_id"], "status": "interrupted", "reconciled_outputs": 0, "error": "run_interrupted"}

        reconciled = 0
        unknown = False
        for step in run.get("steps", []):
            if step.get("status") == "completed":
                continue
            if step.get("status") != "publish_ready":
                if step.get("status") == "running" and step.get("op") == "ui_menu":
                    unknown = True
                continue
            stage = Path(step["staging_path"]) if step.get("staging_path") else None
            destination = Path(step["destination_path"]) if step.get("destination_path") else None
            expected = step.get("output_sha256")
            if not destination or not expected:
                unknown = True
                continue
            try:
                self._revalidate_recovery_paths(destination, stage, input_paths)
                destination_info = destination.lstat() if destination.exists() or destination.is_symlink() else None
                if destination_info is not None and not stat.S_ISREG(destination_info.st_mode):
                    raise PathPolicyError("output_path_changed", "Journaled destination is no longer a regular file", details={"path": str(destination)})
                if destination_info is not None and sha256_path(destination) == expected:
                    stage.unlink(missing_ok=True) if stage else None
                elif stage and not stage.is_symlink() and stage.is_file() and sha256_path(stage) == expected and destination_info is None:
                    atomic_publish(stage, destination, expected_sha256=expected)
                else:
                    unknown = True
                    continue
            except (OSError, PathPolicyError):
                unknown = True
                continue
            step_result = dict(step.get("result") or {})
            step_result["path"] = str(destination)
            step_result["output_path"] = str(destination)
            self.store.update_step(run["run_id"], step["index"], "completed", result=step_result)
            reconciled += 1

        refreshed = self.store.get_run(run["run_id"]) or run
        expected_count = len(manifest)
        completed = sum(1 for step in refreshed.get("steps", []) if step.get("status") == "completed")
        if not unknown and completed == expected_count:
            results = [step.get("result") or {} for step in refreshed.get("steps", [])]
            self.store.set_run_status(run["run_id"], "succeeded", result={"steps": results, "recovered": True}, finished=True)
            shutil.rmtree(self.working_root / run["run_id"], ignore_errors=True)
            return {"run_id": run["run_id"], "status": "succeeded", "reconciled_outputs": reconciled}
        error_code = "outcome_unknown" if unknown else "run_interrupted"
        message = "An app action may have completed before the server stopped" if unknown else "The server stopped before the workflow completed"
        self.store.set_run_status(run["run_id"], "interrupted", error={"code": error_code, "message": message}, finished=True)
        if run.get("status") == "pending" and not run.get("steps"):
            # No operation was dispatched; a copied input is disposable.
            shutil.rmtree(self.working_root / run["run_id"], ignore_errors=True)
        return {"run_id": run["run_id"], "status": "interrupted", "reconciled_outputs": reconciled, "error": error_code}

    def _valid_recovery_manifest(self, run: dict[str, Any], recipe, manifest: object) -> bool:
        arguments = run.get("arguments")
        if recipe is None or not isinstance(arguments, dict) or not isinstance(manifest, list):
            return False
        if arguments.get("step_manifest_digest") != _digest(manifest):
            return False
        if arguments.get("recipe_digest") != _digest(recipe.raw):
            return False
        if len(manifest) != len(recipe.steps):
            return False

        for index, (planned, current) in enumerate(zip(manifest, recipe.steps)):
            if not isinstance(planned, dict):
                return False
            if not isinstance(current, dict):
                return False
            current_id = current.get("id") or f"step-{index + 1:02d}"
            if planned.get("index") != index or planned.get("id") != current_id or planned.get("op") != current.get("op"):
                return False
            if not isinstance(planned.get("params"), dict):
                return False

        for recorded in run.get("steps", []):
            index = recorded.get("index")
            if not isinstance(index, int) or index < 0 or index >= len(manifest):
                return False
            planned = manifest[index]
            if recorded.get("id") != planned.get("id") or recorded.get("op") != planned.get("op"):
                return False
            if _canonical_json(recorded.get("params", {})) != _canonical_json(planned.get("params", {})):
                return False
        return True

    def _recovery_input_paths(self, run: dict[str, Any], recipe) -> tuple[Path, ...]:
        arguments = run.get("arguments")
        parameters = arguments.get("parameters") if isinstance(arguments, dict) else None
        if not isinstance(parameters, dict):
            raise PathPolicyError("recovery_manifest_invalid", "Stored workflow parameters are missing")
        inputs: list[Path] = []
        for name, definition in recipe.parameters.items():
            if definition.get("type") != "input_file":
                continue
            if name not in parameters:
                raise PathPolicyError("recovery_manifest_invalid", "Stored workflow input is missing", details={"parameter": name})
            inputs.append(self.filesystem.resolve_input(parameters[name]))
        return tuple(inputs)

    def _revalidate_recovery_paths(self, destination: Path, stage: Path | None, inputs: tuple[Path, ...]) -> None:
        if destination.is_symlink():
            raise PathPolicyError("output_path_changed", "Journaled destination became a symbolic link", details={"path": str(destination)})
        try:
            current = self.filesystem.resolve_output(destination, inputs=inputs, must_be_new=False)
        except PathPolicyError as error:
            raise PathPolicyError("output_path_changed", error.message, details={"path": str(destination), **error.details}) from error
        if current != destination or destination.parent.resolve(strict=True) != destination.parent:
            raise PathPolicyError("output_path_changed", "Journaled destination parent or path changed", details={"planned": str(destination), "current": str(current)})
        if stage is not None:
            if stage.is_symlink():
                raise PathPolicyError("staging_invalid", "Journaled staging path became a symbolic link", details={"path": str(stage)})
            if stage.exists() and stage.parent.resolve(strict=True) != destination.parent:
                raise PathPolicyError("staging_wrong_filesystem", "Journaled staging directory changed", details={"staging": str(stage), "destination": str(destination)})

    def _execute_batch(
        self,
        batch_run_id: str,
        recipe,
        rows: list[dict[str, Any]],
        plans: list[WorkflowPlan | None],
        errors: list[dict[str, Any] | None],
        cancel_event: threading.Event,
    ) -> None:
        try:
            self.store.set_run_status(batch_run_id, "running", worker_pid=os.getpid())
            for index, (row, plan, error) in enumerate(zip(rows, plans, errors)):
                if self._cancel_requested(batch_run_id, cancel_event):
                    for rest in range(index, len(rows)):
                        self.store.update_batch_item(batch_run_id, rest, "cancelled", error={"code": "cancelled", "message": "Batch cancelled before this item started"})
                    break
                if error is not None or plan is None:
                    item_status = "output_collision" if error and error.get("code") == "output_collision" else "invalid"
                    self.store.update_batch_item(batch_run_id, index, item_status, error=error)
                    continue
                child_id = uuid.uuid4().hex
                child_args = {
                    **_run_journal_arguments(recipe, plan),
                    "batch_run_id": batch_run_id,
                    "item_index": index,
                }
                child_digest = _digest({"recipe_id": recipe.id, "arguments": plan.preview["parameters"], "batch_run_id": batch_run_id, "item_index": index})
                self.store.create_run(run_id=child_id, recipe_id=recipe.id, arguments=child_args, args_digest=child_digest, request_key=None, worker_pid=os.getpid())
                self.store.set_run_status(child_id, "pending", worker_pid=os.getpid())
                self.store.update_batch_item(batch_run_id, index, "running", child_run_id=child_id)
                with self._mutex:
                    self._events[child_id] = cancel_event
                self._execute_plan(child_id, plan, cancel_event, cancel_parent_run_id=batch_run_id)
                child = self.store.get_run(child_id) or {}
                self.store.update_batch_item(
                    batch_run_id,
                    index,
                    child.get("status", "failed"),
                    child_run_id=child_id,
                    error=child.get("error"),
                    result=child.get("result"),
                )
            items = self.store.batch_items(batch_run_id)
            succeeded = sum(item["status"] == "succeeded" for item in items)
            failed = sum(item["status"] in {"invalid", "output_collision", "failed", "interrupted", "outcome_unknown"} for item in items)
            cancelled = any(item["status"] == "cancelled" for item in items)
            if self._cancel_requested(batch_run_id, cancel_event) or cancelled:
                status = "cancelled" if succeeded == 0 else "partial"
            elif succeeded == len(items):
                status = "succeeded"
            elif succeeded:
                status = "partial"
            else:
                status = "failed"
            item_summaries = [
                {"index": item["index"], "status": item["status"], "run_id": item["child_run_id"], "error": item["error"], "result": item["result"]}
                for item in items
            ]
            self.store.set_run_status(
                batch_run_id,
                status,
                result={"items": item_summaries, "succeeded": succeeded, "failed": failed, "cancelled": cancelled},
                finished=True,
            )
        except BaseException as error:
            self.store.set_run_status(batch_run_id, "failed", error=_error_dict(error), finished=True)
        finally:
            with self._mutex:
                self._workers.pop(batch_run_id, None)
                self._events.pop(batch_run_id, None)

    def _execute_plan(
        self,
        run_id: str,
        plan: WorkflowPlan,
        cancel_event: threading.Event,
        *,
        cancel_parent_run_id: str | None = None,
    ) -> None:
        working_dir = self.working_root / run_id
        source_path = plan.source_path
        source_hash_before = None
        working_path: Path | None = None
        stage_paths: list[Path] = []
        keep_for_recovery = False
        lock_handle = None
        terminal = "failed"
        step_results: list[dict[str, Any]] = []
        context = RunContext(
            run_id=run_id,
            working_dir=working_dir,
            source_path=source_path,
            working_path=None,
            output_path=None,
            destination_path=None,
            cancel_event=cancel_event,
            document_owner=plan.document_owner,
            owner_id=run_id,
            ui_steps_total=sum(step.op == "ui_menu" for step in plan.steps),
        )
        try:
            self.working_root.mkdir(parents=True, exist_ok=True)
            if source_path is not None:
                source_hash_before = sha256_path(source_path)
                working_path = FilePolicy.create_working_copy(source_path, working_dir)
                context.working_path = working_path
                if sha256_path(source_path) != source_hash_before:
                    raise WorkflowError("input_changed", "Input changed while the working copy was created", details={"path": str(source_path)})
            else:
                working_dir.mkdir(parents=True, exist_ok=False)

            lock_handle = self._acquire_lock(run_id, cancel_event, cancel_parent_run_id=cancel_parent_run_id)
            if lock_handle is None:
                terminal = "cancelled"
                self.store.set_run_status(run_id, "cancelled", error={"code": "cancelled", "message": "Workflow cancelled before app access"}, finished=True)
                return
            if self._cancel_requested(run_id, cancel_event, cancel_parent_run_id):
                terminal = "cancelled"
                self.store.set_run_status(run_id, "cancelled", error={"code": "cancelled", "message": "Workflow cancelled before app access"}, finished=True)
                return
            self.store.set_run_status(run_id, "running", worker_pid=os.getpid())
            with lock_handle:
                lock_handle = None
                for step in plan.steps:
                    if self._cancel_requested(run_id, cancel_event, cancel_parent_run_id):
                        terminal = "cancelled"
                        self.store.set_run_status(run_id, "cancelled", active_step=step.index, error={"code": "cancelled", "message": "Workflow cancelled at a safe step boundary"}, finished=True)
                        break
                    context.step_index = step.index
                    context.step_id = step.step_id
                    context.output_path = None
                    context.destination_path = None
                    params = dict(step.params)
                    self.store.set_run_status(run_id, "running", active_step=step.index, worker_pid=os.getpid())
                    self.store.begin_step(run_id, step_index=step.index, step_id=step.step_id, op=step.op, params=params)
                    try:
                        if step.op == "export":
                            destination = Path(params["path"])
                            staging = self.filesystem.staging_path(destination, run_id, step.index)
                            stage_paths.append(staging)
                            params["path"] = str(staging)
                            context.output_path = staging
                            context.destination_path = destination
                        if step.op == "ui_menu":
                            result = self._dispatch_ui_menu(params, context)
                        else:
                            result = self._dispatch(step.op, params, context)
                        if step.op == "export":
                            destination = context.destination_path
                            staging = context.output_path
                            assert destination is not None and staging is not None
                            self._verify_export(staging, str(step.params.get("format", "png")))
                            output_hash = sha256_path(staging)
                            output_size = staging.stat().st_size
                            prepared_result = dict(result)
                            prepared_result["staging_path"] = str(staging)
                            prepared_result["path"] = str(staging)
                            self.store.update_step(
                                run_id,
                                step.index,
                                "publish_ready",
                                result=prepared_result,
                                staging_path=str(staging),
                                destination_path=str(destination),
                                output_sha256=output_hash,
                                output_size=output_size,
                            )
                            checked_destination = self.filesystem.resolve_output(
                                destination,
                                inputs=(source_path,) if source_path is not None else (),
                                must_be_new=True,
                            )
                            if checked_destination != destination:
                                raise WorkflowError("output_path_changed", "Output destination resolved differently during publication", details={"planned": str(destination), "current": str(checked_destination)})
                            atomic_publish(staging, destination, expected_sha256=output_hash)
                            result["path"] = str(destination)
                            result["output_path"] = str(destination)
                            result["sha256"] = output_hash
                            result["size_bytes"] = output_size
                        self.store.update_step(run_id, step.index, "completed", result=result)
                        step_results.append(result)
                    except BaseException as error:
                        error_data = _error_dict(error)
                        unknown = error_data["code"] == "outcome_unknown"
                        keep_for_recovery = keep_for_recovery or unknown
                        self.store.update_step(run_id, step.index, "outcome_unknown" if unknown else "failed", error=error_data)
                        terminal = "outcome_unknown" if unknown else "failed"
                        self.store.set_run_status(run_id, terminal, active_step=step.index, error=error_data, finished=True)
                        for stage in stage_paths:
                            if not unknown:
                                stage.unlink(missing_ok=True)
                        return
                else:
                    terminal = "succeeded"
                    final_hash = sha256_path(source_path) if source_path is not None else None
                    result = {
                        "steps": step_results,
                        "outputs": [str(path) for path in plan.outputs],
                        "source_sha256_before": source_hash_before,
                        "source_sha256_after": final_hash,
                        "source_unchanged": source_hash_before == final_hash if source_hash_before else None,
                        "document_owner": plan.document_owner,
                    }
                    self.store.set_run_status(run_id, "succeeded", result=result, finished=True, active_step=None)
        except BaseException as error:
            terminal = "cancelled" if isinstance(error, WorkflowError) and error.code == "cancelled" else "failed"
            self.store.set_run_status(run_id, terminal, error=_error_dict(error), finished=True)
        finally:
            if lock_handle is not None:
                lock_handle.release()
            if terminal in {"succeeded", "cancelled", "failed"} and not keep_for_recovery:
                for stage in stage_paths:
                    try:
                        stage.unlink(missing_ok=True)
                    except OSError:
                        pass
                shutil.rmtree(working_dir, ignore_errors=True)
            with self._mutex:
                self._workers.pop(run_id, None)
                self._events.pop(run_id, None)

    def _dispatch(self, op: str, params: dict[str, object], context: RunContext) -> dict[str, object]:
        dispatcher = self.dispatcher
        if dispatcher is None:
            try:
                from pixelmator_mcp.operations import dispatch_operation
            except ImportError as error:
                raise WorkflowError("operation_unavailable", "No operation dispatcher is configured") from error
            dispatcher = dispatch_operation
        result = dispatcher(op, params, context=context)
        if not isinstance(result, dict):
            raise WorkflowError("operation_invalid_result", f"Operation '{op}' returned a non-object result", details={"op": op})
        return result

    def _dispatch_ui_menu(self, params: dict[str, object], context: RunContext) -> dict[str, object]:
        observation = self._dispatch("ui_observe", {}, context)
        identity = self._target_identity(observation)
        if context.ui_steps_total > 1 and identity is None:
            raise WorkflowError("ui_identity_unavailable", "Multi-step UI workflows require a stable active-document identity")
        if identity is not None:
            if context.ui_identity is not None and identity != context.ui_identity:
                raise WorkflowError("stale_observation", "The active Pixelmator document changed during this UI workflow", details={"expected_target": context.ui_identity, "observed_target": identity})
            context.ui_identity = identity
        observation_id = observation.get("observation_id")
        if not isinstance(observation_id, str):
            nested = observation.get("observation")
            if isinstance(nested, dict):
                observation_id = nested.get("observation_id") or nested.get("id")
        if not isinstance(observation_id, str) or not observation_id:
            raise WorkflowError("observation_invalid", "ui_observe did not return an observation_id")
        act_params = {
            "observation_id": observation_id,
            "action": "select_menu",
            "menu_path": params["menu_path"],
            "expected": params["expected"],
        }
        if not isinstance(act_params["expected"], dict) or not act_params["expected"].get("kind"):
            raise WorkflowError("invalid_recipe", "A semantic UI step must declare its expected postcondition")
        result = self._dispatch("ui_act", act_params, context)
        if result.get("verified") is False:
            raise WorkflowError("ui_postcondition_failed", "The UI action did not satisfy its expected condition", details={"expected": act_params["expected"], "result": result})
        if result.get("verified") is not True:
            raise WorkflowError("outcome_unknown", "The UI action returned without confirming its expected condition", details={"expected": act_params["expected"], "result": result})
        return result

    @staticmethod
    def _target_identity(observation: dict[str, object]) -> dict[str, object] | None:
        """Extract stable app/document fields, excluding transient AX content."""
        fields: dict[str, object] = {}
        names = {"pid", "process_id", "window_id", "document_id", "document_path", "document_name", "document_title"}

        def visit(value: object, depth: int = 0) -> None:
            if depth > 4 or not isinstance(value, dict):
                return
            for key, item in value.items():
                normalized = str(key).casefold()
                if normalized in names and isinstance(item, (str, int)) and str(item):
                    fields[normalized] = item
                elif normalized in {"target", "identity", "application", "process", "window", "document", "metadata"}:
                    visit(item, depth + 1)

        visit(observation)
        process = fields.get("process_id", fields.get("pid"))
        document_keys = ("document_id", "document_path", "document_name", "document_title")
        document = {key: fields[key] for key in document_keys if key in fields}
        if not document and "window_id" in fields:
            document = {"window_id": fields["window_id"]}
        if process is not None:
            document["process_id"] = process
        return document or None

    def _acquire_lock(
        self,
        owner: str,
        cancel_event: threading.Event,
        *,
        cancel_parent_run_id: str | None = None,
    ):
        started = time.monotonic()
        deadline = started + self.lock_timeout if self.lock_timeout is not None else None
        while True:
            if self._cancel_requested(owner, cancel_event, cancel_parent_run_id):
                return None
            if deadline is not None and time.monotonic() >= deadline:
                raise WorkflowError("app_busy", "Pixelmator remained busy until the workflow lock timed out", details={"timeout_seconds": self.lock_timeout})
            timeout = 0.25 if deadline is None else max(0.0, min(0.25, deadline - time.monotonic()))
            try:
                return self.lock.acquire(timeout=timeout, owner=owner)
            except LockBusy:
                if self.lock_timeout == 0:
                    raise WorkflowError("app_busy", "Pixelmator is busy", details={"lock_path": str(self.lock.path)})

    def _cancel_requested(self, run_id: str, cancel_event: threading.Event, parent_run_id: str | None = None) -> bool:
        if cancel_event.is_set():
            return True
        for candidate_id in (run_id, parent_run_id):
            if candidate_id is None:
                continue
            run = self.store.get_run(candidate_id)
            if run is not None and run.get("cancel_requested"):
                return True
        return False

    @staticmethod
    def _verify_export(path: Path, format_name: str) -> None:
        if not path.is_file() or path.stat().st_size < 8:
            raise WorkflowError("export_invalid", "Export did not create a non-empty regular file", details={"path": str(path)})
        with path.open("rb") as output:
            header = output.read(12)
            output.seek(0, os.SEEK_END)
            output.seek(max(0, output.tell() - 2))
            tail = output.read(2)
        if format_name == "png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
            raise WorkflowError("export_format_mismatch", "Exported file does not have a PNG signature", details={"path": str(path), "format": format_name})
        if format_name in {"jpg", "jpeg"} and not (header.startswith(b"\xff\xd8") and tail == b"\xff\xd9"):
            raise WorkflowError("export_format_mismatch", "Exported file does not have a JPEG signature", details={"path": str(path), "format": format_name})

    def _execute_batch_item_inline(self, run_id: str, plan: WorkflowPlan, cancel_event: threading.Event) -> None:
        self._execute_plan(run_id, plan, cancel_event)

    def _status_of(self, run_id: str) -> str:
        run = self.store.get_run(run_id)
        return run["status"] if run else "unknown"

    @staticmethod
    def _validate_request_key(request_key: str | None) -> None:
        if request_key is not None and (not isinstance(request_key, str) or not request_key.strip() or len(request_key) > 256):
            raise WorkflowError("invalid_request_key", "request_key must be a non-empty string of at most 256 characters")

    def _existing_request(self, request_key: str | None, args_digest: str) -> str | None:
        if not request_key:
            return None
        existing = self.store.find_request(request_key)
        if existing is None:
            return None
        if existing["args_digest"] != args_digest:
            raise IdempotencyConflict(request_key, existing["run_id"])
        return existing["run_id"]
