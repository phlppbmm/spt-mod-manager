"""Operations on a game of SPT 5 that are killed at every step they take.

The contract is the one of :mod:`blackbox.test_interrupted_steps`. The mods
bring prepatchers, which the server would apply without their mod, so half a
change would be felt at once.
"""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from blackbox.driver import SptmodBinary
from blackbox.forge import FakeForge
from blackbox.interrupted_scenario import (
    CHANGE_SPT,
    DISABLE,
    ENABLE,
    INSTALL,
    REMOVE,
    REMOVE_AND_CLEAN,
    UPDATE,
    Operation,
    PlayedGames,
    build_played_game,
    next_release,
)
from blackbox.interruption_sweep import Sweep
from blackbox.layouts import SPT_50

_OPERATIONS = {
    "install": INSTALL,
    "update": UPDATE,
    "remove": REMOVE,
    "disable": DISABLE,
    "enable": ENABLE,
    "remove-with-cleanup": REMOVE_AND_CLEAN,
    "spt-change": replace(CHANGE_SPT, request={"version": next_release(SPT_50).spt_version}),
}


@pytest.fixture(scope="session")
def spt5_template(tmp_path_factory: pytest.TempPathFactory, sptmod_binary: SptmodBinary) -> Path:
    """Build the played game of SPT 5 these scenarios start from."""
    return build_played_game(tmp_path_factory.mktemp("played-spt5"), sptmod_binary, SPT_50)


@pytest.fixture
def spt5_games(
    spt5_template: Path, tmp_path: Path, sptmod_binary: SptmodBinary, forge: FakeForge
) -> Iterator[PlayedGames]:
    """Return a source of copies of that game; none of their processes is left afterwards."""
    games = PlayedGames(spt5_template, tmp_path, sptmod_binary, forge, SPT_50)
    yield games
    games.close()


@pytest.mark.parametrize("operation", [pytest.param(value, id=name) for name, value in _OPERATIONS.items()])
def test_killed_before_any_step_on_spt5(
    spt5_games: PlayedGames, known_steps: dict[str, list[str]], operation: Operation
) -> None:
    """Kill the operation before each of its steps; it has happened completely or not at all."""
    Sweep(
        lambda: spt5_games.trial(operation), known_steps, f"spt5-{operation.function}-{sorted(operation.request)}"
    ).kill_before_every_step()
