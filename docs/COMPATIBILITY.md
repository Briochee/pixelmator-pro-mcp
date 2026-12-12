# Compatibility and test evidence

This file separates checks run in the current Windows development environment from checks still requiring a Mac with the purchased app. Passing a fake backend test does not establish native app or permission compatibility.

## Current development baseline

| Area | Evidence |
| --- | --- |
| OS | Windows workspace; native macOS operations are unavailable here. |
| Python | 3.13.5 in the development environment. Package support begins at Python 3.11. |
| MCP SDK | `mcp==2.3.0`, pinned and installed for protocol verification. |
| Tests | `python -m pytest -q`: 42 passed on Windows 11. This covers protocol, validation, fake operations, file safety, recovery, cancellation, locking, and platform import behavior. |
| Wheel | `dist/pixelmator_pro_mcp-0.1.0-py3-none-any.whl` built and installed with runtime dependencies in a fresh task-local virtual environment. The archive contains six AppleScripts, both bundled recipes, the recipe schema, and fixture resources. |
| Installed-wheel smoke | From outside the checkout, `doctor --json` reports `native_backend: unsupported_platform`, and a real MCP stdio client discovers all 12 tools and both bundled recipes. This is the expected Windows diagnostic, not native app evidence. |
| Pixelmator Pro edition/build | Pending target-Mac verification. |
| App scripting dictionary | Pending target-Mac probe. |
| Apple Events / AX / capture attribution | Pending interactive Mac test. |

## Coverage matrix

| Capability | Windows fake backend | macOS standalone build | Claude Code | Codex CLI | Claude Desktop |
| --- | --- | --- | --- | --- | --- |
| Tool discovery, typed schemas, structured errors, image blocks | 42-test suite and installed-wheel stdio smoke | Pending | Pending host smoke test | Pending host smoke test | Pending independent host test |
| App identity and `app_status` | Simulated resolver cases | Pending real edition evidence | Pending | Pending | Pending |
| Read-only document inspection | Fake response only | Pending fixture test | Pending | Pending | Pending |
| Working copy, text replacement, resize, export, preview | Fake response only | Pending layered `.pxd` fixture | Pending | Pending | Pending |
| Workflow validation, journal, cancellation, arbitration | Cross-platform tests | Pending real app workflow | Pending concurrent-client test | Pending concurrent-client test | Pending |
| Accessibility observation and actions | Import-safety / unsupported diagnostics only | Pending permission matrix | Pending | Pending | Pending |
| Target-window capture and normalized pointer events | Unsupported off macOS | Pending ScreenCaptureKit test | Pending image presentation test | Pending image presentation test | Pending image presentation test |

## Target Mac record to complete

Before marking a native row complete, record:

- macOS version and hardware model;
- Pixelmator Pro standalone bundle path, identifier, version, build, and edition evidence;
- Python version and the installed `mcp` package version;
- scripting dictionary operations and their observed outputs;
- the host application macOS attributes to Automation, Accessibility, and Screen Recording prompts;
- fixture path, output dimensions and format, source hash before/after, and whether an open dirty document remained untouched;
- exact client versions and whether each host rendered preview/image content to its model.

Do not mark a row passed based only on the Windows fake adapter. Save screenshots and logs from native permission and UI tests with unrelated windows excluded.
