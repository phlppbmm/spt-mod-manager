"""Operations that fail halfway because something around them does.

The disk refuses a file, an earlier crash left git's lock behind, or the Forge
drops the connection. The operation may fail, and
then it has to leave the same clean choice between old and new state as a
killed one.
"""

import pytest

from blackbox.driver import RpcResult
from blackbox.http_server import Fault
from blackbox.interrupted_scenario import (
    CHANGE_SPT,
    CLEAN_PROFILE,
    DISABLE,
    ENABLE,
    INSTALL,
    REMOVE,
    UPDATE,
    Operation,
    PlayedGame,
    write_protected,
)
from blackbox.known_bugs import known_bug
from blackbox.layouts import PLUGINS_ROOT, SPT_41


def _assert_recovered(played_game: PlayedGame, operation: Operation, result: RpcResult) -> None:
    """Assert the shared contract, and that a reported success was one."""
    reached = played_game.assert_recovered(operation)
    assert reached == "new" or not result.succeeded, result.describe()


_MODS = SPT_41.mods


@pytest.mark.parametrize(
    ("operation", "folder"),
    [
        pytest.param(INSTALL, _MODS, id="install-server-mods"),
        pytest.param(
            INSTALL, PLUGINS_ROOT,
            id="install-client-mods",
            marks=known_bug("0o3", "the server part stays and blocks the next operation"),
        ),
        pytest.param(
            UPDATE, f"{_MODS}/Realism",
            id="update-server-part",
            marks=known_bug("0o3", "files of the old version are gone, the mod is still listed with it"),
        ),
        pytest.param(UPDATE, f"{PLUGINS_ROOT}/Realism", id="update-client-part"),
        pytest.param(
            REMOVE, f"{PLUGINS_ROOT}/Realism",
            id="remove-client-part",
            marks=known_bug("0o3", "the client part stays and blocks the next operation"),
        ),
        pytest.param(
            DISABLE, f"{PLUGINS_ROOT}/Realism",
            id="disable-client-part",
            marks=known_bug("0o3", "the client part stays and blocks the next operation"),
        ),
        pytest.param(ENABLE, PLUGINS_ROOT, id="enable-client-mods"),
        pytest.param(CLEAN_PROFILE, SPT_41.profiles, id="cleanup-profiles"),
    ],
)
def test_a_folder_that_cannot_be_written(played_game: PlayedGame, operation: Operation, folder: str) -> None:
    """Protect one of the folders the operation writes to, then lift that again.

    Mods with a server and a client part are affected in one of the two, so
    half of the work can be done when the operation hits the folder.
    """
    with write_protected(played_game.game.path(folder)):
        result = played_game.run(operation)

    _assert_recovered(played_game, operation, result)


@known_bug("0o3", "the mixture of two SPT versions is recorded as updated game files")
def test_an_spt_change_that_cannot_write_one_file(played_game: PlayedGame) -> None:
    """Protect one program file in the middle of those the release replaces.

    The change stops between files of two versions; the game must not stay on
    such a mixture.
    """
    with write_protected(played_game.game.path(f"{SPT_41.runtime}/SPT_Data/configs/core.json")):
        result = played_game.run(CHANGE_SPT)

    _assert_recovered(played_game, CHANGE_SPT, result)


@known_bug("0o3", "git's leftover lock blocks every later operation")
@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(INSTALL, id="install"),
        pytest.param(UPDATE, id="update"),
        pytest.param(DISABLE, id="disable"),
        pytest.param(CHANGE_SPT, id="spt-change"),
    ],
)
def test_a_lock_left_behind_by_a_killed_git(played_game: PlayedGame, operation: Operation) -> None:
    """Leave git's index lock in the game folder while no git is running.

    A git killed at the wrong moment leaves that file. The player cannot know
    about it, so it has to be gone after the next operation at the latest.
    """
    played_game.game.write({".git/index.lock": b""})

    result = played_game.run(operation)

    _assert_recovered(played_game, operation, result)


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(INSTALL, id="install"),
        pytest.param(UPDATE, id="update"),
        pytest.param(CHANGE_SPT, id="spt-change"),
    ],
)
def test_the_connection_drops_during_the_download(played_game: PlayedGame, operation: Operation) -> None:
    """Let every attempt at the download end early, then let it work again.

    The operation reports the failure, the old state is untouched, and the
    part that arrived does not spoil the next attempt.
    """
    path = played_game.download_path(operation)
    played_game.forge.inject(path, Fault(cut_after=100))

    result = played_game.run(operation)
    played_game.forge.heal(path)

    assert not result.succeeded, result.describe()
    assert path in played_game.forge.paths()
    assert played_game.assert_recovered(operation) == "old"
