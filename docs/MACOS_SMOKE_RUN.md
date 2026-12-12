# Target Mac smoke run

This is the first real-app verification sequence for the standalone Pixelmator Pro build. It must be performed in an interactive logged-in macOS session. Windows fake-backend tests do not establish native compatibility.

This document covers end-to-end acceptance from Claude Code, Codex CLI, and Claude Desktop. For the packaged native backend harness that creates the nested `.pxd` fixture and verifies document edits, export, menu observation, window capture and pointer guards, see [macOS native adapter smoke checks](macos-native-smoke.md).

## Record the baseline

Capture the following before testing:

- macOS version and Mac model;
- standalone app path, `CFBundleIdentifier`, marketing version, and build from `Info.plist`;
- evidence distinguishing the purchased standalone copy from subscription-only Creator Studio;
- Python version, Pixelmator Pro MCP package metadata, and `mcp` SDK version;
- Claude Code, Codex CLI, and Claude Desktop versions for each host tested;
- which host macOS displayed for Automation, Accessibility, and Screen Recording permission prompts.

The resolver starts from bundle ID `com.pixelmatorteam.pixelmator.x`, but its edition evidence must be confirmed against the installed paid app before recording a pass.

## Document and workflow smoke test

1. Install from a local source checkout or a wheel created from that checkout, including the `macos` extra. Set `PIXELMATOR_PRO_APP_PATH` if the app resolver cannot select the target unambiguously.
2. Run `pixelmator-mcp doctor --json`. Confirm the selected path/build, scripting dictionary probe, GUI session state, available operations, and permission states.
3. Create a disposable layered `.pxd` file at 1600 × 900 with a `Card` group and one text layer named `Headline`. Save a known headline and record the package checksum. Keep another document open with an unsaved change for the preservation check.
4. Call `app_status` from Claude Code and Codex CLI. Call `document_info` on the fixture and confirm canvas size, unique layer path, and that text is omitted unless `include_text=true`.
5. Call `workflow_validate` for `social-card` with the fixture, a headline containing quotes or non-ASCII text, and a new output path. Confirm the ordered operations and that the output path is available. Inspect the installed scripting dictionary and confirm that **File → Export for Web…** is not exposed there; this is why the bundled UI recipe uses a semantic menu action.
6. Call `workflow_run`, then poll `run_status`. Verify the headline in the working document before export, the output is a 1200 × 675 PNG, the source package checksum is unchanged, and the dirty open document remains untouched.
7. Call `preview` and confirm the host displays MCP image content. Record the preview dimensions and confirm the structured result does not include base64 image bytes.
8. Repeat from the other client. Try a retry with the same `request_key` and confirm it returns the original run without another output.
9. Run a three-row batch with two valid rows and one invalid input. Confirm per-item errors, partial success, and both valid output files.
10. Start workflows from Claude Code and Codex CLI at the same time. Confirm the shared app lock serializes access and reports `app_busy` when a client uses a zero-wait request.
11. With disposable inputs and output paths, stop a server process before an app operation and again after an export reaches its publish boundary. Restart the server and confirm the journal marks uncertain app work interrupted, reconciles a matching published export by digest, and never overwrites an unrelated file.

Use disposable documents and output directories throughout. Also test an output collision, an invalid layer path, a path with spaces, non-ASCII text, a failed Apple Event, and cancellation before and after export publication.

## Computer-use smoke test

1. Grant Accessibility. Keep only a disposable Pixelmator test document in the foreground for the full UI smoke test.
2. Run the bundled `ui-export-menu` recipe with `workflow_validate`, then `workflow_run`. Verify the Export for Web sheet appears and close it without saving.
3. Call `ui_observe` with `capture=false`, then test a menu or AX press action using the fresh observation ID. Call `ui_release` to release the app lock.
4. Repeat with `capture=true` after granting Screen Recording. Confirm that the returned image shows only the Pixelmator target window and that its image dimensions/content rectangle/scale are usable.
5. Test a stale observation, focus change, moved window, unexpected modal sheet, locked session, and denied permission. Each should stop before sending input or return a specific re-observation/permission error.
6. Test a screenshot-guided point action only on a disposable document. Verify coordinates are relative to the observation content rectangle, the target window is still foreground, and the postcondition is visible.

Record tool results and screenshots with unrelated windows excluded. Do not mark this section passed until a real purchased build has been tested.

## Result record

Current state: pending. The development/test environment is Windows, Python 3.13.5, MCP SDK 2.3.0; the native app and macOS permissions have not yet been tested. See [compatibility evidence](COMPATIBILITY.md) for the cross-platform test record.
