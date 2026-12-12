"""Path validation and atomic publication helpers.

Paths are resolved at the point of access so a symlink cannot silently change
the object that a workflow edits or publishes. Output publication is
no-clobber: a verified staging file is linked into place atomically, then the
staging name is removed.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


class PathPolicyError(ValueError):
    """A path failed workflow safety checks."""

    def __init__(self, code: str, message: str, *, details: dict[str, object] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _path_key(path: Path) -> str:
    """A conservative comparison key that also catches case-only aliases."""
    return os.path.normcase(str(path)).casefold()


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while block := source.read(chunk_size):
            digest.update(block)
    return digest.hexdigest()


def sha256_path(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Hash a regular file or a safe Finder ``.pxd`` package tree."""
    target = Path(path)
    if target.is_file():
        return sha256_file(target, chunk_size=chunk_size)
    if not target.is_dir() or target.suffix.casefold() != ".pxd":
        raise PathPolicyError("input_not_file", f"Input must be a file or a .pxd package: {target}", details={"path": str(target)})
    digest = hashlib.sha256()
    _validate_package_tree(target)
    for entry in sorted(target.rglob("*"), key=lambda item: item.relative_to(target).as_posix().casefold()):
        relative = entry.relative_to(target).as_posix().encode("utf-8", errors="surrogateescape")
        digest.update(b"D\0" if entry.is_dir() else b"F\0")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        if entry.is_file():
            digest.update(bytes.fromhex(sha256_file(entry, chunk_size=chunk_size)))
    return digest.hexdigest()


def _validate_package_tree(root: Path) -> None:
    """Reject symlinks and special files nested inside a package."""
    for entry in root.rglob("*"):
        try:
            mode = entry.lstat().st_mode
        except OSError as error:
            raise PathPolicyError("unsafe_package", f"Cannot inspect package entry: {entry}", details={"path": str(entry)}) from error
        if stat.S_ISLNK(mode):
            raise PathPolicyError("unsafe_package", "Symbolic links inside .pxd packages are not supported", details={"path": str(entry)})
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise PathPolicyError("unsafe_package", "Special files inside .pxd packages are not supported", details={"path": str(entry)})


def find_casefold_collision(path: Path) -> Path | None:
    """Return an existing sibling whose name aliases ``path`` by case."""
    parent = path.parent
    if not parent.is_dir():
        return None
    target_key = path.name.casefold()
    try:
        for sibling in parent.iterdir():
            if sibling.name.casefold() == target_key:
                return sibling
    except OSError as error:
        raise PathPolicyError("path_unavailable", f"Cannot inspect output directory: {error}", details={"path": str(parent)}) from error
    return None


