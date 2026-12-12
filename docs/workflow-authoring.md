# Workflow authoring

Recipes are versioned JSON data. The server loads bundled examples and, optionally, user recipes from `PIXELMATOR_MCP_RECIPE_DIR` at startup. Restart the server after changing recipe files. User recipes replace bundled recipes with the same ID. The complete machine-readable definition is [recipe-v1.schema.json](../src/pixelmator_mcp/resources/schema/recipe-v1.schema.json).

## Recipe shape and operations

Each recipe has a `schema_version`, unique lowercase `id`, typed `parameters`, and an ordered `steps` list. File-based recipes also declare an `input` parameter reference. `outputs` declares new output parameters and formats.

Supported parameter types are `string`, `integer`, `number`, `boolean`, `input_file`, and `new_file`. A `new_file` parameter declares its expected extension. Parameter references use `{"param":"name"}` as data; path strings and text values are passed to registered operations without shell interpolation.

The document operations are:

- `replace_text`: requires a unique `layer_path` and literal text or a string parameter reference.
- `resize`: requires an integer `width`; `preserve_aspect` defaults to true.
- `export`: requires a supported format and a new destination path. Workflow exports currently support PNG and JPEG. Existing destinations are rejected.
- `ui_menu`: selects a declared menu path in the active Pixelmator window and checks an explicit `expected` postcondition. UI recipes target `active_gui` and cannot also declare a saved file `input`.

Operations run through the same dispatcher as MCP tools. A recipe cannot introduce Python, AppleScript, shell commands, arbitrary paths to code, or an unregistered operation.

## Bundled recipes

The bundled [`social-card.json`](../src/pixelmator_mcp/resources/recipes/social-card.json) accepts a saved template, a headline, and a new PNG path. It replaces `Card/Headline`, resizes to 1200 pixels wide while preserving aspect ratio, then exports the PNG. A 1600 × 900 source should produce a 1200 × 675 result.

The bundled [`ui-export-menu.json`](../src/pixelmator_mcp/resources/recipes/ui-export-menu.json) selects **File → Export for Web…** in the active document and checks for the export sheet. This workflow uses the foreground UI. Validate it first and close or cancel the sheet after verifying it.

## Saved file workflow

The first file input is a saved version on disk. A `.pxd` Finder package or supported flat image is copied into a private run directory before any operation is dispatched. The source stays untouched. Output parameters are new destinations; the server stages each export beside its destination and publishes it atomically without replacing an existing file.

Set `PIXELMATOR_MCP_INPUT_ROOTS` and `PIXELMATOR_MCP_OUTPUT_ROOTS` to restrict inputs and exports. Separate multiple roots with the platform path separator (`:` on macOS, `;` on Windows). When a root list is empty, explicitly supplied local paths are allowed. Symlinks are resolved at access time; outputs inside their source `.pxd` package, source aliases, existing paths, and case-insensitive collisions are rejected.

File recipes use the saved version on disk, make a private working copy, close only documents they opened, and leave the source file unchanged. They do not edit unsaved changes in an already open source document.

## Semantic UI workflow

UI recipes must declare `"target_document":"active_gui"`, omit `input`, and contain only `ui_menu` steps. This explicitly means the recipe can act on the document the user already has open. The workflow does not claim ownership of or close that document. It holds the shared Pixelmator lock for the complete sequence, observes before every menu action, and verifies the active document identity again before continuing.

Example:

```json
{
  "schema_version": 1,
  "id": "open-export-sheet",
  "target_document": "active_gui",
  "parameters": {},
  "steps": [
    {
      "op": "ui_menu",
      "menu_path": ["File", "Export for Web…"],
      "expected": {"kind": "sheet_visible", "value": "Export"}
    }
  ]
}
```

Supported semantic conditions are `sheet_visible` (optional `value` substring), `window_title_contains` (`value` required), `element_exists` (at least one of `label` or `role`), and `menu_item_enabled` (`menu_path` required). The condition is passed to the native adapter, which must return `verified: true` before a step is considered complete. Native support requires macOS, the target app, and a usable Accessibility session; validate the menu label and condition on the installed app build before relying on a custom UI recipe.

## Validate, run, and batch

1. Put recipe JSON files in the directory configured by `PIXELMATOR_MCP_RECIPE_DIR`.
2. Call `workflow_list` to check whether each recipe loaded and inspect its parameter schema.
3. Call `workflow_validate` with a recipe ID and arguments. Review resolved paths, ordered steps, required capabilities, UI use, document ownership, and output collisions.
4. Call `workflow_run` with either a single `arguments` object or a `rows` array for a batch. Do not supply both. An optional `request_key` makes an identical retry return the original run; reusing a key with different arguments reports `idempotency_conflict`.
5. Poll `run_status` for completed steps, per-item outcomes, errors, and outputs. Use `run_cancel` to request cancellation at a safe boundary.

Each batch row is planned independently before launch. Invalid rows and duplicate output destinations are reported per item; valid rows still run and their outputs are preserved. Keep output filenames unique across the batch.

Cancellation stops at the next safe step boundary. A native action already in progress completes or returns its bounded error before cancellation takes effect. Unknown UI outcomes are never replayed automatically.

## Run journal and recovery

The run journal is stored in SQLite under the per-user state directory. On the next server start, abandoned runs are marked interrupted. A staged export is reconciled only if its journaled SHA-256 matches; UI or document operations with an unknown outcome are not automatically replayed. Successful batch outputs remain available even when another row fails.

## Test before sharing

Keep a disposable layered `.pxd` fixture with a unique `Card/Headline` path. Run `document_info`, then `workflow_validate`, then a single `workflow_run`. Verify the output format, pixel dimensions, text change, source checksum, and any already-open document. For UI recipes, use a disposable document and fresh observations; the UI lock is released by `ui_release` or when its idle lease expires.
