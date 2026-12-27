"""Which mod owns which file, replayed from the recorded history.

The history is the only source: every commit that touched a mod path is read
in order, and per file the layers that were written over one another are
remembered. The top layer is the owner, the layers below are what was there
before and may have to come back.
"""

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from sptmod.core.archive import CLIENT_PATCHERS_TARGET
from sptmod.core.game_dir import (
    BEPINEX_CONFIG_DIR,
    PLUGINS_DIR,
    GameLayout,
    is_spt_own_path,
)
from sptmod.core.models import (
    TRAILER_MOD,
    TRAILER_MOD_DROPPED_FILES,
    TRAILER_MOD_KEPT_FILES,
    TRAILER_MOD_RETURNED_FILES,
    TRAILER_MOD_SHARED_FILES,
    TRAILER_MOD_SOURCE,
    TRAILER_MOD_STATE,
    TRAILER_MOD_TYPE,
    CommitInfo,
    ModState,
)
from sptmod.core.records import RecordedChange, Tree, TreeChanges, TreeEntry
from sptmod.core.repo import Repo

# Snapshot commits secure profiles, mod settings and updated game files; they
# carry no trailers and must not take a path's owner away from it.
SNAPSHOT_PREFIX: Final = "snapshot: "

_INACTIVE_STATES: Final[frozenset[str]] = frozenset({ModState.DISABLED, ModState.REMOVED})
_SHIPPING_STATES: Final[frozenset[str]] = frozenset({ModState.INSTALLED, ModState.UPDATED})


@dataclass(frozen=True)
class Layer:
    """What one owner put at a path.

    Attributes:
        owner: The mod, or ``""`` for content no mod accounts for.
        entry: The content as it was last recorded while this layer was on top.
        shipped: The content hash the mod itself delivered, empty when unknown.
    """

    owner: str
    entry: TreeEntry
    shipped: str = ""

    def is_same_file(self, other: "Layer") -> bool:
        """Return whether both owners came with the same content.

        Settings somebody edited since count by what was delivered.
        """
        return self.entry.blob == other.entry.blob or bool(self.shipped and self.shipped == other.shipped)


@dataclass
class Ledger:
    """The owners of every file below the mod paths as of ``commit``.

    Attributes:
        commit: The commit the history was replayed up to.
        tree: Every file recorded in that commit.
        layers: The layers per path, the owner last. A path can have layers
            without being in ``tree``: its file was deleted by hand.
        delivered: Every content a mod itself brought to a path.
        missing: The paths whose file was deleted the last time it changed.
        commits: The history up to ``commit``, newest first, where
            :func:`present_ledger` read the ledger.
    """

    commit: str
    tree: Tree
    layers: dict[Path, list[Layer]] = field(default_factory=dict[Path, list[Layer]])
    delivered: set[tuple[str, Path, str]] = field(default_factory=set[tuple[str, Path, str]])
    missing: set[Path] = field(default_factory=set[Path])
    commits: Sequence[CommitInfo] = ()

    def owner(self, path: Path) -> str:
        """Return the mod owning ``path``, or ``""`` when none does."""
        layers = self.layers.get(path)
        return layers[-1].owner if layers else ""

    def owned(self, mod: str) -> dict[Path, Layer]:
        """Return the recorded files ``mod`` owns."""
        return {
            path: layers[-1] for path, layers in self.layers.items() if layers[-1].owner == mod and path in self.tree
        }

    def shared(self, mod: str) -> set[Path]:
        """Return the recorded files ``mod`` came with that another owner has just the same."""
        return {
            path
            for path in self.covered(mod)
            if any(layer.owner == mod and layer.is_same_file(self.layers[path][-1]) for layer in self.layers[path])
        }

    def is_as_delivered(self, path: Path) -> bool:
        """Return whether ``path`` holds what some version of its owner brought."""
        return path in self.layers and (self.owner(path), path, self.tree[path].blob) in self.delivered

    def covered(self, mod: str) -> dict[Path, str]:
        """Return the recorded files of ``mod`` something else was written over.

        Each maps to its owner now.
        """
        return {
            path: layers[-1].owner
            for path, layers in self.layers.items()
            if path in self.tree and layers[-1].owner != mod and any(layer.owner == mod for layer in layers)
        }

    def beneath(self, path: Path, active: Collection[str]) -> Layer | None:
        """Return what comes back at ``path`` when its owner goes.

        That is the next layer no mod or one of the ``active`` mods put there.
        """
        return next(
            (layer for layer in reversed(self.layers[path][:-1]) if not layer.owner or layer.owner in active),
            None,
        )


