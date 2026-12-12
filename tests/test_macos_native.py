from __future__ import annotations

import base64
import sys
import types
from pathlib import Path

import pytest

from pixelmator_mcp import operations
from pixelmator_mcp.macos import accessibility, applescript, capture, pointer, runtime
from pixelmator_mcp.macos.accessibility import NativeUIError, UIObservation
from pixelmator_mcp.macos.applescript import ScriptExecutionError
from pixelmator_mcp.macos.pointer import PointerError
from pixelmator_mcp.macos import smoke
from pixelmator_mcp.target import AppTarget


def _target(path: Path) -> AppTarget:
    return AppTarget(path, "com.pixelmatorteam.pixelmator.x", "4.0", "1", "standalone", "Pixelmator Pro", ())


def _b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def test_mac_adapters_are_import_safe_and_report_unsupported_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(sys, "platform", "win32")
    assert operations.dispatch_operation("app_status", {})["available"] is False
    target = _target(tmp_path / "Pixelmator Pro.app")
    for invoke in (
        lambda: applescript.run_script(target, "document_info.applescript", []),
        lambda: applescript.probe_dictionary(target),
        lambda: accessibility.observe_window(target),
        lambda: capture.capture_window(1, 2),
        lambda: pointer.click(10, 10, pid=1),
    ):
        with pytest.raises((ScriptExecutionError, NativeUIError, capture.CaptureError, PointerError)) as captured:
            invoke()
        assert captured.value.code == "unsupported_platform"


def test_all_applescripts_are_packaged_and_data_driven():
    expected = {
        "create_fixture.applescript",
        "document_info.applescript",
        "export.applescript",
        "process_image.applescript",
        "replace_text.applescript",
        "resize.applescript",
    }
    for script_name in expected:
        with applescript.packaged_script(script_name) as script_path:
            source = script_path.read_text(encoding="utf-8")
            assert "on run argv" in source
            assert "item 1 of argv" in source


def test_native_smoke_errors_do_not_print_embedded_screenshot_bytes():
    cleaned = smoke._strip_image_payloads(
        {"observation": {"image": {"mime_type": "image/png", "png_base64": "secret", "width": 100}}}
    )
    assert cleaned == {"observation": {"image": {"mime_type": "image/png", "image_payload_omitted": True, "width": 100}}}


def test_document_info_parser_preserves_nested_names_and_raw_human_stdout(tmp_path: Path):
    stdout = "\n".join(
        (
            f"DOC\t1600\t900\t72\t{_b64('Fixture — Card')}",
            f"L\t1\t{_b64('Card')}\t{_b64('Card')}\t{_b64('group')}\ttrue\t0\t0\t1600\t900\t",
            f"L\t1/1\t{_b64('Card')}.{_b64('Headline/EN')}\t{_b64('Headline/EN')}\t{_b64('text')}\ttrue\t10\t20\t500\t100\t{_b64('Café — Headline')}",
        )
    )
    parsed = operations._parse_document_info(stdout, path=tmp_path / "fixture.pxd", include_text=True)
    assert parsed["document"]["name"] == "Fixture — Card"
    assert parsed["layers"][1]["layer_path"] == ["Card", "Headline/EN"]
    assert parsed["layers"][1]["text"] == "Café — Headline"
    assert parsed["layers"][1]["index_path"] == [1, 1]


