"""The folder a new installation is built in until it is complete.

Everything happens in ``sptmod-unfinished`` inside the folder the player chose.
What is known about the installation is written down there, so the creation can
be ended at any moment and continued later by choosing the same folder. Only at
the very end the entries move up, the server folder last, so the chosen folder
never looks like an installation before it is one.
"""

import json
import os
import shutil
import stat
import sys
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from sptmod.core import durable
from sptmod.core.errors import (
    InstallationCancelledError,
    InstallationFailedError,
    InstallationTargetError,
    OperationInProgressError,
)
from sptmod.core.installation.copying import plain_reason
from sptmod.core.installation.patches import Patch
from sptmod.core.models import Json
from sptmod.core.workspace import (
    LOCK_FILE_NAME,
    UNFINISHED_DIR_NAME,
    UNFINISHED_STATE_NAME,
    acquire_lock,
    release_lock,
)

_CLIENT_DIR_NAME: Final = "client"
_PATCHES_DIR_NAME: Final = "patches"
_STATE_DRAFT_NAME: Final = "state.json.part"
_CANCEL_FILE_NAME: Final = "cancel"
# What may lie in the folder before anything is written down about the installation.
_EARLY_NAMES: Final = frozenset({LOCK_FILE_NAME, _STATE_DRAFT_NAME, _CANCEL_FILE_NAME})
# What setting the folder up in sptmod creates in the target.
_SETUP_NAMES: Final = (".git", ".gitignore", LOCK_FILE_NAME)
_OPERATION: Final = "creating a new installation"


@dataclass(frozen=True)
class InstallationState:
    """What is known about an unfinished installation.

    Attributes:
        source: The folder of the game it is made from.
        source_build: The client build of that game.
        spt_version: The SPT version being installed.
        client_build: The client build that version needs.
        done: The names of the steps that are complete.
        route: The patches that turn the copy back to that build, in order;
            empty when the game has it already.
        patched: How many of them are applied.
    """

    source: str
    source_build: int
    spt_version: str
    client_build: int
    done: tuple[str, ...]
    route: tuple[Patch, ...] = ()
    patched: int = 0


@dataclass(frozen=True)
class _Record:
    """The content of the state file.

    Attributes:
        state: The state of the installation.
        moving: The entries of the target that are ours: those that began to
            move up and, once setup began, those it creates.
    """

    state: InstallationState
    moving: tuple[str, ...] = ()


