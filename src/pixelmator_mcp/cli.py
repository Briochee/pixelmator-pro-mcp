"""Console entry point for `pixelmator-mcp serve` and `doctor`."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import sys
from typing import Sequence


def _doctor(as_json: bool) -> int:
    from .operations import dispatch_operation

    try:
        status = dispatch_operation("app_status", {})
    except Exception as exc:
        status = {
            "error": {
                "code": getattr(exc, "code", "doctor_failed"),
                "message": str(exc),
            }
        }
    try:
        sdk_version = importlib.metadata.version("mcp")
    except importlib.metadata.PackageNotFoundError:
        sdk_version = "not installed"
    report = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "mcp_sdk": sdk_version,
        "app": status,
    }
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        print(f"Python: {report['python']}")
        print(f"Platform: {report['platform']}")
        print(f"MCP SDK: {report['mcp_sdk']}")
        app = status.get("target", {}) if isinstance(status, dict) else {}
        if isinstance(app, dict) and app:
            print(f"Pixelmator Pro: {app.get('path', 'selected')} ({app.get('version', 'version unknown')})")
            print(f"Bundle ID: {app.get('bundle_id', 'unknown')}")
        else:
            error = status.get("error") if isinstance(status, dict) else None
            if isinstance(error, dict):
                print(f"Pixelmator Pro: {error.get('code', 'unavailable')} — {error.get('message', '')}")
            else:
                print("Pixelmator Pro: not resolved; see detailed status below")
                print(json.dumps(status, indent=2, ensure_ascii=False, default=str))
        capabilities = status.get("capabilities") if isinstance(status, dict) else None
        if capabilities is not None:
            print("Capabilities:")
            print(json.dumps(capabilities, indent=2, ensure_ascii=False, default=str))
        permissions = status.get("permissions") if isinstance(status, dict) else None
        if permissions is not None:
            print("Permissions:")
            print(json.dumps(permissions, indent=2, ensure_ascii=False, default=str))
    return 1 if isinstance(status, dict) and "error" in status else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pixelmator-mcp",
        description="Local MCP server for the standalone Pixelmator Pro app.",
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("serve", help="serve MCP tools over stdio")
    doctor = subparsers.add_parser("doctor", help="inspect app selection and local permissions")
    doctor.add_argument("--json", action="store_true", help="print a machine-readable report")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import serve

        serve()
        return 0
    if args.command == "doctor":
        return _doctor(args.json)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
