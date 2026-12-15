"""Operations that are killed while they download."""

import pytest

from blackbox.http_server import Fault
from blackbox.interrupted_scenario import CHANGE_SPT, INSTALL, UPDATE, Operation, PlayedGame

_HELD_BYTES = 100


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(INSTALL, id="install"),
        pytest.param(UPDATE, id="update"),
        pytest.param(CHANGE_SPT, id="spt-change"),
    ],
)
def test_killed_during_the_download(played_game: PlayedGame, operation: Operation) -> None:
    """Kill an operation while its download is still arriving.

    Nothing has touched the game yet, so the old state has to be intact, and
    the half of a file that was kept must not end up in the repeated attempt.
    """
    path = played_game.download_path(operation)
    download = played_game.forge.inject(path, Fault(hold_after=_HELD_BYTES))
    call = played_game.start(operation)
    download.wait_until_held()

    call.kill()
    played_game.forge.heal(path)

    assert played_game.assert_recovered(operation) == "old"
