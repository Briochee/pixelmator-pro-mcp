from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from pixelmator_mcp import operations


def _png_header(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)


def test_direct_export_does_not_replace_destination_created_after_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    input_root = tmp_path / "inputs"
    output_root = tmp_path / "outputs"
    input_root.mkdir()
    output_root.mkdir()
    source = input_root / "layered source.png"
    source.write_bytes(_png_header(1600, 900))
    destination = output_root / "social card.png"
    sentinel = b"another process created this file"

    monkeypatch.setenv("PIXELMATOR_MCP_INPUT_ROOTS", str(input_root))
    monkeypatch.setenv("PIXELMATOR_MCP_OUTPUT_ROOTS", str(output_root))
    monkeypatch.setattr(
        operations,
        "_document_info_native",
        lambda target, path, include_text, context=None: {"document": {"width": 1600, "height": 900}},
    )

    def fake_script_run(target, script, args, *, mutating, context=None):
        staging_path = Path(args[2])
        staging_path.write_bytes(_png_header(1600, 900))
        # The requested destination was missing during _resolve_output().
        # Simulate another process creating it before atomic publication.
        destination.write_bytes(sentinel)
        return "OK"

    monkeypatch.setattr(operations, "_script_run", fake_script_run)
    with pytest.raises(operations.OperationError) as captured:
        operations._process_image(
            {"input_path": str(source), "edits": [], "output_path": str(destination)},
            context=None,
            target=SimpleNamespace(path=Path("/Applications/Pixelmator Pro.app")),
        )

    assert captured.value.code == "output_exists"
    assert destination.read_bytes() == sentinel
    assert list(output_root.glob(".*.staging.png")) == []


def test_path_policy_rejects_output_inside_source_pxd_package(tmp_path: Path):
    source = tmp_path / "source.pxd"
    source.mkdir()
    (source / "document.json").write_text("{}", encoding="utf-8")
    with pytest.raises(operations.OperationError) as captured:
        operations._resolve_output(source / "preview.png", source)
    assert getattr(captured.value, "code", None) == "input_output_alias"
