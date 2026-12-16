"""What the history records, and the text form git hands it over in."""

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from sptmod.core.errors import GitError, ModFileWriteError
from sptmod.core.models import CommitInfo

MODE_FILE: Final = "100644"
MODE_PROGRAM: Final = "100755"
MODE_SYMLINK: Final = "120000"
# What older versions recorded for a mod folder that is a git repository
# itself: a link without any of the folder's files.
MODE_LINKED_FOLDER: Final = "160000"

RECORD_SEPARATOR: Final = "\x1e"
_FIELD_SEPARATOR: Final = "\x1f"
_TRAILER_SEPARATOR: Final = "\x1d"
LOG_FORMAT: Final = "%H%x1f%s%x1f%cI%x1f%(trailers:unfold,separator=%x1d)%x1e"


@dataclass(frozen=True)
class TreeEntry:
    """One recorded file: the hash of its content and its git file mode."""

    mode: str
    blob: str


type Tree = dict[Path, TreeEntry]
type TreeChanges = Mapping[Path, TreeEntry | None]


@dataclass(frozen=True)
class RecordedChange:
    """A commit with the files it changed; a deleted file maps to ``None``."""

    commit: CommitInfo
    files: dict[Path, TreeEntry | None]


def is_recordable(path: Path) -> bool:
    """Return whether git can record a file named ``path``.

    Names that are no valid UTF-8 or hold a line break cannot be passed on,
    and nothing inside a ``.git`` folder can be recorded.
    """
    name = path.as_posix()
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if "\r" in name or "\n" in name:
        return False
    return ".git" not in name.casefold() or not any(part.casefold() == ".git" for part in path.parts)


def is_readable(file: Path) -> bool:
    """Return whether the content of ``file`` can be read, or the target of a link."""
    if file.is_symlink():
        return True
    try:
        with file.open("rb"):
            return True
    except OSError:
        return False


def ensure_reachable(root: Path, files: Iterable[Path]) -> None:
    """Make sure the folders ``files`` of ``root`` belong in can be opened.

    Raises:
        ModFileWriteError: one cannot; the message names it.
    """
    for file in files:
        try:
            (root / file).lstat()
        except PermissionError as error:
            closed = next(folder for folder in reversed(file.parents) if not os.access(root / folder, os.X_OK))
            raise ModFileWriteError(
                f"The folder {closed.as_posix()} cannot be opened, so nothing was changed. "
                f"Make it accessible and try again."
            ) from error
        except OSError:
            continue


def folded(path: Path) -> str:
    """Return ``path`` as text that is the same in every casing."""
    return path.as_posix().casefold()


def shown_name(path: Path) -> str:
    """Return ``path`` as text every output can hold, whatever its name is."""
    return path.as_posix().encode("utf-8", "replace").decode()


def _parse_trailers(block: str) -> dict[str, str]:
    """Parse git trailers from a block of text.

    Each line is split on the first colon. Leading/trailing whitespace is
    stripped from keys and values.

    Args:
        block: Trailer block text with lines separated by ``_TRAILER_SEPARATOR``.

    Returns:
        Dictionary of trailer key-value pairs.
    """
    trailers: dict[str, str] = {}
    for line in block.split(_TRAILER_SEPARATOR):
        key, separator, value = line.partition(":")
        if not separator:
            continue
        trailers[key.strip()] = value.strip()
    return trailers


def reject_multiline_trailers(trailers: Mapping[str, str] | None) -> None:
    """Validate that trailer keys and values contain no newlines.

    Args:
        trailers: Trailer key-value pairs to validate.

    Raises:
        GitError: Any trailer key or value contains ``\n`` or ``\r``.
    """
    if not trailers:
        return
    for key, value in trailers.items():
        if any(character in key or character in value for character in ("\n", "\r")):
            raise GitError(f"trailer {key!r} must not contain line breaks")


def matches_filter(trailers: Mapping[str, str], wanted: Mapping[str, str]) -> bool:
    """Check if trailers match all key-value pairs (case-insensitive).

    Args:
        trailers: Trailers to check against.
        wanted: Required key-value pairs.

    Returns:
        ``True`` if trailers contain all wanted keys with matching values
        (case-insensitive).
    """
    return all(key in trailers and trailers[key].casefold() == value.casefold() for key, value in wanted.items())


def parse_log(output: str) -> list[CommitInfo]:
    """Parse raw git log output into CommitInfo objects.

    Expected format: records separated by ``RECORD_SEPARATOR``, fields
    within each record separated by ``_FIELD_SEPARATOR``. Expects 4 fields
    per record: hash, subject, ISO date, and trailer block.

    Args:
        output: Raw log output from ``git log --format=LOG_FORMAT``.

    Returns:
        List of parsed commits.
    """
    commits: list[CommitInfo] = []
    for record in output.split(RECORD_SEPARATOR):
        fields = record.strip("\n").split(_FIELD_SEPARATOR)
        if len(fields) != 4:
            continue
        commit_hash, subject, date, trailer_block = fields
        commits.append(
            CommitInfo(
                hash=commit_hash,
                subject=subject,
                date=datetime.fromisoformat(date),
                trailers=_parse_trailers(trailer_block),
            )
        )
    return commits


def ensure_recordable(path: Path) -> None:
    """Raise for a name git cannot record.

    Raises:
        GitError: see :func:`is_recordable`.
    """
    if not is_recordable(path):
        raise GitError(f"sptmod cannot manage a file with the name {shown_name(path)!r}")


def commit_message(message: str, trailers: Mapping[str, str] | None) -> str:
    """Return ``message`` without stray whitespace, its trailers at the end."""
    lines = [line.rstrip() for line in message.strip().splitlines()]
    if trailers:
        lines.append("")
        lines.extend(f"{key}: {value}".rstrip() for key, value in trailers.items())
    return "\n".join(lines) + "\n"
