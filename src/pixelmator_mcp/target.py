"""Resolve and describe Pixelmator Pro installations without launching them.

This module is deliberately platform neutral so the resolver can be tested on
Windows and Linux as well as on macOS.  The live bundle's ``Info.plist`` is the
source of its identifier and version; the caller never dispatches based on an
application's display name alone.
"""

from __future__ import annotations

import os
import plistlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


STANDALONE_BUNDLE_ID = "com.pixelmatorteam.pixelmator.x"
CREATOR_STUDIO_BUNDLE_ID = "com.apple.pixelmator"
APP_PATH_ENV = "PIXELMATOR_PRO_APP_PATH"


class TargetResolutionError(RuntimeError):
    """An app target could not be selected safely."""

    def __init__(self, code: str, message: str, details: Mapping[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})


@dataclass(frozen=True, slots=True)
class AppTarget:
    path: Path
    bundle_id: str
    version: str | None
    build: str | None
    edition: str
    name: str
    evidence: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "bundle_id": self.bundle_id,
            "version": self.version,
            "build": self.build,
            "edition": self.edition,
            "name": self.name,
            "edition_evidence": list(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class AppCandidate:
    target: AppTarget | None
    path: Path
    bundle_id: str | None
    name: str | None
    error: str | None = None


def _bundle_info_path(app_path: Path) -> Path:
    """Return the standard Info.plist path for a .app bundle."""
    return app_path / "Contents" / "Info.plist"


def inspect_app(app_path: str | os.PathLike[str]) -> AppCandidate:
    """Read app metadata and classify known Pixelmator Pro editions.

    An explicit path is canonicalized before its Info.plist is read. Unknown
    Pixelmator-branded bundles are retained as ambiguous candidates instead of
    being assumed to be the one-time-purchase app.
    """
    raw_path = Path(app_path).expanduser()
    try:
        path = raw_path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        return AppCandidate(None, raw_path, None, None, f"path does not resolve: {exc}")
    if not path.is_dir() or path.suffix.lower() != ".app":
        return AppCandidate(None, path, None, None, "path is not an application bundle")

    info_path = _bundle_info_path(path)
    try:
        with info_path.open("rb") as stream:
            info = plistlib.load(stream)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        return AppCandidate(None, path, None, None, f"cannot read Info.plist: {exc}")
    if not isinstance(info, dict):
        return AppCandidate(None, path, None, None, "Info.plist is not a dictionary")

    bundle_id = _as_nonempty_str(info.get("CFBundleIdentifier"))
    name = _as_nonempty_str(info.get("CFBundleDisplayName")) or _as_nonempty_str(info.get("CFBundleName"))
    version = _as_nonempty_str(info.get("CFBundleShortVersionString"))
    build = _as_nonempty_str(info.get("CFBundleVersion"))
    if not bundle_id:
        return AppCandidate(None, path, None, name, "Info.plist has no CFBundleIdentifier")

    evidence: tuple[str, ...]
    if bundle_id == STANDALONE_BUNDLE_ID:
        edition = "standalone"
        evidence = ("bundle_id_matches_known_standalone",)
    elif bundle_id == CREATOR_STUDIO_BUNDLE_ID:
        edition = "creator_studio"
        evidence = ("bundle_id_matches_known_creator_studio",)
    elif "pixelmator" in (name or "").casefold():
        edition = "unknown"
        evidence = ("pixelmator_name_without_recognized_bundle_id",)
    else:
        edition = "unknown"
        evidence = ()

    target = AppTarget(
        path=path,
        bundle_id=bundle_id,
        version=version,
        build=build,
        edition=edition,
        name=name or path.stem,
        evidence=evidence,
    )
    return AppCandidate(target, path, bundle_id, name)


def _as_nonempty_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _standard_app_roots() -> tuple[Path, ...]:
    return (
        Path("/Applications"),
        Path.home() / "Applications",
    )


def _iter_app_bundles(roots: Iterable[Path], max_depth: int = 4) -> Iterable[Path]:
    """Walk only standard app roots, pruning traversal once a .app is found."""
    for root in roots:
        try:
            root = root.expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if root.is_file() and root.suffix.lower() == ".app":
            yield root
            continue
        if not root.is_dir():
            continue
        stack: list[tuple[Path, int]] = [(root, 0)]
        while stack:
            directory, depth = stack.pop()
            try:
                children = list(directory.iterdir())
            except OSError:
                continue
            for child in children:
                if child.suffix.lower() == ".app" and child.is_dir():
                    yield child
                    continue
                if depth < max_depth and child.is_dir() and not child.is_symlink():
                    stack.append((child, depth + 1))


def discover_candidates(search_dirs: Iterable[str | os.PathLike[str]] | None = None) -> list[AppCandidate]:
    """Find Pixelmator-branded apps in standard macOS Applications folders."""
    roots = tuple(Path(item).expanduser() for item in search_dirs) if search_dirs is not None else _standard_app_roots()
    results: list[AppCandidate] = []
    seen: set[str] = set()
    for candidate_path in _iter_app_bundles(roots):
        candidate = inspect_app(candidate_path)
        canonical_key = os.path.normcase(str(candidate.path))
        if canonical_key in seen:
            continue
        seen.add(canonical_key)
        if candidate.bundle_id in {STANDALONE_BUNDLE_ID, CREATOR_STUDIO_BUNDLE_ID} or (
            (candidate.name and "pixelmator" in candidate.name.casefold())
            or "pixelmator" in candidate.path.stem.casefold()
        ):
            results.append(candidate)
    return results


def resolve_app(
    configured_path: str | os.PathLike[str] | None = None,
    *,
    search_dirs: Iterable[str | os.PathLike[str]] | None = None,
    env: Mapping[str, str] | None = None,
) -> AppTarget:
    """Select exactly one known standalone Pixelmator Pro installation.

    An explicit argument takes priority, then ``PIXELMATOR_PRO_APP_PATH``, then
    the standard app folders. Multiple standalone copies require an explicit
    pin. The Creator Studio bundle is identified and rejected even if it is
    the only Pixelmator Pro installation present.
    """
    env_map = os.environ if env is None else env
    pin = configured_path if configured_path is not None else env_map.get(APP_PATH_ENV)
    if pin is not None:
        candidate = inspect_app(pin)
        if candidate.target is None:
            raise TargetResolutionError(
                "invalid_app_pin",
                "The configured Pixelmator Pro app path is invalid.",
                {"path": str(pin), "reason": candidate.error or "invalid application bundle"},
            )
        if candidate.target.edition == "creator_studio":
            raise TargetResolutionError(
                "wrong_edition",
                "The selected app is the Apple Creator Studio edition; this server requires the one-time-purchase Mac app.",
                {"target": candidate.target.as_dict()},
            )
        if candidate.target.edition != "standalone":
            raise TargetResolutionError(
                "edition_ambiguous",
                "The selected app's edition cannot be verified from its bundle identifier.",
                {"target": candidate.target.as_dict()},
            )
        return candidate.target

    candidates = discover_candidates(search_dirs)
    standalone = [c.target for c in candidates if c.target and c.target.edition == "standalone"]
    creator_studio = [c.target for c in candidates if c.target and c.target.edition == "creator_studio"]
    ambiguous = [c for c in candidates if c.target is None or c.target.edition == "unknown"]

    if len(standalone) > 1:
        raise TargetResolutionError(
            "ambiguous_app",
            "More than one standalone Pixelmator Pro installation was found. Set PIXELMATOR_PRO_APP_PATH to the copy to use.",
            {"candidates": [target.as_dict() for target in standalone]},
        )
    if len(standalone) == 1:
        return standalone[0]
    if ambiguous:
        raise TargetResolutionError(
            "edition_ambiguous",
            "A Pixelmator-branded app was found, but its edition cannot be verified from its bundle identifier.",
            {"candidates": [
                {"path": str(c.path), "bundle_id": c.bundle_id, "name": c.name, "reason": c.error}
                for c in ambiguous
            ]},
        )
    if creator_studio:
        raise TargetResolutionError(
            "wrong_edition",
            "Only the Apple Creator Studio edition was found; this server requires the one-time-purchase Mac app.",
            {"candidates": [target.as_dict() for target in creator_studio]},
        )
    raise TargetResolutionError("app_not_found", "No standalone Pixelmator Pro app was found in the standard Applications folders.")

