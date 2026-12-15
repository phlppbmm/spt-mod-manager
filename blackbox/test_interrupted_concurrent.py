"""Two operations on the same game at once.

The first operation is held right before its last step, the last git call that
changes anything: its files are in the game folder, and nothing knows yet what
they are. The second one is
started in that moment. Both have to complete as if they had been started one
after the other.
"""

import pytest

from blackbox.driver import RpcResult, RunningCall
from blackbox.errors import HarnessError
from blackbox.interrupted_scenario import DISABLE, ENABLE, INSTALL, UPDATE, Operation, PlayedGames
from blackbox.interruption_sweep import Sweep
from blackbox.known_bugs import known_bug
from blackbox.snapshot import describe_differences


def _wait_until_it_waits(call: RunningCall[RpcResult]) -> None:
    """Wait until ``call`` reports that another operation is in its way, or has ended.

    Raises:
        HarnessError: it does neither.
    """
    try:
        call.wait_for_output("waiting for another operation")
    except HarnessError:
        if call.process.poll() is None:
            raise


@pytest.mark.parametrize(
    ("first", "second", "reports_waiting"),
    [
        pytest.param(
            INSTALL, UPDATE, True,
            id="update-during-an-install",
            marks=known_bug("0o3", "the update records the files of the install, which then fails"),
        ),
        pytest.param(UPDATE, INSTALL, True, id="install-during-an-update"),
        pytest.param(INSTALL, DISABLE, False, id="disable-during-an-install"),
        pytest.param(UPDATE, ENABLE, False, id="enable-during-an-update"),
    ],
)
def test_both_operations_complete(
    played_games: PlayedGames,
    known_steps: dict[str, list[str]],
    first: Operation,
    second: Operation,
    reports_waiting: bool,
) -> None:
    """Start the second operation while the first has written but not recorded its files.

    An install and an update look at the game before they wait for their turn,
    so the first operation continues only once the second one waits or has
    ended. Disabling and enabling report no progress; for them the first
    operation continues at once, and the result has to be the same either way.
    """
    steps = Sweep(lambda: played_games.trial(first), known_steps, first.function).steps()
    played_game = played_games.copy()
    played_game.git.hold_before(len(steps))
    running = played_game.start(first)
    played_game.git.wait_until_held(running.process)

    other = played_game.start(second)
    if reports_waiting:
        _wait_until_it_waits(other)
    played_game.git.release()
    outcomes = [running.wait(), other.wait()]

    assert all(outcome.succeeded for outcome in outcomes), "\n".join(outcome.describe() for outcome in outcomes)
    differences = second.new_state(first.new_state(played_game.old)).differences(played_game.state())
    assert not differences, describe_differences(differences)
    assert played_game.sptmod.pending() == {}
