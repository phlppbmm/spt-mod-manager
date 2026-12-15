"""Setting up sptmod on an installation without mods, and refusing to."""

from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from blackbox.conftest import Connect
from blackbox.driver import Sptmod
from blackbox.game import GameFolder, build_game
from blackbox.json_values import as_object
from blackbox.known_bugs import known_bug
from blackbox.layouts import SPT_41


def test_setup_records_the_version_and_changes_no_file(sptmod: Sptmod) -> None:
    """Set up an unmodded game, then try to set it up again through CLI and RPC.

    No byte and no permission bit may change, the mod list is empty and
    nothing is pending. The second setup is refused with its own code and
    leaves the same state, because a player may start the setup twice.
    """
    game = sptmod.game
    before = game.tree()

    result = sptmod.cli("init", "--yes")

    assert result.exit_code == 0, result.describe()
    assert game.layout.spt_version in result.output
    sptmod.check(before, [], exact_modes=True)
    assert as_object(sptmod.rpc("status").data)["spt_version"] == game.layout.spt_version

    again = sptmod.cli("init", "--yes")
    assert again.exit_code == 10, again.describe()
    assert sptmod.rpc("init_game_dir").error.code == "ALREADY_INITIALIZED"
    sptmod.check(before, [], exact_modes=True)


def test_setup_asks_for_a_version_it_cannot_read(tmp_path: Path, connect: Connect) -> None:
    """Set up a game whose server executable names no version, over RPC.

    The first call fails with the code the setup screen asks the player on,
    and must not leave a half-made setup; the repeated call with an answer
    succeeds and later calls know that version.
    """
    sptmod = connect(build_game(tmp_path / "game", SPT_41, readable_version=False))
    before = sptmod.game.tree()

    assert sptmod.rpc("init_game_dir").error.code == "SPT_VERSION_UNKNOWN"
    assert not sptmod.game.path(".git").exists()

    answered = as_object(sptmod.rpc("init_game_dir", spt_version="4.1.7").data)
    assert answered["spt_version"] == "4.1.7"
    sptmod.check(before, [], exact_modes=True)
    assert as_object(sptmod.rpc("status").data)["spt_version"] == "4.1.7"


@pytest.mark.parametrize(
    ("arguments", "answers"),
    [
        pytest.param(["--spt-version", "4.1.7"], "", id="given-as-option"),
        pytest.param([], "4.1.7\n", id="answered-at-the-prompt"),
    ],
)
def test_command_line_setup_takes_the_version_from_the_player(
    tmp_path: Path, connect: Connect, arguments: list[str], answers: str
) -> None:
    """Set up a game without a readable version from the command line.

    The version comes from the option or from the prompt and has to be
    remembered, because every Forge query needs it.
    """
    sptmod = connect(build_game(tmp_path / "game", SPT_41, readable_version=False))
    before = sptmod.game.tree()

    result = sptmod.cli("init", *arguments, answers=answers)

    assert result.exit_code == 0, result.describe()
    sptmod.check(before, [], exact_modes=True)
    assert as_object(sptmod.rpc("status").data)["spt_version"] == "4.1.7"


def _files_of(root: Path) -> dict[str, bytes]:
    """Return every file below ``root``, sptmod's own bookkeeping included."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({}, id="empty-folder"),
        pytest.param({"holiday/photo.jpg": b"jpg"}, id="unrelated-folder"),
        pytest.param({"SPT_Runtime/SPT.Server.exe": b"MZ"}, id="server-without-client-loader"),
        pytest.param({"BepInEx/core/BepInEx.dll": b"MZ"}, id="client-loader-without-server"),
        pytest.param(
            {"SPT_Data/Server/configs/core.json": b"{}", "user/mods/x.txt": b"x", "BepInEx/core/a.dll": b"MZ"},
            id="flat-spt-3-installation",
        ),
    ],
)
def test_setup_refuses_a_folder_that_is_no_game(tmp_path: Path, connect: Connect, files: Mapping[str, bytes]) -> None:
    """Point the setup at a folder that is no supported game, through CLI and RPC.

    Both refuse with their own code and write nothing at all, not even
    bookkeeping, because the folder may hold anything.
    """
    root = tmp_path / "folder"
    root.mkdir()
    game = GameFolder(root, SPT_41)
    game.write(files)
    sptmod = connect(game)

    result = sptmod.cli("init", "--yes")

    assert result.exit_code == 3, result.describe()
    assert sptmod.rpc("init_game_dir").error.code == "NOT_A_GAME_DIR"
    assert _files_of(root) == dict(files)


def test_setup_refuses_a_missing_folder(tmp_path: Path, sptmod: Sptmod) -> None:
    """Name a folder that does not exist; it is refused and not created."""
    missing = tmp_path / "missing"

    assert sptmod.rpc("init_game_dir", path=str(missing)).error.code == "NOT_A_GAME_DIR"
    assert not missing.exists()


def _assert_retry_works(sptmod: Sptmod) -> None:
    """Assert that the game is untouched by the failed setup and a second one succeeds."""
    before = sptmod.game.tree()
    assert sptmod.rpc("init_game_dir").succeeded
    sptmod.check(before, [], exact_modes=True)


def _assert_no_leftovers(sptmod: Sptmod) -> None:
    """Assert that the failed setup left no bookkeeping a player could stumble over."""
    assert not sptmod.game.path(".git").exists()
    assert not sptmod.game.path(".gitignore").exists()


@pytest.mark.parametrize(
    "expectation",
    [
        pytest.param(_assert_retry_works, id="can-be-repeated"),
        pytest.param(
            _assert_no_leftovers,
            id="leaves-no-bookkeeping",
            marks=known_bug("xje", "a failed setup leaves its .gitignore in the game folder"),
        ),
    ],
)
def test_failed_setup(sptmod: Sptmod, expectation: Callable[[Sptmod], None]) -> None:
    """Let the setup fail on a config it may not read, then make that readable.

    A config that cannot be read cannot be recorded, so the setup has to fail;
    the folder has to be as before and the setup has to work once the cause is
    gone.
    """
    config = sptmod.game.path("BepInEx/config/BepInEx.cfg")
    before = sptmod.game.tree()
    config.chmod(0)
    failed = sptmod.rpc("init_game_dir")
    config.chmod(0o644)

    assert not failed.succeeded, failed.describe()
    assert not before.differences(sptmod.game.tree(), exact_modes=True)
    expectation(sptmod)
