"""Operations that fail halfway because something around them does.

The disk refuses a file, an earlier crash left git's lock behind, or the Forge
drops the connection. The operation may fail, and
then it has to leave the same clean choice between old and new state as a
killed one.
"""

import pytest

from blackbox.archives import bulk, server_mod
from blackbox.driver import RpcResult
from blackbox.forge import FakeForge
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
from blackbox.layouts import PLUGINS_ROOT, SPT_41
from blackbox.operations import Operations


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
        ),
        pytest.param(
            UPDATE, f"{_MODS}/Realism",
            id="update-server-part",
        ),
        pytest.param(UPDATE, f"{PLUGINS_ROOT}/Realism", id="update-client-part"),
        pytest.param(
            REMOVE, f"{PLUGINS_ROOT}/Realism",
            id="remove-client-part",
        ),
        pytest.param(
            DISABLE, f"{PLUGINS_ROOT}/Realism",
            id="disable-client-part",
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


def test_an_spt_change_that_cannot_write_one_file(played_game: PlayedGame) -> None:
    """Protect one program file in the middle of those the release replaces.

    The change stops between files of two versions; the game must not stay on
    such a mixture.
    """
    with write_protected(played_game.game.path(f"{SPT_41.runtime}/SPT_Data/configs/core.json")):
        result = played_game.run(CHANGE_SPT)

    _assert_recovered(played_game, CHANGE_SPT, result)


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


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(Fault(short_body=100), id="beginning-of-the-file"),
        pytest.param(Fault(other_body=b"<html>Please try again later</html>"), id="another-file"),
    ],
)
@pytest.mark.parametrize("operation", [pytest.param(INSTALL, id="install"), pytest.param(UPDATE, id="update")])
def test_the_server_claims_a_short_file_is_complete(
    played_game: PlayedGame, operation: Operation, fault: Fault
) -> None:
    """Serve a file that is too short as if it were whole, then the right one.

    The operation refuses the file and the old state is untouched. The next
    attempt asks for the whole file again, because what arrived is no
    beginning it could rely on.
    """
    path = played_game.download_path(operation)
    played_game.forge.inject(path, fault)

    result = played_game.run(operation)
    played_game.forge.heal(path)

    assert not result.succeeded, result.describe()
    assert path in played_game.forge.paths()
    assert played_game.assert_recovered(operation) == "old"
    ranges = [request.headers.get("range") for request in played_game.forge.requests if request.path == path]
    assert ranges == [None, None]


def test_a_wrong_file_is_cut_off_and_continued_with_the_right_one(managed: Operations, forge: FakeForge) -> None:
    """Let the server start on a wrong file, drop the connection and then work again.

    Nothing tells the next attempt that the part it continues belongs to
    another file, so it may fail on a mixture of both. The one after it has to
    succeed without the player clearing anything. The files are large, because
    sptmod keeps no part smaller than 64 KiB.
    """
    sptmod = managed.sptmod
    mod = server_mod("BigMap", files={"maps/big.bundle": bulk(200_000)})
    archive = mod.archive()
    version = forge.publish_version(forge.publish_mod("BigMap"), mod.version, archive)
    sptmod.arrange_rpc("sync_catalog")
    before = sptmod.game.tree()
    forge.inject(version.file_path, Fault(other_body=bulk(len(archive), seed=2), cut_after=100_000))

    assert managed.install_from_forge("BigMap").refusal
    forge.heal(version.file_path)
    sptmod.check(before, [])
    continued = managed.install_from_forge("BigMap")
    if continued.refusal:
        sptmod.check(before, [])
        managed.install_from_forge("BigMap").expect_success()

    sptmod.check(before.with_files(mod.installed(sptmod.game.layout)), [("BigMap", "1.0.0", "installed")])
    ranges = [request.headers.get("range") for request in forge.requests if request.path == version.file_path]
    assert ranges[1] is not None, "the part was not continued, so the scenario tested nothing"