@dataclass(slots=True)
class FilePolicy:
    """Resolve workflow inputs and destinations and enforce configured roots.

    If a root list is configured, paths must resolve beneath one of its roots.
    An empty list means the caller has not configured a restriction and an
    explicitly supplied local path is accepted.
    """

    input_roots: tuple[Path, ...] = field(default_factory=tuple)
    output_roots: tuple[Path, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        self.input_roots = tuple(Path(root).expanduser().resolve() for root in self.input_roots)
        self.output_roots = tuple(Path(root).expanduser().resolve() for root in self.output_roots)

    def resolve_input(self, value: str | Path) -> Path:
        candidate = Path(value).expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise PathPolicyError("input_not_found", f"Input file does not exist or cannot be resolved: {candidate}", details={"path": str(candidate)}) from error
        is_package = resolved.is_dir() and resolved.suffix.casefold() == ".pxd"
        if not resolved.is_file() and not is_package:
            raise PathPolicyError("input_not_file", f"Input path is not a regular file: {resolved}", details={"path": str(resolved)})
        if is_package:
            _validate_package_tree(resolved)
        self._check_root(resolved, self.input_roots, "input")
        return resolved

    def resolve_output(self, value: str | Path, *, inputs: Iterable[Path] = (), must_be_new: bool = True) -> Path:
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        if not candidate.name or candidate.name in {".", ".."}:
            raise PathPolicyError("invalid_output_path", "Output path must include a file name", details={"path": str(candidate)})
        try:
            parent = candidate.parent.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise PathPolicyError("output_directory_missing", f"Output directory does not exist or cannot be resolved: {candidate.parent}", details={"path": str(candidate.parent)}) from error
        if not parent.is_dir():
            raise PathPolicyError("output_directory_missing", f"Output parent is not a directory: {parent}", details={"path": str(parent)})
        resolved = parent / candidate.name
        self._check_root(resolved, self.output_roots, "output")

        for source in inputs:
            source_resolved = Path(source).resolve(strict=True)
            if source_resolved.is_dir() and source_resolved.suffix.casefold() == ".pxd" and _is_within(resolved, source_resolved):
                raise PathPolicyError(
                    "input_output_alias",
                    "An output cannot be written inside its source .pxd package",
                    details={"input": str(source_resolved), "output": str(resolved)},
                )
            if _path_key(source_resolved) == _path_key(resolved):
                raise PathPolicyError("input_output_alias", "An output path cannot alias an input file", details={"input": str(source_resolved), "output": str(resolved)})
            try:
                if resolved.exists() and os.path.samefile(source_resolved, resolved):
                    raise PathPolicyError("input_output_alias", "An output path cannot alias an input file", details={"input": str(source_resolved), "output": str(resolved)})
            except FileNotFoundError:
                pass

        collision = find_casefold_collision(resolved)
        if must_be_new and collision is not None:
            raise PathPolicyError("output_exists", f"Output already exists: {collision}", details={"path": str(resolved), "existing_path": str(collision)})
        if not must_be_new and collision is not None and collision != resolved:
            # Do not follow a differently-cased name on filesystems that may
            # be case insensitive. It can refer to the same directory entry.
            resolved = collision.resolve(strict=False)
        return resolved

    def _check_root(self, path: Path, roots: tuple[Path, ...], kind: str) -> None:
        if roots and not any(_is_within(path, root) for root in roots):
            raise PathPolicyError("path_outside_allowed_roots", f"{kind.title()} path is outside configured {kind} roots", details={"path": str(path), "allowed_roots": [str(root) for root in roots]})

    @staticmethod
    def create_working_copy(source: Path, working_dir: Path) -> Path:
        """Copy the saved input into a private, run-owned working directory."""
        working_dir.mkdir(parents=True, exist_ok=False)
        extension = source.suffix
        destination = working_dir / f"working-copy{extension}"
        if source.is_dir():
            if extension.casefold() != ".pxd":
                raise PathPolicyError("input_not_file", f"Directory inputs must be .pxd packages: {source}", details={"path": str(source)})
            _validate_package_tree(source)
            shutil.copytree(source, destination, symlinks=False)
        else:
            shutil.copy2(source, destination)
        return destination

    @staticmethod
    def staging_path(destination: Path, run_id: str, step_index: int) -> Path:
        """Reserve a unique sibling name on the destination filesystem."""
        token = secrets.token_hex(8)
        extension = destination.suffix
        stem = destination.name[: -len(extension)] if extension else destination.name
        candidate = destination.with_name(f".{stem}.{run_id}.{step_index}.{token}.staging{extension}")
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(candidate, flags, 0o600)
            os.close(fd)
            candidate.unlink()
        except OSError as error:
            raise PathPolicyError("staging_failed", f"Cannot reserve a staging path beside {destination}: {error}", details={"path": str(candidate)}) from error
        return candidate


def atomic_publish(staging: str | Path, destination: str | Path, *, expected_sha256: str | None = None) -> None:
    """Publish a staged file without ever replacing an existing destination.

    ``os.link`` provides atomic create-if-absent semantics on the same
    filesystem. If the filesystem does not support hard links, this fails
    closed instead of falling back to an overwriting rename.
    """
    stage = Path(staging)
    target = Path(destination)
    try:
        stage_info = stage.lstat()
    except OSError as error:
        raise PathPolicyError("staging_missing", f"Staged output is missing: {stage}", details={"path": str(stage)}) from error
    if not stat.S_ISREG(stage_info.st_mode):
        raise PathPolicyError("staging_invalid", "Staged output must be a regular file", details={"path": str(stage)})
    if stage.stat().st_size == 0:
        raise PathPolicyError("staging_invalid", "Staged output is empty", details={"path": str(stage)})
    if expected_sha256 and sha256_file(stage) != expected_sha256:
        raise PathPolicyError("staging_changed", "Staged output changed after verification", details={"path": str(stage)})
    if target.exists() or find_casefold_collision(target) is not None:
        raise PathPolicyError("output_exists", f"Output already exists: {target}", details={"path": str(target)})
    if stage.parent.resolve() != target.parent.resolve():
        raise PathPolicyError("staging_wrong_filesystem", "Staged output must be in the destination directory", details={"staging": str(stage), "destination": str(target)})
    try:
        stage_fd = os.open(stage, os.O_RDONLY)
        try:
            os.fsync(stage_fd)
        finally:
            os.close(stage_fd)
    except OSError:
        # Some filesystems do not support fsync on read-only handles. The
        # no-clobber link remains atomic even when durability cannot be
        # strengthened here.
        pass
    try:
        if os.name == "nt":
            # Windows disallows hard-link creation in some managed runtimes.
            # Same-volume rename is atomic and fails if the destination exists.
            os.rename(stage, target)
        else:
            os.link(stage, target)
    except FileExistsError as error:
        raise PathPolicyError("output_exists", f"Output already exists: {target}", details={"path": str(target)}) from error
    except OSError as error:
        raise PathPolicyError("publish_failed", f"Could not atomically publish output: {error}", details={"staging": str(stage), "destination": str(target)}) from error
    try:
        if os.name != "nt":
            try:
                directory_fd = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
    finally:
        try:
            stage.unlink(missing_ok=True)
        except OSError:
            # The published link is already committed; a leftover staging
            # name is safe and can be removed by recovery/housekeeping.
            pass
