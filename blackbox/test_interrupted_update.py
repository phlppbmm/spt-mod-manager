"""Updates of a mod whose files change in the meantime."""

import pytest

from blackbox.http_server import Fault
from blackbox.interrupted_scenario import REALISM, REMOVE, UPDATE, PlayedGame
from blackbox.known_bugs import known_bug
from blackbox.snapshot import describe_differences


@pytest.mark.parametrize(
    "deleted",
    [
        pytest.param(
            REALISM.client("old.bundle"),
            id="file-the-new-version-drops",
            marks=known_bug("0o3", "the update fails because the file it wants to delete is gone already"),
        ),
        pytest.param(REALISM.client("Realism.dll"), id="file-the-new-version-ships"),
    ],
)
def test_updating_a_mod_that_has_deleted_one_of_its_files(played_game: PlayedGame, deleted: str) -> None:
    """Let a mod delete a file it was installed with, then update it.

    Mods clean up after themselves. The update succeeds and leads to exactly
    the files of the new version, whether it still ships that file or not.
    """
    played_game.game.mod_file(deleted).unlink()

    result = played_game.run(UPDATE)

    assert result.succeeded, result.describe()
    differences = UPDATE.new_state(played_game.old).differences(played_game.state())
    assert not differences, describe_differences(differences)
    assert played_game.sptmod.pending() == {}


@known_bug("0o3", "the update installs the new version of the removed mod")
def test_a_mod_removed_during_the_download_of_its_update_stays_removed(played_game: PlayedGame) -> None:
    """Remove a mod while its update is still downloading, then let the download finish.

    The player decided last to remove the mod. However the update ends, it
    must not bring the mod back.
    """
    path = played_game.download_path(UPDATE)
    download = played_game.forge.inject(path, Fault(hold_after=100))
    update = played_game.start(UPDATE)
    download.wait_until_held()

    removed = played_game.run(REMOVE)
    download.release()
    update.wait()

    assert removed.succeeded, removed.describe()
    differences = REMOVE.new_state(played_game.old).differences(played_game.state())
    assert not differences, describe_differences(differences)
    assert played_game.sptmod.pending() == {}
