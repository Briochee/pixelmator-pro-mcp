# macOS native adapter smoke checks

The native adapters run only in a logged-in macOS desktop session. Windows and Linux can run the resolver and guard tests, but they cannot verify Apple Events, Pixelmator's scripting dictionary, Accessibility, ScreenCaptureKit, or real pointer delivery.

## App identity and prerequisites

The resolver selects the standalone Mac app from its `Info.plist` bundle identifier and version metadata. Pin it when discovery finds more than one copy:

```sh
export PIXELMATOR_PRO_APP_PATH="/Applications/Pixelmator Pro.app"
```

Apple documents that the Creator Studio and one-time-purchase Pixelmator Pro apps have different icons and can both be installed. Compare the selected app's icon with [Apple's edition guide](https://support.apple.com/en-us/127131). The [one-time-purchase App Store listing](https://apps.apple.com/us/app/pixelmator-pro/id1289583905) is the resolver's standalone product evidence. The installed bundle metadata remains the runtime identity check; the Mac smoke report should record the path, bundle ID, app version and build. Unknown Pixelmator bundle IDs are rejected as ambiguous.

Install the package and optional macOS bridge dependencies in the Python environment used by the MCP client:

```sh
python3 -m pip install -e '.[macos,dev]'
```

Apple's references for the bridge calls are [PID-bound Accessibility objects](https://developer.apple.com/documentation/applicationservices/1459374-axuielementcreateapplication), [single-frame ScreenCaptureKit capture](https://developer.apple.com/documentation/screencapturekit/scscreenshotmanager/captureimage%28contentfilter%3Aconfiguration%3Acompletionhandler%3A), and [Core Graphics events](https://developer.apple.com/documentation/coregraphics/cgevent). The screenshot call takes `SCStreamConfiguration`. Pointer events are sent with `CGEventPostToPid`; if the installed Quartz bridge does not expose PID-scoped posting, pointer actions stop without sending a global event.

## Create and verify a disposable document

Create a folder for the fixture and output. The fixture creator makes a 1600 × 900 `.pxd` with nested `Card/Headline` layers. The smoke run makes a private working copy, replaces the headline, resizes it to 1200 × 675, exports a PNG through a sibling staging file, and publishes only if the destination is new.

```sh
mkdir -p "$HOME/Pixelmator MCP Smoke"
pixelmator-native-smoke \
  --create-fixture \
  --fixture "$HOME/Pixelmator MCP Smoke/native-fixture.pxd" \
  --output "$HOME/Pixelmator MCP Smoke/native-output.png"
```

The same module is available from a source checkout or wheel:

```sh
python3 -m pixelmator_mcp.macos.smoke \
  --create-fixture \
  --fixture "$HOME/Pixelmator MCP Smoke/native-fixture.pxd" \
  --output "$HOME/Pixelmator MCP Smoke/native-output.png"
```

The command fails if the destination exists. For a fixture already created, omit `--create-fixture` and choose a new output path. Its JSON result records the target app metadata, the original package SHA-256, verified headline, canvas dimensions and PNG size. The original fixture is never edited; the temporary working copy is removed at process exit.

The first Apple Event can trigger macOS Automation permission for the host process (Terminal, the Python executable, or the MCP client). Allow the host to control Pixelmator Pro in **System Settings → Privacy & Security → Automation**. The native document check also needs the installed app's scripting dictionary. `app_status` reports the dictionary probe, but actual fixture execution is the build-specific capability evidence.

## Semantic menu check

Open the fixture in the standalone Pixelmator app and bring its document window to the front. Then run:

```sh
pixelmator-native-smoke --ui-menu-only
```

The smoke check obtains a fresh AX observation, selects **File → Export for Web…**, and requires a fresh observation to show a sheet whose accessible title contains “Export”. The JSON output reports `verified: true` and the observed window identity. This is the reproducible menu-only alternative when slice export is unavailable or differs by build. The export sheet remains open so its visible state is reviewable; close it with Cancel or Escape after recording the result.

If the installed build labels the menu item differently or does not expose that command, inspect a fresh `ui_observe` result and record the app version, exact menu label, expected visible state and observed result before adapting a recipe. Do not reuse an observation ID after an action or after focus/window changes.

To also verify capture, grant **System Settings → Privacy & Security → Screen Recording** to the host and run:

```sh
pixelmator-native-smoke --ui-menu-only --capture-window
```

This captures only the selected Pixelmator window, with a maximum dimension of 1280 pixels, and reports image dimensions without printing the image bytes. Capture requires macOS 14 or later and the ScreenCaptureKit bridge. The screen image is returned in `ui_observe` MCP responses when a caller requests `capture: true`.

## Screenshot-guided pointer check

Use a disposable fixture with the Pixelmator document frontmost. Grant **Accessibility** permission to the actual host process and **Screen Recording** if you need to use the returned screenshot. Call `ui_observe` with `capture: true`, identify a visible canvas layer from the image, then issue one `ui_act` drag with normalized start and end points relative to the returned window content rectangle. The adapter rechecks session, frontmost app, process path, window ID, bounds, title/document identity, modal state and the top window under every intermediate drag point. It sends each event only to the observed PID. If any guard changes mid-drag, it releases the button only to that same PID and returns `outcome_unknown`; inspect the document before trying again.

For an observable result, drag the fixture's `Headline` text to a visibly different canvas position, save the disposable fixture in Pixelmator, then call `document_info` with `include_text: true`. Record the original and new `Headline` bounds and confirm the text remains “Fixture headline”. Regenerate the fixture before repeating. This is a manual Mac check because the canvas point depends on window placement, display scaling, and app chrome.

## Release record

Record the following for each tested Mac and client host:

- macOS version, Python version, package version, Pixelmator app path, bundle ID, app version and build;
- whether the app icon and bundle metadata matched the one-time-purchase edition;
- scripting dictionary probe and smoke result;
- Automation, Accessibility and Screen Recording states;
- fixture and output hashes/dimensions;
- whether the menu path and postcondition were visible;
- whether the screenshot was limited to the target window;
- pointer test coordinates, before/after layer bounds and any guard rejection;
- exact host process macOS attributed the permissions to.

No live Mac results are included with this source implementation. Those items remain pending until the commands above run on a Mac with the paid app installed.
