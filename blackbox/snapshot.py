"""Full-tree snapshots of a game folder and a readable comparison.

A :class:`Tree` maps every file below a folder to its content and mode. The
bookkeeping sptmod keeps in the game root -- ``.git``, ``.gitignore`` and
``.sptmod-*`` -- is left out there, and only there: a mod's own ``.gitignore``
or nested ``.git`` is the player's content and is compared like any other file.
Empty folders are not recorded.
"""

import difflib
import hashlib
import os
import stat
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

_EXECUTE_BITS = 0o111
_DIFF_LINES = 12
_LISTED_DIFFERENCES = 40


@dataclass(frozen=True)
class Entry:
    """One file: its bytes and permission bits, or the target of a symbolic link."""

    content: bytes
    mode: int = 0o644
    link: bool = False

    @property
    def executable(self) -> bool:
        """Whether anybody may run the file."""
        return bool(self.mode & _EXECUTE_BITS)


@dataclass(frozen=True)
class Tree:
    """The files of a folder, keyed by their ``/``-separated relative path."""

    entries: Mapping[str, Entry]

    @classmethod
    def capture(cls, root: Path) -> "Tree":
        """Read every file below ``root`` except sptmod's own bookkeeping."""
        entries: dict[str, Entry] = {}
        for directory, folders, names in os.walk(root):
            here = Path(directory)
            if here == root:
                folders[:] = [name for name in folders if not _is_bookkeeping(name)]
                names = [name for name in names if not _is_bookkeeping(name)]
            links = [name for name in folders if (here / name).is_symlink()]
            for name in [*names, *links]:
                path = here / name
                entries[path.relative_to(root).as_posix()] = _read(path)
        return cls(entries)

    def with_files(self, files: Mapping[str, bytes], *, executable: Collection[str] = ()) -> "Tree":
        """Return the tree after writing ``files``, the ``executable`` ones runnable."""
        written = {
            path: Entry(content, 0o755 if path in executable else 0o644) for path, content in files.items()
        }
        return Tree({**self.entries, **written})

    def without(self, paths: Iterable[str]) -> "Tree":
        """Return the tree after deleting ``paths``, folders with everything below.

        Raises:
            KeyError: one of ``paths`` is not in the tree, so the expectation
                the caller builds would silently differ from what it says.
        """
        kept = dict(self.entries)
        for path in paths:
            doomed = [name for name in kept if name == path or name.startswith(f"{path}/")]
            if not doomed:
                raise KeyError(path)
            for name in doomed:
                del kept[name]
        return Tree(kept)

    def below(self, folder: str) -> "Tree":
        """Return only the part of the tree below ``folder``."""
        return Tree({path: entry for path, entry in self.entries.items() if path.startswith(f"{folder}/")})

    def differences(self, actual: "Tree", *, exact_modes: bool = False) -> list[str]:
        """Describe how ``actual`` differs from this expected tree, one item per file.

        Content and the executable bit always count; ``exact_modes`` compares
        every permission bit, which is the contract where no file may be
        touched at all.
        """
        found: list[str] = []
        for path in sorted({*self.entries, *actual.entries}):
            expected, present = self.entries.get(path), actual.entries.get(path)
            if expected is None:
                found.append(f"unexpected file: {path}")
            elif present is None:
                found.append(f"missing file: {path}")
            else:
                found.extend(_entry_differences(path, expected, present, exact_modes))
        return found


def describe_differences(differences: list[str]) -> str:
    """Return ``differences`` as an indented block, cut off when very long."""
    shown = differences[:_LISTED_DIFFERENCES]
    if len(differences) > len(shown):
        shown.append(f"... and {len(differences) - len(shown)} more")
    return "\n".join(f"  {line}" for item in shown for line in item.splitlines())


def assert_same_tree(expected: Tree, actual: Tree, *, exact_modes: bool = False) -> None:
    """Assert that both trees hold the same files, naming every difference."""
    differences = expected.differences(actual, exact_modes=exact_modes)
    assert not differences, f"the game folder differs:\n{describe_differences(differences)}"


def _is_bookkeeping(name: str) -> bool:
    return name in {".git", ".gitignore"} or name.startswith(".sptmod-")


def _read(path: Path) -> Entry:
    if path.is_symlink():
        return Entry(os.fsencode(os.readlink(path)), link=True)
    return Entry(path.read_bytes(), stat.S_IMODE(path.stat().st_mode))


def _entry_differences(path: str, expected: Entry, actual: Entry, exact_modes: bool) -> list[str]:
    found: list[str] = []
    if (expected.content, expected.link) != (actual.content, actual.link):
        found.append(f"content differs: {path}\n{_content_difference(expected.content, actual.content)}")
    if exact_modes and expected.mode != actual.mode:
        found.append(f"mode differs: {path} expected {expected.mode:o}, is {actual.mode:o}")
    elif expected.executable != actual.executable:
        wanted = "executable" if expected.executable else "not executable"
        found.append(f"executable bit differs: {path} should be {wanted}")
    return found


def _content_difference(expected: bytes, actual: bytes) -> str:
    """Return a short line diff of two texts, or the sizes of two binaries."""
    try:
        before, after = expected.decode("utf-8"), actual.decode("utf-8")
    except UnicodeDecodeError:
        return f"    expected {_fingerprint(expected)}\n    is       {_fingerprint(actual)}"
    if "\0" in before + after:
        return f"    expected {_fingerprint(expected)}\n    is       {_fingerprint(actual)}"
    lines = [
        f"    {line!r}"
        for line in difflib.ndiff(before.splitlines(keepends=True), after.splitlines(keepends=True))
        if line[0] in "+-"
    ]
    if len(lines) > _DIFF_LINES:
        lines = [*lines[:_DIFF_LINES], f"    ... {len(lines) - _DIFF_LINES} more lines"]
    return "\n".join(lines)


def _fingerprint(content: bytes) -> str:
    return f"{len(content)} bytes, sha256 {hashlib.sha256(content).hexdigest()[:12]}"