def test_osascipt_uses_human_stdout_and_drains_large_output(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(sys, "platform", "darwin")
    import pixelmator_mcp.macos.runtime as runtime_module

    running = runtime.RunningApp(123, "com.pixelmatorteam.pixelmator.x", str(tmp_path / "Pixelmator Pro.app"), True, False)
    monkeypatch.setattr(runtime_module, "ensure_target_running", lambda path, bundle_id: running)
    monkeypatch.setattr(runtime_module, "verify_target_process", lambda path, bundle_id, pid: running)

    class FakeProcess:
        returncode = 0

        def __init__(self):
            self.calls = 0

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise applescript.subprocess.TimeoutExpired("osascript", timeout)
            return ("L\t" + "x" * 100_000, "")

        def poll(self):
            return None

    process = FakeProcess()
    launched: dict[str, object] = {}

    def fake_popen(argv, **kwargs):
        launched["argv"] = argv
        launched["process"] = process
        return process

    monkeypatch.setattr(applescript.subprocess, "Popen", fake_popen)
    result = applescript.run_script(_target(Path(running.path)), "document_info.applescript", [])
    assert len(result) > 100_000
    assert process.calls >= 2
    assert launched["argv"][1:3] == ["-s", "h"]


def test_target_process_verification_rejects_same_id_copy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    app_path = tmp_path / "Pinned.app"
    other_path = tmp_path / "Other.app"
    app_path.mkdir()
    other_path.mkdir()
    other = runtime.RunningApp(202, "com.pixelmatorteam.pixelmator.x", str(other_path), True, False)
    monkeypatch.setattr(runtime, "running_applications", lambda bundle_id: [other])
    with pytest.raises(RuntimeError, match="does not match"):
        runtime.verify_target_process(app_path, "com.pixelmatorteam.pixelmator.x", other.pid)


def test_target_process_verification_rejects_duplicate_processes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    app_path = tmp_path / "Pinned.app"
    app_path.mkdir()
    processes = [
        runtime.RunningApp(201, "com.pixelmatorteam.pixelmator.x", str(app_path), True, False),
        runtime.RunningApp(202, "com.pixelmatorteam.pixelmator.x", str(app_path), False, True),
    ]
    monkeypatch.setattr(runtime, "running_applications", lambda bundle_id: processes)
    with pytest.raises(RuntimeError, match="More than one"):
        runtime.verify_target_process(app_path, "com.pixelmatorteam.pixelmator.x", 201)


def test_pointer_refuses_global_hid_fallback_and_posts_only_to_pid():
    calls: list[tuple[int, object]] = []
    quartz_without_pid = types.SimpleNamespace(
        CGEventCreateMouseEvent=lambda *args: object(),
        CGEventPost=lambda *args: pytest.fail("global HID posting must never be used"),
    )
    with pytest.raises(PointerError) as captured:
        pointer._post(quartz_without_pid, 1, 10, 10, 0, pid=50)
    assert captured.value.code == "pid_scoped_input_unavailable"

    quartz = types.SimpleNamespace(
        CGEventCreateMouseEvent=lambda *args: "event",
        CGEventPostToPid=lambda pid, event: calls.append((pid, event)),
        CGEventPost=lambda *args: pytest.fail("global HID posting must never be used"),
    )
    pointer._post(quartz, 1, 10, 10, 0, pid=51)
    assert calls == [(51, "event")]


def test_expected_postconditions_validate_schema_and_exact_menu_path():
    tree = {
        "label": "Pixelmator Pro",
        "children": [
            {
                "label": "File",
                "children": [{"label": "Export", "enabled": True, "children": []}],
            },
            {"label": "Edit", "children": [{"label": "Export", "enabled": True, "children": []}]},
        ],
    }
    assert accessibility._validate_expected(
        {"kind": "menu_item_enabled", "menu_path": ["File", "Export"]}, tree, {}
    ) is True
    assert accessibility._validate_expected(
        {"kind": "menu_item_enabled", "menu_path": ["File", "Save"]}, tree, {}
    ) is False
    with pytest.raises(NativeUIError) as captured:
        accessibility._validate_expected_schema({"kind": "sheet_visible", "value": "Export", "unexpected": True})
    assert captured.value.code == "invalid_expected"


def test_malformed_expected_is_rejected_before_focus_or_action(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(sys, "platform", "darwin")
    target = _target(tmp_path / "Pinned.app")
    observation = UIObservation(
        observation_id="observation",
        target_path=str(target.path.resolve(strict=False)),
        bundle_id=target.bundle_id,
        pid=51,
        window_id=7,
        title="Fixture.pxd",
        document_id="file:///Fixture.pxd",
        bounds={"x": 0.0, "y": 0.0, "width": 800.0, "height": 600.0},
        sheet_identity=None,
        observed_at=0.0,
        captured=False,
        scale_x=1.0,
        scale_y=1.0,
        app_element=object(),
        window_element=object(),
        element_ids={},
        tree={},
    )
    monkeypatch.setattr(accessibility, "accessibility_permission", lambda: "granted")
    monkeypatch.setattr(accessibility, "get_observation", lambda observation_id: observation)
    monkeypatch.setattr(accessibility, "_guard_focus", lambda *_args: pytest.fail("focus/action guard must not run"))
    with pytest.raises(NativeUIError) as captured:
        accessibility.act_on_observation(
            target,
            {"observation_id": "observation", "action": "press", "element_id": "e1", "expected": {"kind": "invalid"}},
        )
    assert captured.value.code == "invalid_expected"


def test_postcondition_cannot_verify_against_a_different_window(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    target_path = str((tmp_path / "Pinned.app").resolve(strict=False))
    observation = UIObservation(
        observation_id="old",
        target_path=target_path,
        bundle_id="com.pixelmatorteam.pixelmator.x",
        pid=51,
        window_id=7,
        title="Fixture.pxd",
        document_id="file:///Fixture.pxd",
        bounds={"x": 0.0, "y": 0.0, "width": 800.0, "height": 600.0},
        sheet_identity=None,
        observed_at=0.0,
        captured=False,
        scale_x=1.0,
        scale_y=1.0,
        app_element=object(),
        window_element=object(),
        element_ids={},
        tree={},
    )
    refreshed = {
        "observation_id": "fresh",
        "target": {"pid": 51},
        "window": {"id": 99, "title": "Export", "document_id": observation.document_id},
        "ax_tree": {"label": "Export", "children": []},
        "image": {"png_base64": "AAAA", "width": 80, "height": 60},
    }
    monkeypatch.setattr(accessibility, "_refresh_observation", lambda *_args: refreshed)
    with pytest.raises(NativeUIError) as captured:
        accessibility._snapshot_after_action(observation, {"kind": "window_title_contains", "value": "Export"}, {"action": "press"})
    assert captured.value.code == "outcome_unknown"
    assert captured.value.details["observation"]["observation_id"] == "fresh"


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        ({"kCGSSessionOnConsoleKey": True}, ("available", False)),
        ({"kCGSSessionOnConsoleKey": True, "CGSSessionScreenIsLocked": True}, ("locked", True)),
        ({"kCGSSessionOnConsoleKey": False}, ("unavailable", None)),
        ({"kCGSessionOnConsoleKey": True}, ("unknown", None)),
    ],
)
def test_gui_session_requires_console_and_uses_current_windowserver_key(monkeypatch: pytest.MonkeyPatch, session, expected):
    monkeypatch.setattr(sys, "platform", "darwin")
    quartz = types.ModuleType("Quartz")
    quartz.CGSessionCopyCurrentDictionary = lambda: session
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    assert runtime.gui_session_state() == expected

