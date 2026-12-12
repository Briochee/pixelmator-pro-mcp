from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from pixelmator_mcp.target import (
    APP_PATH_ENV,
    CREATOR_STUDIO_BUNDLE_ID,
    STANDALONE_BUNDLE_ID,
    TargetResolutionError,
    resolve_app,
)


def _app(root: Path, name: str, bundle_id: str) -> Path:
    path = root / name
    info = path / "Contents" / "Info.plist"
    info.parent.mkdir(parents=True)
    with info.open("wb") as stream:
        plistlib.dump(
            {
                "CFBundleIdentifier": bundle_id,
                "CFBundleDisplayName": name.removesuffix(".app"),
                "CFBundleShortVersionString": "4.2.1",
                "CFBundleVersion": "40201",
            },
            stream,
        )
    return path


def test_resolves_single_standalone_app_and_preserves_bundle_metadata(tmp_path: Path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    standalone = _app(apps, "Pixelmator Pro.app", STANDALONE_BUNDLE_ID)
    target = resolve_app(search_dirs=[apps], env={})
    assert target.path == standalone.resolve()
    assert target.edition == "standalone"
    assert target.version == "4.2.1"
    assert target.build == "40201"


def test_standalone_remains_unambiguous_when_creator_studio_is_also_installed(tmp_path: Path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    standalone = _app(apps, "Pixelmator Pro.app", STANDALONE_BUNDLE_ID)
    _app(apps, "Pixelmator Pro Creator Studio.app", CREATOR_STUDIO_BUNDLE_ID)
    assert resolve_app(search_dirs=[apps], env={}).path == standalone.resolve()


def test_rejects_creator_studio_only_as_wrong_edition(tmp_path: Path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    creator = _app(apps, "Pixelmator Pro.app", CREATOR_STUDIO_BUNDLE_ID)
    with pytest.raises(TargetResolutionError) as captured:
        resolve_app(search_dirs=[apps], env={})
    assert captured.value.code == "wrong_edition"
    with pytest.raises(TargetResolutionError) as pinned:
        resolve_app(creator, search_dirs=[apps], env={})
    assert pinned.value.code == "wrong_edition"


def test_requires_explicit_pin_for_duplicate_standalone_copies(tmp_path: Path):
    first_root = tmp_path / "Applications"
    second_root = tmp_path / "Nested"
    first_root.mkdir()
    second_root.mkdir()
    first = _app(first_root, "Pixelmator Pro.app", STANDALONE_BUNDLE_ID)
    second = _app(second_root, "Pixelmator Pro Copy.app", STANDALONE_BUNDLE_ID)
    with pytest.raises(TargetResolutionError) as captured:
        resolve_app(search_dirs=[first_root, second_root], env={})
    assert captured.value.code == "ambiguous_app"
    assert resolve_app(first, search_dirs=[first_root, second_root], env={}).path == first.resolve()


def test_environment_pin_is_used_and_invalid_pin_does_not_fall_back(tmp_path: Path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    pinned = _app(apps, "Pixelmator Pro.app", STANDALONE_BUNDLE_ID)
    assert resolve_app(search_dirs=[], env={APP_PATH_ENV: str(pinned)}).path == pinned.resolve()
    with pytest.raises(TargetResolutionError) as captured:
        resolve_app(search_dirs=[apps], env={APP_PATH_ENV: str(tmp_path / "missing.app")})
    assert captured.value.code == "invalid_app_pin"


def test_refuses_unknown_pixelmator_bundle_identifier(tmp_path: Path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    _app(apps, "Pixelmator Pro.app", "com.example.pixelmator.pro")
    with pytest.raises(TargetResolutionError) as captured:
        resolve_app(search_dirs=[apps], env={})
    assert captured.value.code == "edition_ambiguous"


def test_reports_no_app_when_search_roots_are_empty(tmp_path: Path):
    with pytest.raises(TargetResolutionError) as captured:
        resolve_app(search_dirs=[tmp_path / "not-installed"], env={})
    assert captured.value.code == "app_not_found"