class Unfinished:
    """An installation that is being created in the folder ``target``."""

    def __init__(self, target: Path) -> None:
        self._target = target
        self._folder = target / UNFINISHED_DIR_NAME
        self._cancel = self._folder / _CANCEL_FILE_NAME
        self._lock: int | None = None

    @property
    def client(self) -> Path:
        """The folder the installation is built in."""
        return self._folder / _CLIENT_DIR_NAME

    @property
    def patches(self) -> Path:
        """The folder for the patches, their downloads and the work on them."""
        return self._folder / _PATCHES_DIR_NAME

    def ensure_usable(self) -> None:
        """Make sure an installation can be created or continued in the target.

        Raises:
            InstallationTargetError: the target is neither new nor empty and
                holds no unfinished installation, or that one is damaged.
        """
        try:
            self._ensure_usable()
        except OSError as error:
            raise InstallationTargetError(f"{self._target} cannot be used: {plain_reason(error)}.") from error

    def read(self) -> InstallationState | None:
        """Return the state written last, or ``None`` if there is none.

        Raises:
            InstallationTargetError: the state is damaged.
        """
        record = self._load()
        return record.state if record else None

    def write(self, state: InstallationState) -> None:
        """Keep ``state``; whatever was built before is on the disk when it counts.

        Raises:
            InstallationTargetError: the state written before is damaged.
            InstallationFailedError: the state could not be written.
        """
        record = self._load()
        with self._explained():
            self._store(_Record(state, record.moving if record else ()))

    @contextmanager
    def hold(self) -> Generator[None]:
        """Be the only one working on this installation for the block.

        A request to cancel from before is forgotten, one made from now on
        counts. When the block writes nothing down, the folders made for it go
        again.

        Raises:
            InstallationTargetError: see :meth:`ensure_usable`.
            OperationInProgressError: somebody else is working on it.
            InstallationFailedError: the folder cannot be written.
        """
        self.ensure_usable()
        made = [folder for folder in (self._folder, *self._folder.parents) if not folder.exists()]
        with self._explained():
            self._folder.mkdir(parents=True, exist_ok=True)
            self._lock = acquire_lock(self._folder / LOCK_FILE_NAME, _OPERATION, None, 0.0, 0.0)
        try:
            self._refuse_lost_lock(self._lock)
            # Whoever held it until now may have completed the installation.
            self.ensure_usable()
            with self._explained():
                self._cancel.unlink(missing_ok=True)
            yield
        finally:
            if self._holds() and not (self._folder / UNFINISHED_STATE_NAME).exists():
                self._leave_nothing(made)
            self._release()

    def request_cancel(self) -> None:
        """Ask whoever works on the installation to stop.

        Raises:
            InstallationTargetError: there is no unfinished installation, or
                its state is damaged.
            InstallationFailedError: the request could not be written.
        """
        self._refuse_links()
        # Before anything is written down, the lock tells that a creation began.
        if self._load() is None and not (self._folder / LOCK_FILE_NAME).exists():
            raise self._absent()
        with self._explained():
            self._cancel.touch()

    def check(self) -> None:
        """Stop when that was asked for.

        Raises:
            InstallationCancelledError: it was.
        """
        if os.path.exists(self._cancel):
            raise InstallationCancelledError(
                "The new installation was stopped. You can continue it later by choosing the same folder again: "
                f"{self._target}"
            )

    def publish(self, last: str) -> None:
        """Move everything that was built up into the target, the entry ``last`` at the very end.

        Goes on where an earlier call was interrupted.

        Raises:
            InstallationTargetError: there is no unfinished installation, or
                the target holds something of the same name; nothing is
                overwritten.
            InstallationFailedError: ``last`` was never built, or an entry
                could not be moved.
        """
        record = self._require_record()
        with self._explained():
            names = _names(self.client)
            if last not in names and not os.path.lexists(self._target / last):
                raise InstallationFailedError(
                    f"The new installation in {self._target} is incomplete: {last} is missing."
                )
            self._refuse_taken(names)
            self._store(_Record(record.state, tuple(sorted({*record.moving, *names}))))
            for name in sorted(names, key=lambda name: (name == last, name)):
                if name == last:
                    durable.flush(self._target, filter(Path.is_file, self._target.rglob("*")))
                self._refuse_taken([name])
                os.rename(self.client / name, self._target / name)

    def begin_setup(self) -> None:
        """Note that the target is about to be set up in sptmod, so what that creates is ours.

        Comes after :meth:`publish`. Does nothing if it was noted before.

        Raises:
            InstallationTargetError: there is no unfinished installation, or
                the target holds something setup would create.
            InstallationFailedError: not everything has moved up yet, or the
                note could not be written.
        """
        record = self._require_record()
        with self._explained():
            if _names(self.client):
                raise InstallationFailedError(
                    f"The new installation in {self._target} is incomplete: not everything is in its place yet."
                )
            if not set(_SETUP_NAMES) <= set(record.moving):
                self._refuse_taken(_SETUP_NAMES)
                self._store(_Record(record.state, (*record.moving, *_SETUP_NAMES)))

    def finish(self) -> None:
        """Remove our own folder with everything in it, never following a link.

        Gives up the folder if this object holds it, because Windows removes
        no file that is open. The state goes last, so an interrupted removal
        can be repeated.

        Raises:
            InstallationTargetError: a link stands in the place of the folder.
            InstallationFailedError: something could not be removed.
        """
        self._refuse_link(self._folder)
        with self._explained():
            for name in _names(self._folder) - {LOCK_FILE_NAME, UNFINISHED_STATE_NAME}:
                _remove(self._folder / name)
            self._remove_lock()
            (self._folder / UNFINISHED_STATE_NAME).unlink(missing_ok=True)
            if self._folder.exists():
                self._folder.rmdir()

    def _ensure_usable(self) -> None:
        """See :meth:`ensure_usable`; what the system refuses is passed on."""
        self._refuse_link(self._target)
        if not os.path.lexists(self._target):
            above = next((folder for folder in self._target.parents if folder.exists()), None)
            if above is None or not above.is_dir():
                raise InstallationTargetError(f"The folder {self._target} cannot be created. Choose another one.")
            return
        if not self._target.is_dir():
            raise InstallationTargetError(f"{self._target} is no folder. Choose an empty or a new one.")
        self._refuse_links()
        early = _names(self._folder)
        record = self._load()
        if _names(self._target) - {UNFINISHED_DIR_NAME, *(record.moving if record else ())}:
            raise InstallationTargetError(f"The folder {self._target} is not empty. Choose an empty or a new one.")
        if record is None and early - _EARLY_NAMES:
            raise self._damaged()

    def _refuse_link(self, place: Path) -> None:
        """Make sure ``place`` does not lead somewhere else."""
        if place.is_symlink() or place.is_junction():
            raise InstallationTargetError(
                f"{place} is a link to another place. Remove the link or choose another folder."
            )

    def _refuse_links(self) -> None:
        """Make sure nothing in our folder leads somewhere else, where going on would change what is not ours."""
        self._refuse_link(self._folder)
        for folder, folders, files in os.walk(self._folder):
            for name in (*folders, *files):
                self._refuse_link(Path(folder, name))

    def _refuse_taken(self, names: Iterable[str]) -> None:
        """Make sure moving ``names`` up overwrites nothing."""
        for name in names:
            if os.path.lexists(self._target / name):
                raise InstallationTargetError(
                    f"{self._target / name} already exists and is not overwritten. Move it away, then continue."
                )

    def _require_record(self) -> _Record:
        """Return what is written down, refusing a target without anything."""
        record = self._load()
        if record is None:
            raise self._absent()
        return record

    def _load(self) -> _Record | None:
        """Return what is written down, or ``None`` if there is nothing."""
        try:
            content: Json = json.loads((self._folder / UNFINISHED_STATE_NAME).read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return None
        except (OSError, ValueError) as error:
            raise self._damaged() from error
        record = _parsed(content)
        if record is None:
            raise self._damaged()
        return record

    def _store(self, record: _Record) -> None:
        """Replace what is written down, after everything it speaks of is on the disk."""
        self._folder.mkdir(parents=True, exist_ok=True)
        draft = self._folder / _STATE_DRAFT_NAME
        draft.write_text(json.dumps({**asdict(record.state), "moving": record.moving}), encoding="utf-8")
        durable.flush(self._folder, [draft])
        os.replace(draft, self._folder / UNFINISHED_STATE_NAME)

    def _absent(self) -> InstallationTargetError:
        """Return the error for a target nothing was begun in."""
        return InstallationTargetError(f"There is no unfinished installation in {self._target}.")

    def _damaged(self) -> InstallationTargetError:
        """Return the error for an unfinished installation nobody can continue."""
        return InstallationTargetError(
            f"The unfinished installation in {self._target} is damaged and cannot be continued. "
            f"Empty the folder or choose another one."
        )

    def _leave_nothing(self, made: Iterable[Path]) -> None:
        """Remove our folder without a state and the folders ``made`` for it, as far as they are empty."""
        with suppress(OSError):
            for name in _EARLY_NAMES - {LOCK_FILE_NAME}:
                (self._folder / name).unlink(missing_ok=True)
            self._remove_lock()
            for folder in dict.fromkeys((self._folder, *made)):
                folder.rmdir()

    def _holds(self) -> bool:
        """Return whether this object still keeps others from working on the installation."""
        return self._lock is not None

    def _refuse_lost_lock(self, handle: int) -> None:
        """Make sure the lock file ``handle`` was not removed between opening and locking it."""
        try:
            is_there = os.path.samestat(os.fstat(handle), os.stat(self._folder / LOCK_FILE_NAME))
        except FileNotFoundError:
            is_there = False
        if not is_there:
            raise OperationInProgressError(_OPERATION)

    def _remove_lock(self) -> None:
        """Remove the lock file and give up the lock, so that nobody holds a file others no longer see.

        Windows removes no open file, neither ours nor one somebody else opened meanwhile.
        """
        lock = self._folder / LOCK_FILE_NAME
        if sys.platform == "win32":
            self._release()
            lock.unlink(missing_ok=True)
        else:
            lock.unlink(missing_ok=True)
            self._release()

    def _release(self) -> None:
        """Let others work on the installation again, if this object kept them from it."""
        if self._lock is not None:
            handle, self._lock = self._lock, None
            release_lock(handle)

    @contextmanager
    def _explained(self) -> Generator[None]:
        """Turn what the system refuses into words a player understands."""
        try:
            yield
        except OSError as error:
            raise InstallationFailedError(
                f"The new installation in {self._target} cannot go on: {plain_reason(error)}. "
                f"You can continue it by choosing the same folder again."
            ) from error


def _parsed(content: Json) -> _Record | None:
    """Return the record ``content`` stands for, or ``None`` if it is none."""
    more: dict[str, Json] = content if isinstance(content, dict) else {}
    match content:
        case {
            "source": str() as source,
            "source_build": int() as source_build,
            "spt_version": str() as spt_version,
            "client_build": int() as client_build,
            "done": list() as done,
            "moving": list() as moving,
        }:
            steps = tuple(name for name in done if isinstance(name, str))
            entries = tuple(name for name in moving if isinstance(name, str))
            # Installations begun before patches were possible say nothing about them.
            route, patched = _parsed_route(more.get("route", [])), more.get("patched", 0)
            is_whole = len(steps) == len(done) and len(entries) == len(moving)
            if is_whole and route is not None and isinstance(patched, int) and 0 <= patched <= len(route):
                state = InstallationState(source, source_build, spt_version, client_build, steps, route, patched)
                return _Record(state, entries)
        case _:
            pass
    return None


def _parsed_route(content: Json) -> tuple[Patch, ...] | None:
    """Return the patches ``content`` stands for, or ``None`` if it holds anything else."""
    route: list[Patch] = []
    for item in content if isinstance(content, list) else [None]:
        match item:
            case {
                "source_build": int() as source_build,
                "target_build": int() as target_build,
                "document_sha256": str() as document_sha256,
                "document_urls": list() as urls,
            }:
                addresses = tuple(url for url in urls if isinstance(url, str))
                route.append(Patch(source_build, target_build, document_sha256, addresses))
            case _:
                return None
    return tuple(route)


def _names(folder: Path) -> set[str]:
    """Return the names in ``folder``, none if it does not exist."""
    try:
        return set(os.listdir(folder))
    except FileNotFoundError:
        return set()


def _remove(path: Path) -> None:
    """Remove ``path``, a folder with everything in it and a link without what it leads to."""
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        path.unlink()
    elif sys.platform == "win32":

        def retry(remove: Callable[[str], object], name: str, error: BaseException) -> None:
            """Remove a file Windows keeps because it is read-only."""
            del error
            os.chmod(name, stat.S_IREAD | stat.S_IWRITE)
            remove(name)

        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path)
