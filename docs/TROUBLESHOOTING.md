# Troubleshooting

## `doctor` cannot find Pixelmator Pro

Check that the one-time-purchase Pixelmator Pro app is installed and set `PIXELMATOR_PRO_APP_PATH` to its `.app` bundle. The resolver does not use a subscription-only installation as a substitute. Run `doctor --json` to inspect candidate paths and the reason selection failed.

## More than one Pixelmator copy is installed

Set `PIXELMATOR_PRO_APP_PATH` to the intended standalone copy and rerun `doctor`. The server requires an explicit path when the target identity is ambiguous.

## The client connects but tools report a platform limitation

Document and Accessibility backends that require macOS are not available on Windows. Protocol and workflow schema tests are cross-platform; native Apple Events, Accessibility, and screen capture need a Mac with Pixelmator Pro.

## Apple Events are denied

In **System Settings → Privacy & Security → Automation**, allow the application macOS attributes as the controller to automate Pixelmator Pro. Run `doctor` again. macOS may attribute the permission to Claude Code, Codex, Claude Desktop, Terminal, or another launcher depending on how the server started.

## UI tools report Accessibility or Screen Recording denied

In **System Settings → Privacy & Security → Accessibility**, allow the host app shown by macOS. For captures, also allow it under **Screen Recording**. Restart the host if macOS does not apply the new permission immediately. Captures are opt-in; omit them when only an AX summary is needed.

## `app_busy` during another edit

The server serializes app access across clients. Check `run_status` for an active workflow. After an interactive sequence, call `ui_release` to drop its lease immediately; an abandoned lease expires after its idle timeout.

## `stale_observation` from `ui_act`

Call `ui_observe` again and act on the returned element IDs and window bounds. Any focus change, dialog, moved window, or expired observation requires a fresh observation.

## No preview image appears in the host

Confirm the host supports MCP image content. `preview` returns dimensions in its structured result and a PNG image block for the host to display. UI window capture is separate and requires Screen Recording permission.

## Server startup emits unexpected output

`serve` uses stdout only for MCP protocol messages. Diagnostics are written to stderr. Remove shell startup scripts or wrappers that print before starting the configured executable.
