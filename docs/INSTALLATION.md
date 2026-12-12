# macOS installation and client setup

## Install

Pixelmator Pro MCP requires Python 3.11 or later and runs as the logged-in macOS user. From a source checkout, install it into a dedicated environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install '.[macos]'
.venv/bin/pixelmator-mcp doctor
```

This project is not yet published to PyPI. To install a wheel built from this checkout, pass its local path: `python3 -m pip install '/absolute/path/dist/pixelmator_pro_mcp-0.1.0-py3-none-any.whl[macos]'`. The `macos` extra supplies PyObjC. Cocoa is needed for native app process verification and Apple Event scripting; Accessibility and screen capture also need their respective frameworks and macOS permissions. With Cocoa installed, app status and scripting remain available when Accessibility or Screen Recording is unavailable. The package keeps its imports available on Windows without importing PyObjC.

The resolver checks the configured path first, then standard application folders. The selected application must be the standalone bundle with identifier `com.pixelmatorteam.pixelmator.x`. If more than one matching copy is found, set `PIXELMATOR_PRO_APP_PATH` to the intended `.app` path. An invalid override is reported instead of silently falling back to another edition.

Useful environment variables:

| Variable | Purpose |
| --- | --- |
| `PIXELMATOR_PRO_APP_PATH` | Pin the standalone Pixelmator Pro `.app` bundle. |
| `PIXELMATOR_MCP_INPUT_ROOTS` | Restrict file inputs to one or more directories, separated by the platform path separator. |
| `PIXELMATOR_MCP_OUTPUT_ROOTS` | Restrict new exports to one or more directories, separated by the platform path separator. |
| `PIXELMATOR_MCP_RECIPE_DIR` | Read user-authored JSON workflows from this directory. |
| `PIXELMATOR_MCP_STATE_DIR` | Store the run journal, private working copies, and cross-process app lock here. Export staging files are created beside their requested destinations. |
| `PIXELMATOR_MCP_LOG_LEVEL` | Set stderr logging level for `serve` (default `WARNING`). |

Run `pixelmator-mcp doctor` for a concise report or `pixelmator-mcp doctor --json` for structured diagnostics. The server needs a logged-in desktop session for the native UI tools.

## Claude Code

```sh
claude mcp add --transport stdio pixelmator -- /Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp serve
```

Check the connection from Claude Code with `/mcp`. Configure `PIXELMATOR_PRO_APP_PATH`, file roots, recipe directory, or state directory in the launch environment when needed. See [Claude Code's MCP configuration guide](https://code.claude.com/docs/en/mcp).

## Codex CLI

```sh
codex mcp add pixelmator -- /Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp serve
```

Use `codex mcp list` to confirm the entry. The configuration can also be added to `~/.codex/config.toml`:

```toml
[mcp_servers.pixelmator]
command = "/Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp"
args = ["serve"]
```

See [Codex's MCP configuration guide](https://developers.openai.com/codex/mcp/).

## Claude Desktop

Add this server entry to Claude Desktop's `claude_desktop_config.json`, using the actual absolute executable path:

```json
{
  "mcpServers": {
    "pixelmator": {
      "command": "/Users/you/.venvs/pixelmator-mcp/bin/pixelmator-mcp",
      "args": ["serve"],
      "env": {
        "PIXELMATOR_PRO_APP_PATH": "/Applications/Pixelmator Pro.app"
      }
    }
  }
}
```

Restart Claude Desktop after saving the file. Client and macOS versions can affect how permissions are attributed; record the host's displayed application name when validating Automation, Accessibility, or Screen Recording.

## macOS permissions

- **Automation / Apple Events:** allow the client host to control Pixelmator Pro when macOS prompts. This is needed for document scripting.
- **Accessibility:** allow the application macOS attributes as the UI controller. This is needed for AX inspection and actions.
- **Screen Recording:** allow the application macOS attributes as the capture controller. This is needed only when `ui_observe` is called with `capture=true`.

The app status report distinguishes permission states that are granted, denied, or unknown. Missing capture permission does not disable supported document scripting.

## Local workflow location

Set `PIXELMATOR_MCP_RECIPE_DIR` to a folder containing versioned JSON recipes. Keep inputs and outputs under directories the logged-in user can access. Use `workflow_validate` before `workflow_run` to review parameter resolution, output collisions, required capabilities, and any UI steps.

For examples and the complete v1 schema, see the [workflow authoring guide](workflow-authoring.md). The target-Mac verification sequence is documented in the [Mac smoke run](MACOS_SMOKE_RUN.md).
