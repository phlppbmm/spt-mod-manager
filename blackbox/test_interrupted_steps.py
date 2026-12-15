"""Operations that are killed, or refused by git, at every step they take.

A step is a git call that can change the repository or the index. The steps
are counted in an undisturbed run, so nothing here knows which calls an
implementation makes or how many. One that records without the git program
has no steps, and these scenarios then fail to set up instead of passing.
"""

import pytest

from blackbox.interrupted_scenario import (
    CHANGE_SPT,
    CHANGE_SPT_AFTER_PLAYING,
    CLEAN_PROFILE,
    DISABLE,
    ENABLE,
    INSTALL,
    REMOVE,
    REMOVE_AND_CLEAN,
    UPDATE,
    Operation,
    PlayedGames,
)
from blackbox.interruption_sweep import Sweep

_OPERATIONS = {
    "install": INSTALL,
    "update": UPDATE,
    "remove": REMOVE,
    "disable": DISABLE,
    "enable": ENABLE,
    "spt-change": CHANGE_SPT,
    "spt-change-after-playing": CHANGE_SPT_AFTER_PLAYING,
    "cleanup": CLEAN_PROFILE,
    "remove-with-cleanup": REMOVE_AND_CLEAN,
}
# Its request names a folder that exists only once the played game was built.
_REBUILD = "local-rebuild"
_NAMES = [*_OPERATIONS, _REBUILD]


@pytest.fixture
def sweep(request: pytest.FixtureRequest, played_games: PlayedGames, known_steps: dict[str, list[str]]) -> Sweep:
    """Return the sweep of the operation the test is parametrized with."""
    name: str = request.param
    operation: Operation = played_games.rebuild if name == _REBUILD else _OPERATIONS[name]
    return Sweep(lambda: played_games.trial(operation), known_steps, name)


_every_operation = pytest.mark.parametrize("sweep", _NAMES, indirect=True)


@_every_operation
def test_killed_before_any_step(sweep: Sweep) -> None:
    """Kill the operation before each of its steps, every time on a fresh copy of the game.

    The next operation works, and afterwards the change has happened
    completely or not at all. The edited configs and the profile of the player
    are part of both states; after playing, the first steps secure the edits
    themselves.
    """
    sweep.kill_before_every_step()


@_every_operation
def test_killed_after_the_last_step(sweep: Sweep) -> None:
    """Kill the operation when git has finished its last step but sptmod has not.

    The same contract holds, although sptmod never got to report success.
    """
    sweep.kill_after_the_last_step()


@_every_operation
def test_git_refuses_any_step(sweep: Sweep) -> None:
    """Let each step fail in turn, as a full disk would, every time on a fresh copy.

    Whatever sptmod does about it, the same contract holds, and it may report
    success only for a change that has happened.
    """
    sweep.refuse_every_step()
