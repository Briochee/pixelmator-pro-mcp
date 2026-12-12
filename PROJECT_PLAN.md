# Project plan for a local Pixelmator Pro MCP server

**Goal.** Let a person use Claude or Codex to inspect and edit files with their one-time-purchase copy of Pixelmator Pro on a Mac, save repeatable workflows, and operate controls that Pixelmator exposes only through its interface.

**First release.** From either client, run a saved recipe against a layered template, update a named text layer, export a correctly sized PNG, and return a preview. Also demonstrate one task that genuinely needs computer use on the installed standalone build. Keep the original template and the user's open documents intact.

**Starting point.** This repository has an MIT license, a README and a Git ignore file. All commands, tool names and schemas below that refer to this project are proposed interfaces. The first implementation milestone requires a Mac with the purchased app. Python development and protocol tests can also run in the current Windows checkout.

## What to carry forward from the existing servers

| Reference | What the project can use |
| --- | --- |
| `teemukinos/creator-studio-mcp` | Its app resolver reads installed bundle metadata and accepts a path override. Its Pixelmator tools separate input validation, script construction and execution. The four operations cover inspection, processing, batching and text replacement. Use those boundaries and make standalone identity a requirement for dispatch. The original resolver prefers Creator Studio unless pinned. [Resolver](https://github.com/teemukinos/creator-studio-mcp/blob/main/src/apps.ts) · [Pixelmator handlers](https://github.com/teemukinos/creator-studio-mcp/blob/main/src/tools/pixelmator.ts) |
| `anvme/pixelmator-mcp` | The archived documentation describes templates, brand kits, batch variants and previews. Borrow the idea of persistent user-authored recipes that produce editable files. Treat it as a design reference only. The package index reports removal, and the upstream implementation was unavailable for review. [Archived documentation](https://landing-staging.lobehub.com/mcp/anvme-pixelmator-mcp) · [Package record](https://socket.dev/npm/package/pixelmator-mcp) |

## Runtime and architecture

Run the client and server in the logged-in macOS user's session. Each client launches the same installed Python executable over MCP standard input/output. The server needs no service account, listening port, model API key or secondary agent. The client chooses the next tool call. Pixelmator performs the edits. Files, recipes and run history live on the Mac. Text and preview images returned through MCP become visible to the calling client and may reach its configured model provider. Make previews explicitly requestable.

| Component | Implementation and responsibility |
| --- | --- |
| MCP entry point | A `pixelmator-mcp` console script with `serve` and `doctor` subcommands. Use the official Python MCP SDK, typed inputs and structured results. Lock a tested release and compatible Python version in milestone 1. Keep stdout exclusive to MCP traffic during `serve`. Send diagnostics to stderr. [Python SDK](https://py.sdk.modelcontextprotocol.io/get-started/installation/) |
| App resolver | Read a user-configured app path first, otherwise inspect standard application folders. Read each candidate's Info.plist with `plistlib`. Use the known standalone bundle ID `com.pixelmatorteam.pixelmator.x` as a starting point and verify edition evidence on the target Mac against Apple's paid listing. Record the canonical path, identifier, version and build. For multiple matching copies require an explicit path. Reject an invalid pin, a subscription-only installation or unresolvable edition ambiguity. Confirm the running process belongs to the resolved bundle before dispatch. [Paid Mac listing](https://apps.apple.com/us/app/pixelmator-pro/id1289583905) · [Reference resolver](https://github.com/teemukinos/creator-studio-mcp/blob/main/src/apps.ts) |
| Pixelmator scripting adapter | Run packaged AppleScript handlers via `/usr/bin/osascript` using Python subprocess argument arrays. Pass paths, replacement text and operation values as data. Bind the application reference to the validated installation and keep a reference to each job-owned document. Probe the installed scripting dictionary and verify operations on fixture copies. Maintain a capability table keyed by build. [Pixelmator scripting examples](https://macosxautomation.com/pixelmator-pro/index.html) |
| Computer-use adapter | Use macOS-only PyObjC dependencies for PID-scoped Accessibility (AX) queries, actions, window capture and pointer events. Prove each bridge on the chosen macOS baseline. Keep imports behind this adapter so the protocol and workflow code are portable. [Apple Accessibility API](https://developer.apple.com/documentation/applicationservices/1459374-axuielementcreateapplication) · [ScreenCaptureKit](https://developer.apple.com/documentation/screencapturekit) |
| Workflow runner | Validate versioned JSON recipes with Pydantic, resolve parameters, then dispatch steps through the same operation functions used by MCP tools. Use SQLite for run state, result paths and completed items. A per-user, OS-backed lock serializes Pixelmator access across client processes. |

Suggested package layout under `src/pixelmator_mcp/`: `server.py` for tool registration, `models.py` for shared types, `target.py` for app identity, `operations.py` for document operations, `macos/` for scripts and native adapters, and `workflows/` for recipe loading, execution and run state. Keep recipe examples and test fixtures outside the importable package. Package the AppleScript resources in the wheel and test an installed wheel from a different working directory.

## Tool contract

Keep the first toolset small enough that both clients can choose correctly. Add individual layer, selection or ML tools only after a real workflow needs them and a standalone fixture proves their behavior.

| Proposed tool | Inputs and useful results |
| --- | --- |
| `app_status` | Report selected edition evidence, app path/build, available operations, GUI-session availability and permission states by backend. Distinguish denied, granted and unknown. A status query should be usable before granting permission. |
| `document_info` | Accept a local file path. Return canvas dimensions and layer paths, types, visibility and bounds where supported. Allow opt-in text contents. Identify duplicate layer names so a recipe can choose a unique target. |
| `process_image` | Accept one input, an ordered list of supported edits and a new output path. Return actual format, dimensions and output path. Start with resize, named text replacement and export. Add crop, color adjustments and background removal after capability tests. |
| `preview` | Return a bounded PNG as MCP image content plus dimensions and a text description of what was captured. Generate document previews from an export of the working copy. Reserve window capture for UI observation. |
| `workflow_list`, `workflow_validate` | Discover installed recipes and their parameter schemas. Given a recipe ID and arguments, preview the ordered steps, resolved inputs, output collisions, required capabilities and UI use before any edit. |
| `workflow_run`, `run_status`, `run_cancel` | Start a validated run and return a run ID promptly. Status reports completed items, active step, errors and outputs. Cancellation stops at a documented safe boundary. Persist the last known state if a client disconnects. |
| `ui_observe`, `ui_act` | Observe the selected Pixelmator window, then perform one supported action using its observation ID. Return an updated observation or a specific reason to re-observe. Details follow below. |

Expose operation-specific errors as MCP tool errors with a stable code, a short human-readable message and relevant fields such as step, file or required permission. Reserve protocol errors for malformed MCP requests. Examples include `wrong_edition`, `ambiguous_layer`, `output_exists`, `app_busy`, `stale_observation` and `outcome_unknown`. Return paths and concise summaries by default. Large pixel buffers and complete layer trees should be requested deliberately.

## Computer use on the Mac

1. **Observe.** Bind an observation to the verified Pixelmator PID, window ID, bounds and current sheet. Return a bounded AX tree with roles, labels, supported actions and short-lived element IDs. On request, capture only the target window with ScreenCaptureKit. Include the image size, content rectangle and scale so a point in the preview can be translated to the window. [Apple Accessibility API](https://developer.apple.com/documentation/applicationservices/1459374-axuielementcreateapplication) · [ScreenCaptureKit](https://developer.apple.com/documentation/screencapturekit)
2. **Act.** Start with AX press, menu selection and value entry. Add click and drag for canvas controls that lack usable AX elements. Define pointer input in normalized window-content coordinates relative to the returned observation. Immediately before sending input, check process, window, bounds, foreground ownership, modal state and, for pointer events, the window under the point. End a drag cleanly on interruption. Return a fresh observation or a verifiable postcondition after each action.
3. **Handle focus and permissions.** Use document scripting for background edits. Make foreground interaction explicit in the tool description and recipe manifest. A locked session, unexpected dialog, changed focus or expired observation stops the action. Guide the user to grant Automation for Apple Events, Accessibility for UI control and Screen Recording for captures as needed. Report the host macOS actually attributes the permission to during testing with each client. Missing capture permission should still allow supported scripting operations.
4. **Prove a real workflow.** On a fixture, identify a menu command available in the purchased build that the scripting dictionary does not expose. An initial candidate is exporting predefined slices from a layered document. Verify expected file names, counts and dimensions. Also demonstrate a screenshot-guided canvas interaction on a disposable document. If a build lacks slice export, document the tested alternative and its observable result. A published automation experiment provides a starting point for investigating slices. [Pixelmator automation field report](https://coreydaley.dev/tools/pixelmator-pro/)

Keep native computer use client-neutral. A Claude or Codex session can perform the observe → act → verify loop with standard MCP text and image results. The release test must confirm that each client actually presents the image to its model. If a host cannot consume images, return the file path and AX summary and advertise semantic UI actions for that host.

## Custom workflows

Use a project-owned JSON schema with a `schema_version`, recipe ID, typed parameters, ordered steps and declared outputs. Load recipes from a user-configured local directory. Resolve typed parameter references as data, including paths containing spaces and text containing quotes. Parameter substitution only supplies values to registered operations. Add an operation by defining its schema, implementing it in the relevant adapter, declaring its capability and verifying it against a fixture. That makes it usable both directly and in recipes.

Illustrative recipe for the first end-to-end test:

```json
{
  "schema_version": 1,
  "id": "social-card",
  "parameters": {
    "template": {"type": "input_file"},
    "headline": {"type": "string"},
    "output": {"type": "new_file", "extension": ".png"}
  },
  "input": {"param": "template"},
  "steps": [
    {"op": "replace_text", "layer_path": ["Card", "Headline"], "text": {"param": "headline"}},
    {"op": "resize", "width": 1200, "preserve_aspect": true},
    {"op": "export", "format": "png", "path": {"param": "output"}}
  ]
}
```

Given a 1600 × 900 template, the fixture should produce a 1200 × 675 PNG. Assert the new text in the working document before export, verify the template checksum afterwards, and compare a stable image region to the expected change. Extend this recipe to a batch by passing rows of parameter values to the runner. Each row gets its own working copy, output and result. Surface missing fonts, absent or ambiguous layers, and output collisions before dispatch when detectable.

For custom computer-use recipes, store semantic selectors and expected postconditions, such as a menu becoming enabled or an export appearing. Resolve selectors against each fresh observation. Keep screenshot-guided exploration interactive until a tested sequence has a stable selector or visual check and a bounded timeout.

## Files, retries and simultaneous clients

- Configure local input, recipe and output roots in user settings. Canonicalize paths and check symlinks at access time. Use a per-run working directory and edit a private copy, including when the same source is already open with unsaved changes. Specify that file-based recipes read the saved version on disk. Close only documents the run opened.
- Stage each export on the destination filesystem, verify it, then publish with atomic no-clobber behavior by default. Reject input/output aliases, including links. A failed export must leave any previous destination readable. Keep successful batch outputs and record errors per item.
- Persist a caller-supplied request key and normalized argument digest before launching a run. A retry with the same key and arguments returns the existing run ID. Reusing the key with different arguments returns a conflict. Hold the cross-process app lock across a document edit or UI interaction sequence. Expire idle interactive leases so an abandoned client cannot block future work.
- Bound Apple Events, child processes and UI waits. A timeout can occur after the app has acted. Inspect the document or staged output before deciding whether to retry. Never automatically replay a click or type action with an unknown outcome. Mark interrupted jobs on startup, reconcile staged versus published outputs, and resume only items with known state. Release the app lock and clean up job-owned resources on normal cancellation.
- For the first release, the stdio process owns its worker. An unexpected process exit can interrupt a job. A later invocation can inspect or recover the journal. Keep long-run survival across host restarts as a separate milestone if actual batch workloads require a persistent local worker.

## Delivery milestones

| Milestone | Deliverable | Exit test |
| --- | --- | --- |
| 1. Establish the Mac baseline | Record macOS, app build, edition evidence, Python and MCP SDK versions. Build `doctor`, `serve`, app resolution and one read-only tool. Inspect the installed dictionary and create a small reproducible layered fixture. | Both clients call `app_status` and `document_info` against the purchased copy. Resolver tests cover standalone-only, both editions, subscription-only, duplicate copies, missing app and invalid pin. Capture real-machine evidence where both editions are available and label simulated cases. |
| 2. Ship document automation | Implement working-copy management, typed edit operations, export and preview. | Each client updates the fixture's headline, produces a 1200 × 675 PNG and receives the preview. The original file hash and user's open document are preserved. |
| 3. Ship saved workflows | Implement recipe validation, parameter binding, batch execution, run journal, cancellation and cross-client locking. | Run three variants with one deliberately invalid row. Report each outcome, preserve successes, retry without duplicating outputs, and exercise contention from Claude and Codex at the same time. |
| 4. Ship computer use | Implement AX observation and actions, target-window capture, then guarded canvas input. Record minimum supported macOS and app builds from the native tests. | Both clients complete a menu-only task. A visual action produces the expected change. Focus loss, stale screenshots, moved windows and denied permissions produce actionable outcomes. |
| 5. Package and release | Build a wheel, write macOS setup and client configuration, include a sample recipe and a troubleshooting guide. Publish a compatibility matrix listing exactly which operations and builds passed. | Install the wheel in a clean environment and complete the same recipe and UI smoke test from Claude and Codex. Verify status works when the optional UI backend is unavailable. |

Milestones 1 and 2 deliver the first usable server. Milestone 3 can proceed alongside native UI investigation once document targeting works. Treat layer creation, brand kits, user-defined Shortcuts and additional export formats as later additions driven by actual recipes.

## Client setup and verification

Both local clients should launch the same installed executable using its absolute path. These are intended setup examples **after** the console script exists. Replace the example executable path with the path on the Mac.

```sh
claude mcp add --transport stdio pixelmator -- /absolute/path/to/pixelmator-mcp serve
codex mcp add pixelmator -- /absolute/path/to/pixelmator-mcp serve
```

Document Claude Desktop's equivalent `mcpServers` entry with `command` set to that executable and `args` set to `["serve"]`. Test Claude Code and Codex CLI first, then record Claude Desktop results independently because a different launch host can change permissions and environment. [Claude Code MCP configuration](https://code.claude.com/docs/en/mcp) · [Codex MCP configuration](https://developers.openai.com/codex/mcp/)

| Test environment | Required coverage |
| --- | --- |
| Windows or macOS CI | Schema validation, parameter/path handling, simulated app selection, cross-client arbitration using a fake adapter, journal recovery and MCP stdio contract tests. Launch a subprocess and exercise tool discovery, tool calls, structured errors and image results through the Python SDK client. |
| Mac with the paid app | Real dictionary probes, non-ASCII paths and text, duplicate layers, dirty open documents, failed exports, format/dimension checks and source preservation. Test cancellation and forced process exit before and after output publication. |
| Interactive Mac desktop | Automation/Accessibility/capture permission combinations, locked screen, modal dialog, focus switch, window move, Retina scaling and multiple displays. Inspect screenshots for unrelated windows. Verify both clients can interpret a preview and select an element from a fresh observation. |

**First implementation ticket.** On the target Mac, resolve the purchased bundle, record its edition evidence and scripting dictionary, then expose just `app_status` and a read-only `document_info` over stdio. Run those two calls from Claude and Codex against the same fixture. This establishes the app identity, permissions and transport that every later milestone depends on.
