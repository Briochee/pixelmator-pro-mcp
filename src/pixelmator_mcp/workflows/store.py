"""SQLite run journal with request-key idempotency and recovery metadata."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pixelmator_mcp.filesystem.locking import user_state_dir

from .models import IdempotencyConflict


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _load(value: str | None) -> Any:
    return json.loads(value) if value else None


class RunStore:
    """Durable journal shared by server invocations for one user."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else user_state_dir() / "runs.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._schema_lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._schema_lock:
            connection = self._connect()
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS runs (
                        run_id TEXT PRIMARY KEY,
                        recipe_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        arguments_json TEXT NOT NULL,
                        args_digest TEXT NOT NULL,
                        request_key TEXT UNIQUE,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        started_at TEXT,
                        finished_at TEXT,
                        active_step INTEGER,
                        error_json TEXT,
                        result_json TEXT,
                        cancel_requested INTEGER NOT NULL DEFAULT 0,
                        worker_pid INTEGER
                    );
                    CREATE INDEX IF NOT EXISTS runs_status_idx ON runs(status, updated_at);
                    CREATE TABLE IF NOT EXISTS run_steps (
                        run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                        step_index INTEGER NOT NULL,
                        step_id TEXT NOT NULL,
                        op TEXT NOT NULL,
                        status TEXT NOT NULL,
                        params_json TEXT NOT NULL,
                        started_at TEXT,
                        updated_at TEXT NOT NULL,
                        result_json TEXT,
                        error_json TEXT,
                        staging_path TEXT,
                        destination_path TEXT,
                        output_sha256 TEXT,
                        output_size INTEGER,
                        PRIMARY KEY (run_id, step_index)
                    );
                    CREATE TABLE IF NOT EXISTS batch_items (
                        batch_run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                        item_index INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        arguments_json TEXT NOT NULL,
                        child_run_id TEXT,
                        error_json TEXT,
                        result_json TEXT,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (batch_run_id, item_index)
                    );
                    """
                )
            finally:
                connection.close()

    def create_run(
        self,
        *,
        run_id: str,
        recipe_id: str,
        arguments: dict[str, Any],
        args_digest: str,
        request_key: str | None,
        worker_pid: int | None = None,
    ) -> tuple[str, bool]:
        now = _now()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            if request_key:
                row = connection.execute("SELECT run_id, args_digest FROM runs WHERE request_key = ?", (request_key,)).fetchone()
                if row:
                    connection.execute("ROLLBACK")
                    if row["args_digest"] != args_digest:
                        raise IdempotencyConflict(request_key, row["run_id"])
                    return row["run_id"], False
            try:
                connection.execute(
                    """INSERT INTO runs
                       (run_id, recipe_id, status, arguments_json, args_digest, request_key, created_at, updated_at, worker_pid)
                       VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?)""",
                    (run_id, recipe_id, _dump(arguments), args_digest, request_key, now, now, worker_pid),
                )
            except sqlite3.IntegrityError:
                if request_key:
                    row = connection.execute("SELECT run_id, args_digest FROM runs WHERE request_key = ?", (request_key,)).fetchone()
                    if row and row["args_digest"] == args_digest:
                        connection.execute("COMMIT")
                        return row["run_id"], False
                    if row:
                        connection.execute("ROLLBACK")
                        raise IdempotencyConflict(request_key, row["run_id"])
                raise
            connection.execute("COMMIT")
            return run_id, True
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def find_request(self, request_key: str) -> dict[str, str] | None:
        with self._connection() as connection:
            row = connection.execute("SELECT run_id, args_digest FROM runs WHERE request_key = ?", (request_key,)).fetchone()
        return {"run_id": row["run_id"], "args_digest": row["args_digest"]} if row else None

    def set_run_status(
        self,
        run_id: str,
        status: str,
        *,
        active_step: int | None = None,
        error: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        worker_pid: int | None = None,
        finished: bool = False,
        cancel_requested: bool | None = None,
    ) -> None:
        assignments = ["status = ?", "updated_at = ?", "active_step = ?"]
        values: list[Any] = [status, _now(), active_step]
        if error is not None:
            assignments.append("error_json = ?")
            values.append(_dump(error))
        elif status not in {"failed", "interrupted", "outcome_unknown"}:
            assignments.append("error_json = NULL")
        if result is not None:
            assignments.append("result_json = ?")
            values.append(_dump(result))
        if worker_pid is not None:
            assignments.append("worker_pid = ?")
            values.append(worker_pid)
        if status == "running":
            assignments.append("started_at = COALESCE(started_at, ?)")
            values.append(_now())
        if finished:
            assignments.append("finished_at = ?")
            values.append(_now())
        if cancel_requested is not None:
            assignments.append("cancel_requested = ?")
            values.append(int(cancel_requested))
        values.append(run_id)
        with self._connection() as connection:
            connection.execute(f"UPDATE runs SET {', '.join(assignments)} WHERE run_id = ?", values)

    def request_cancel(self, run_id: str) -> bool:
        with self._connection() as connection:
            cursor = connection.execute("UPDATE runs SET cancel_requested = 1, updated_at = ? WHERE run_id = ? AND status IN ('pending', 'running')", (_now(), run_id))
            return cursor.rowcount > 0

    def begin_step(self, run_id: str, *, step_index: int, step_id: str, op: str, params: dict[str, Any]) -> None:
        now = _now()
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO run_steps (run_id, step_index, step_id, op, status, params_json, started_at, updated_at)
                   VALUES (?, ?, ?, ?, 'running', ?, ?, ?)
                   ON CONFLICT(run_id, step_index) DO UPDATE SET
                     step_id=excluded.step_id, op=excluded.op, status='running', params_json=excluded.params_json,
                     started_at=excluded.started_at, updated_at=excluded.updated_at, error_json=NULL""",
                (run_id, step_index, step_id, op, _dump(params), now, now),
            )

    def update_step(
        self,
        run_id: str,
        step_index: int,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        staging_path: str | None = None,
        destination_path: str | None = None,
        output_sha256: str | None = None,
        output_size: int | None = None,
    ) -> None:
        assignments = ["status = ?", "updated_at = ?"]
        values: list[Any] = [status, _now()]
        supplied = {
            "result_json": _dump(result) if result is not None else None,
            "error_json": _dump(error) if error is not None else None,
            "staging_path": staging_path,
            "destination_path": destination_path,
            "output_sha256": output_sha256,
            "output_size": output_size,
        }
        for column, value in supplied.items():
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(value)
        values.extend((run_id, step_index))
        with self._connection() as connection:
            connection.execute(f"UPDATE run_steps SET {', '.join(assignments)} WHERE run_id = ? AND step_index = ?", values)

    def create_batch_items(self, batch_run_id: str, rows: list[dict[str, Any]]) -> None:
        now = _now()
        with self._connection() as connection:
            connection.executemany(
                "INSERT INTO batch_items (batch_run_id, item_index, status, arguments_json, updated_at) VALUES (?, ?, 'pending', ?, ?)",
                [(batch_run_id, index, _dump(row), now) for index, row in enumerate(rows)],
            )

    def update_batch_item(
        self,
        batch_run_id: str,
        item_index: int,
        status: str,
        *,
        child_run_id: str | None = None,
        error: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        assignments = ["status = ?", "updated_at = ?"]
        values: list[Any] = [status, _now()]
        for column, value in (
            ("child_run_id", child_run_id),
            ("error_json", _dump(error) if error is not None else None),
            ("result_json", _dump(result) if result is not None else None),
        ):
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(value)
        values.extend((batch_run_id, item_index))
        with self._connection() as connection:
            connection.execute(f"UPDATE batch_items SET {', '.join(assignments)} WHERE batch_run_id = ? AND item_index = ?", values)

    def batch_items(self, batch_run_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM batch_items WHERE batch_run_id = ? ORDER BY item_index", (batch_run_id,)).fetchall()
        return [
            {
                "index": row["item_index"],
                "status": row["status"],
                "arguments": _load(row["arguments_json"]),
                "child_run_id": row["child_run_id"],
                "error": _load(row["error_json"]),
                "result": _load(row["result_json"]),
            }
            for row in rows
        ]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            run = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                return None
            steps = connection.execute("SELECT * FROM run_steps WHERE run_id = ? ORDER BY step_index", (run_id,)).fetchall()
        result = {
            "run_id": run["run_id"],
            "recipe_id": run["recipe_id"],
            "status": run["status"],
            "arguments": _load(run["arguments_json"]),
            "request_key": run["request_key"],
            "created_at": run["created_at"],
            "updated_at": run["updated_at"],
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
            "active_step": run["active_step"],
            "error": _load(run["error_json"]),
            "result": _load(run["result_json"]),
            "cancel_requested": bool(run["cancel_requested"]),
            "worker_pid": run["worker_pid"],
            "steps": [
                {
                    "index": step["step_index"],
                    "id": step["step_id"],
                    "op": step["op"],
                    "status": step["status"],
                    "params": _load(step["params_json"]),
                    "started_at": step["started_at"],
                    "updated_at": step["updated_at"],
                    "result": _load(step["result_json"]),
                    "error": _load(step["error_json"]),
                    "staging_path": step["staging_path"],
                    "destination_path": step["destination_path"],
                    "output_sha256": step["output_sha256"],
                    "output_size": step["output_size"],
                }
                for step in steps
            ],
        }
        items = self.batch_items(run_id)
        if items:
            result["items"] = items
        return result

    def active_runs(self) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute("SELECT run_id FROM runs WHERE status IN ('pending', 'running') ORDER BY created_at").fetchall()
        return [run for row in rows if (run := self.get_run(row["run_id"])) is not None]

    def mark_interrupted(self, run_id: str, *, message: str = "The server process stopped before the run completed") -> None:
        self.set_run_status(
            run_id,
            "interrupted",
            error={"code": "run_interrupted", "message": message},
            finished=True,
        )
