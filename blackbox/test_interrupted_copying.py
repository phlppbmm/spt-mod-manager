"""Operations that are killed while they write files into the game folder.

A git call marks a moment before or after all files are written. These
scenarios kill in between, so a note about the operation that is only written
once the files are there does not help. The archives hold so many files that
writing them takes a while; the game folder is watched, and the operation is
killed when the first change shows up.

An implementation that puts all files in place at once cannot be caught
halfway. The kill then lands right after that, and the same contract holds.
"""

import signal
import warnings
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import partial

import pytest

from blackbox.archives import zip_archive
from blackbox.driver import RpcResult, RunningCall
from blackbox.errors import HarnessError
from blackbox.forge import FakeForge
from blackbox.forge_catalog import PublishedMod
from blackbox.game import GameFolder, spt_program_files
from blackbox.interrupted_scenario import REALISM, WANTED, Operation, PlayedGame, PlayedGames, State
from blackbox.known_bugs import known_bug
from blackbox.layouts import SPT_41

_FILES = 300
_ATTEMPTS = 5
_NEXT_SPT = replace(SPT_41, spt_version="4.1.4")


def _many(folder: str) -> dict[str, bytes]:
    """Return many small files below ``folder``."""
    return {f"{folder}/{number // 100}/{number}.json": f'{{"number": {number}}}'.encode() for number in range(_FILES)}


_WANTED_2 = WANTED.evolve("2.0.0", write=_many(WANTED.server("db")))
_REALISM_3 = REALISM.evolve("3.0.0", write=_many(REALISM.server("db")), drop=[REALISM.client("old.bundle")])
_RELEASE = spt_program_files(_NEXT_SPT) | _many(f"{SPT_41.runtime}/SPT_Data/database/locales")


def _listing(forge: FakeForge, name: str) -> PublishedMod:
    return next(mod for mod in forge.mods if mod.name == name)


def _publish_wanted(forge: FakeForge) -> None:
    forge.publish_version(_listing(forge, "Wanted"), "2.0.0", _WANTED_2.archive())


def _publish_realism(forge: FakeForge) -> None:
    forge.publish_version(_listing(forge, "Realism"), "3.0.0", _REALISM_3.archive())


def _publish_spt(forge: FakeForge) -> None:
    forge.publish_release("4.1.4", SPT_41.client_build, zip_archive(_RELEASE))


def _with_wanted(old: State) -> State:
    files = old.files.with_files(_WANTED_2.installed(SPT_41))
    return old.with_files(files).with_mod("Wanted", "2.0.0", "installed")


def _with_realism(old: State) -> State:
    files = old.files.without(REALISM.installed(SPT_41)).with_files(_REALISM_3.installed(SPT_41))
    return old.with_files(files).with_mod("Realism", "3.0.0", "updated")


def _with_release(old: State) -> State:
    files = old.files.with_files(_RELEASE, executable=[f"{SPT_41.runtime}/SPT.Server.Linux"])
    return replace(old, files=files, spt_version="4.1.4")


@dataclass(frozen=True)
class Bulky:
    """An operation that writes many files, and how to publish them."""

    publish: Callable[[FakeForge], None]
    operation: Operation


_INSTALL = Bulky(
    _publish_wanted, Operation("install_mod", _with_wanted, {"mod_id_or_name": "Wanted", "version": "2.0.0"})
)
_UPDATE = Bulky(_publish_realism, Operation("update_mod", _with_realism, {"name": "Realism"}))
_CHANGE_SPT = Bulky(_publish_spt, Operation("apply_spt_release", _with_release, {"version": "4.1.4"}))


def _fingerprints(game: GameFolder, paths: Iterable[str]) -> list[tuple[int, int] | None]:
    """Return what tells a changed file from an unchanged one, cheaply, for each path."""
    found: list[tuple[int, int] | None] = []
    for path in paths:
        try:
            status = game.path(path).stat()
        except FileNotFoundError:
            found.append(None)
        else:
            found.append((status.st_mtime_ns, status.st_size))
    return found


def _kill_at_the_first_change(game: GameFolder, paths: list[str], start: Callable[[], RunningCall[RpcResult]]) -> bool:
    """Run the operation until one of ``paths`` has changed, kill it then, and return whether it still ran.

    Raises:
        HarnessError: it ended without changing any of them.
    """
    untouched = _fingerprints(game, paths)
    call = start()
    while _fingerprints(game, paths) == untouched:
        if call.process.poll() is not None:
            raise HarnessError(f"the operation ended without writing a file: {call.wait().describe()}")
    # Stopped first, because finding the processes to kill takes long enough to write many files.
    call.process.send_signal(signal.SIGSTOP)
    call.kill()
    return call.process.returncode == -signal.SIGKILL


def _interrupted_copy(games: PlayedGames, operation: Operation) -> PlayedGame:
    """Return a game on which ``operation`` was killed with some files written and some not.

    Where no attempt finds such a moment, because the files appear all at
    once, it is the last game the operation was killed on.

    Raises:
        HarnessError: the operation always ended before it could be killed.
    """
    whole: PlayedGame | None = None
    for _ in range(_ATTEMPTS):
        game = games.copy()
        game.sptmod.arrange_rpc("sync_catalog")
        old, new = game.old.files, operation.new_state(game.old).files
        changed = [
            path for path in {**old.entries, **new.entries} if old.entries.get(path) != new.entries.get(path)
        ]
        killed = _kill_at_the_first_change(game.game, changed, partial(game.start, operation))
        found = game.game.tree()
        if killed and old.differences(found) and new.differences(found):
            return game
        if killed:
            whole = game
    if whole is None:
        raise HarnessError(f"the operation was over before it could be killed, {_ATTEMPTS} times")
    warnings.warn(f"{operation.function} was never killed between its first and its last file", stacklevel=2)
    return whole


@pytest.mark.parametrize(
    "bulky",
    [
        pytest.param(_INSTALL, id="install", marks=known_bug("0o3", "the copied files block the next operation")),
        pytest.param(
            _UPDATE, id="update", marks=known_bug("0o3", "half of the new files are recorded under the old version")
        ),
        pytest.param(
            _CHANGE_SPT,
            id="spt-change",
            marks=known_bug("0o3", "the mixture of two SPT versions is recorded as updated game files"),
        ),
    ],
)
def test_killed_while_writing_files(played_games: PlayedGames, forge: FakeForge, bulky: Bulky) -> None:
    """Kill an operation after its first and before its last file.

    The next operation works, and afterwards the change has happened completely or not
    at all, with the player's configs and profile as they were.
    """
    bulky.publish(forge)

    game = _interrupted_copy(played_games, bulky.operation)

    game.assert_recovered(bulky.operation)