def handover_trailers(
    ledger: Ledger,
    mod: str,
    arriving: TreeChanges,
    *,
    leaving: TreeChanges | None = None,
    dropped: Collection[Path] = (),
) -> dict[str, str]:
    """Return the trailers naming the files that change hands unseen.

    Args:
        ledger: The owners before the change.
        mod: The mod the commit belongs to.
        arriving: The files it writes; the ones that are there already with the
            same content leave no trace in the commit.
        leaving: What the step before in the same change does.
        dropped: The files it gives up that stay in place.
    """
    gone = leaving or {}
    before = {**ledger.tree, **gone}
    shared = [
        path
        for path, entry in arriving.items()
        if entry is not None and before.get(path) == entry and (path in gone or ledger.owner(path) != mod)
    ]
    lists: dict[str, Collection[Path]] = {TRAILER_MOD_SHARED_FILES: shared, TRAILER_MOD_DROPPED_FILES: dropped}
    return {key: file_list(paths) for key, paths in lists.items() if paths}


def file_list(files: Collection[Path]) -> str:
    """Return ``files`` as the value of a trailer naming files."""
    return json.dumps(sorted(file.as_posix() for file in files))


def read_ledger(repo: Repo, layout: GameLayout, commit: str = "HEAD") -> Ledger:
    """Replay the history up to ``commit`` and return who owns what.

    Raises:
        GitError: the commit does not exist or git failed.
    """
    ledger = Ledger(commit=commit, tree=repo.tree(commit))
    shipped: dict[tuple[str, Path], str] = {}
    prefixes = (
        *layout.server_mod_dirs,
        PLUGINS_DIR,
        CLIENT_PATCHERS_TARGET,
        BEPINEX_CONFIG_DIR,
    )
    for change in repo.changes_in(commit, prefixes):
        _replay(ledger, shipped, change)
        ledger.missing.difference_update(change.files)
        ledger.missing.update(path for path, entry in change.files.items() if entry is None)
    return ledger


def present_ledger(repo: Repo, layout: GameLayout, commits: Sequence[CommitInfo]) -> Ledger:
    """Return the ledger of the newest state, ``commits`` being the history as it is now.

    Raises:
        GitError: there is no commit yet, or git failed.
    """
    return replace(read_ledger(repo, layout, commits[0].hash if commits else "HEAD"), commits=commits)


def last_active_ledger(repo: Repo, layout: GameLayout, mod: str, commits: Sequence[CommitInfo]) -> Ledger:
    """Return the ledger of the last state ``mod`` was active in.

    For an active mod that is the newest state, for a disabled or removed one
    the state right before it was taken out. ``commits`` is the history.

    Raises:
        GitError: git failed.
    """
    position = taken_out_at(commits, mod)
    return read_ledger(repo, layout, "HEAD" if position is None else f"{commits[position].hash}^")


def taken_out_at(commits: Sequence[CommitInfo], mod: str) -> int | None:
    """Return the position of the commit that disabled or removed ``mod``.

    ``commits`` is the history, newest first. ``None`` means the mod is active.
    """
    taken_out: int | None = None
    for position, commit in enumerate(commits):
        if commit.trailers.get(TRAILER_MOD) != mod:
            continue
        if commit.trailers.get(TRAILER_MOD_STATE, "") not in _INACTIVE_STATES:
            break
        taken_out = position
    return taken_out


def still_kept(commits: Sequence[CommitInfo]) -> list[tuple[CommitInfo, set[Path]]]:
    """Return the files nobody recorded that are kept and not back yet.

    They are listed by the commit that took their mod out, newest first; the
    state before that one holds them. A path kept several times is there with
    every version. ``commits`` is the history, newest first.
    """
    kept: list[tuple[CommitInfo, set[Path]]] = []
    for commit in reversed(commits):
        returned = _listed(commit.trailers, TRAILER_MOD_RETURNED_FILES)
        for _, files in kept:
            files -= returned
        kept.append((commit, _listed(commit.trailers, TRAILER_MOD_KEPT_FILES)))
        kept = [(holder, files) for holder, files in kept if files]
    return kept[::-1]


