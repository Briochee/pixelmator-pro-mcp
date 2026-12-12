# Pixelmator Pro MCP

A local Model Context Protocol server for the standalone, one-time-purchase Pixelmator Pro app on macOS. It lets Claude or Codex inspect and edit saved documents, run local JSON workflows, request previews, and operate the app's interface through guarded Accessibility actions.

The server runs in the logged-in Mac user's session. It does not start a network service or use a model API key. File-based work reads the saved version from disk and edits a private working copy. Preview images and requested text are returned to the MCP client and may be sent to that client's configured model provider.

## Status

This repository is in active development. On Windows 11 with Python 3.13.5 and MCP SDK 2.3.0, all 42 tests pass, and the final wheel passes clean-install `doctor` and stdio smoke checks outside the checkout. The real Pixelmator Pro app, edition evidence, Apple Events, Accessibility, and Screen Recording have not been verified on a target Mac yet. See [the compatibility record](docs/COMPATIBILITY.md) for completed and pending checks.

## Install on macOS

Use Python 3.11 or later. From a source checkout:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install '.[macos]'
.venv/bin/pixelmator-mcp doctor
```

To install a wheel built from this checkout, use its local path, for example `python3 -m pip install '/absolute/path/dist/pixelmator_pro_mcp-0.1.0-py3-none-any.whl[macos]'`. This project is not yet published to PyPI. The `macos` extra installs the PyObjC bridges used for native app scripting, Accessibility, and capture. Cocoa supports app process verification and scripting; Accessibility and Screen Recording also depend on their frameworks and macOS permissions. The Python MCP SDK is pinned to 2.3.0; the package requires Python 3.11 or later.

Set `PIXELMATOR_PRO_APP_PATH` if the standalone app is outside the standard Applications folders or if more than one matching copy is installed. Set `PIXELMATOR_MCP_INPUT_ROOTS` and `PIXELMATOR_MCP_OUTPUT_ROOTS` to restrict file access, separated by the platform's path separator. Set `PIXELMATOR_MCP_RECIPE_DIR` to choose a recipe directory and `PIXELMATOR_MCP_STATE_DIR` to choose where run state and lock files are stored. `doctor --json` reports app selection, build evidence, capabilities, and permission state.

## Connect a client

Use the absolute path to the installed console script. Both clients start the same stdio server:

```sh
claude mcp add --transport stdio pixelmator -- /Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp serve
codex mcp add pixelmator -- /Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp serve
```

For Claude Desktop, add an `mcpServers` entry to its configuration and set `command` to `/Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp` and `args` to `["serve"]`. Restart the client after changing its MCP configuration.

Review [macOS setup and client configuration](docs/INSTALLATION.md), the [workflow authoring guide](docs/workflow-authoring.md), the [Mac smoke run](docs/MACOS_SMOKE_RUN.md), the [native adapter smoke checks](docs/macos-native-smoke.md), and [troubleshooting](docs/TROUBLESHOOTING.md) for permissions and operating instructions.

## Tools

- `app_status` and `document_info` report the selected standalone app, permissions, canvas, and layers.
- `process_image` edits a working copy with resize or named text replacement and exports a new file.
- `preview` returns a bounded PNG as MCP image content.
- `workflow_list`, `workflow_validate`, `workflow_run`, `run_status`, and `run_cancel` manage saved recipes.
- `ui_observe`, `ui_act`, and `ui_release` support a guarded observe → act → release loop for controls that are unavailable through scripting.

The server registers the complete tool set even when the optional native UI backend is unavailable. On non-Mac systems, `app_status` and `doctor` explain the platform limitation without importing PyObjC.

## Development

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m build
```

The protocol tests launch a separate stdio server process with a fake backend. They verify tool discovery, structured results and errors, image content, output collision safety, and the UI lease release path. Native Pixelmator fixture checks remain macOS-only. See [the current test evidence](docs/COMPATIBILITY.md) and [the project plan](PROJECT_PLAN.md).

## License

MIT. See [LICENSE](LICENSE).
