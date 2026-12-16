"""Files that are written after an operation was killed and before the next one."""

from blackbox.errors import HarnessError
from blackbox.interrupted_scenario import DISABLE, ENABLE, REALISM, PlayedGame, PlayedGames
from blackbox.interruption_sweep import Sweep
from blackbox.snapshot import describe_differences

_REWRITTEN = REALISM.client("old.bundle")


def _killed_halfway(games: PlayedGames, known_steps: dict[str, list[str]]) -> PlayedGame:
    """Return a game whose mod has lost its files and still counts as installed.

    Raises:
        HarnessError: killing the disabling never leaves such a game.
    """
    steps = Sweep(lambda: games.trial(DISABLE), known_steps, DISABLE.function).steps()
    for step in range(len(steps), 0, -1):
        game = games.copy()
        game.git.hold_before(step)
        running = game.start(DISABLE)
        game.git.wait_until_held(running.process)
        running.kill()
        if not game.game.path(_REWRITTEN).exists() and frozenset(game.sptmod.mods()) == game.old.mods:
            return game
    raise HarnessError("the disabling was never killed between its files and its record")


def test_a_file_written_after_the_kill_is_kept(played_games: PlayedGames, known_steps: dict[str, list[str]]) -> None:
    """Kill a disabling that has deleted its files, then write one of them anew.

    The next operation undoes the disabling, keeps the new file next to the
    old one and is refused once to say so. Repeated, it succeeds, and nothing
    is left pending.
    """
    played_game = _killed_halfway(played_games, known_steps)
    played_game.game.write({_REWRITTEN: b"written since"})

    refused = played_game.run(ENABLE)
    repeated = played_game.run(ENABLE)

    assert refused.error.code == "MOD_FILE_WRITE_FAILED", refused.describe()
    assert f"{_REWRITTEN}.kept" in refused.error.message
    assert repeated.succeeded, repeated.describe()
    expected = ENABLE.new_state(played_game.old)
    expected = expected.with_files(expected.files.with_files({f"{_REWRITTEN}.kept": b"written since"}))
    differences = expected.differences(played_game.state())
    assert not differences, describe_differences(differences)
    assert played_game.sptmod.pending() == {}