def _replay(
    ledger: Ledger,
    shipped: dict[tuple[str, Path], str],
    change: RecordedChange,
) -> None:
    """Apply one commit to the layers of the paths it changed or handed over."""
    trailers = change.commit.trailers
    # A part of SPT an older version adopted as a mod still belongs to none.
    is_spt = is_spt_own_path(Path(trailers.get(TRAILER_MOD_SOURCE, "")))
    mod = "" if is_spt else trailers.get(TRAILER_MOD, "")
    state = trailers.get(TRAILER_MOD_STATE, "")
    is_snapshot = not mod and change.commit.subject.startswith(SNAPSHOT_PREFIX)
    # Only a full description comes with the mod's own files; an older version
    # put a mod back with a commit naming nothing but the mod and its state.
    ships = state in _SHIPPING_STATES and bool(trailers.get(TRAILER_MOD_TYPE))
    shared = _listed(trailers, TRAILER_MOD_SHARED_FILES)
    adopted = _is_adoption(trailers.get(TRAILER_MOD_SOURCE, ""), [*change.files, *shared])
    given_up = _listed(trailers, TRAILER_MOD_DROPPED_FILES)
    if state in _INACTIVE_STATES:
        given_up = {
            *change.files,
            *(path for path, layers in ledger.layers.items() if any(layer.owner == mod for layer in layers)),
        }
    for path in dict.fromkeys([*change.files, *shared, *given_up]):
        layers = ledger.layers.setdefault(path, [])
        unchanged = layers[-1].entry if layers else None
        entry = change.files.get(path, unchanged)
        if is_snapshot:
            _change_content(layers, entry)
        elif not mod:
            if entry is None or is_spt_own_path(path):
                layers.clear()
            if entry is not None:
                _put_on_top(layers, Layer("", entry))
        elif path in given_up:
            left_behind = Layer(mod, entry, shipped.get((mod, path), "")) if entry else None
            is_untouched = path not in change.files
            _take_out(
                layers, left_behind, is_untouched=is_untouched, is_missing=is_untouched and path in ledger.missing
            )
        elif entry is None:
            layers.clear()
        else:
            if ships:
                shipped[mod, path] = "" if adopted else entry.blob
                ledger.delivered.add((mod, path, shipped[mod, path]))
            if ships and adopted:
                # Nobody had the file before: it was there, and now it is the mod's.
                layers.clear()
            _put_on_top(layers, Layer(mod, entry, shipped.get((mod, path), "")))
        if not layers:
            del ledger.layers[path]


def _listed(trailers: Mapping[str, str], key: str) -> set[Path]:
    """Return the files the trailer ``key`` lists."""
    names: list[str] = json.loads(trailers.get(key, "[]"))
    return {Path(name) for name in names}


def _is_adoption(source: str, paths: Iterable[Path]) -> bool:
    """Return whether ``source`` is the place in the game directory itself.

    An adopted mod names it there, where an installed one names its archive, a
    link or a project folder.
    """
    return bool(source) and any(path.is_relative_to(source) for path in paths)


def _change_content(layers: list[Layer], entry: TreeEntry | None) -> None:
    """Record content that changed without changing hands."""
    if entry is None:
        return
    if layers:
        top = layers.pop()
        layers.append(Layer(top.owner, entry, top.shipped))
    else:
        layers.append(Layer("", entry))


def _put_on_top(layers: list[Layer], layer: Layer) -> None:
    _leave(layers, layer.owner)
    layers.append(layer)


def _leave(layers: list[Layer], owner: str) -> None:
    layers[:] = [layer for layer in layers if layer.owner != owner]


def _take_out(layers: list[Layer], left_behind: Layer | None, *, is_untouched: bool, is_missing: bool) -> None:
    """Record that a mod has given up a path, which holds ``left_behind`` or nothing now.

    A file that is still there belongs to whoever had that content before, or,
    when the commit did not touch it, came with the same one. When nobody did,
    an older version brought a previous file of the mod back instead of
    deleting it, and the mod still owns it. A file deleted by hand before
    (``is_missing``) was not left behind by anybody.
    """
    if left_behind is None:
        layers.clear()
        return
    _leave(layers, left_behind.owner)
    if is_missing:
        return
    for position in range(len(layers) - 1, -1, -1):
        layer = layers[position]
        if layer.entry.blob == left_behind.entry.blob or (is_untouched and layer.is_same_file(left_behind)):
            layers[position:] = [replace(layer, entry=left_behind.entry)]
            return
    layers.append(left_behind)
