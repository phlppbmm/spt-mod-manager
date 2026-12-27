"""The ``sptmod new`` commands and the RPC functions behind the same services.

The player's games are found below a home directory of the test, as Steam
installs them, and the release comes from a mocked source.
"""

import errno
import fcntl
import io
import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner, Result

from conftest import invoke_rpc
from fixture_types import MakeArchive
from fixtures_rpc import install_request
from fixtures_spt import SptReleaseSource
from new_installations import (
    BUILD,
    OLDER_BUILD,
    SPT,
    contents,
    finished_installation,
    make_game,
    offer_release,
    release_files,
)
from sptmod.cli import app
from sptmod.core import services
from sptmod.core.game_dir import is_game_dir
from sptmod.server import rpc

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory without any game, and nothing that leads out of it."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("COLUMNS", "400")
    for name in ("XDG_DATA_HOME", "WINEPREFIX"):
        monkeypatch.delenv(name, raising=False)
    return folder


@pytest.fixture
def steam_game(home: Path) -> Path:
    """The game as Steam installs it."""
    apps = home / ".local/share/Steam/steamapps"
    apps.mkdir(parents=True)
    (apps / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{\n"0"\n{{\n"path" "{apps.parent}"\n}}\n}}\n', encoding="utf-8"
    )
    (apps / "appmanifest_3932890.acf").write_text(
        '"AppState"\n{\n"appid" "3932890"\n"installdir" "Tarkov"\n}\n', encoding="utf-8"
    )
    return make_game(apps / "common/Tarkov/build")


@pytest.fixture
def source(spt_release_source: SptReleaseSource, make_archive: MakeArchive) -> SptReleaseSource:
    """A release source that offers the release for the game."""
    offer_release(spt_release_source, make_archive)
    return spt_release_source


def _new(*arguments: str | Path, answer: str | None = None) -> Result:
    """Run ``sptmod new`` with ``arguments``."""
    return CliRunner().invoke(app, ["new", *map(str, arguments)], input=answer)


def _names_no_git(result: Result) -> bool:
    words = result.output.lower().split()
    return not {"git", "commit", "repository"}.intersection(words)


@pytest.mark.usefixtures("source")
def test_games_lists_version_size_and_fit(steam_game: Path) -> None:
    """One look tells whether a new installation is possible."""
    result = _new("games")

    assert result.exit_code == 0
    for expected in (str(steam_game), "Steam", f"1.3.5.1.{BUILD}", "0.0 GB", "Your game fits"):
        assert expected in result.output


@pytest.mark.usefixtures("steam_game")
def test_games_are_listed_while_the_releases_cannot_be_read(spt_release_source: SptReleaseSource) -> None:
    """The game is a local fact; only its fit is unknown then."""
    spt_release_source.unavailable()

    result = _new("games")

    assert result.exit_code == 0
    assert str(BUILD) in result.output
    assert "not available right now" in result.output


@pytest.mark.usefixtures("home")
def test_without_any_game_the_player_learns_how_to_name_one() -> None:
    """Listing succeeds with a hint, creating is refused with the same one."""
    listed = _new("games")
    created = _new("create", "SPT5", "--yes")

    assert (listed.exit_code, created.exit_code) == (0, 23)
    assert "--game" in listed.output
    assert "--game" in created.output


@pytest.mark.usefixtures("source")
def test_the_only_game_is_taken_and_the_plan_shown_before_asking(steam_game: Path, tmp_path: Path) -> None:
    """Declining changes nothing; agreeing ends with the complete installation."""
    target = tmp_path / "SPT5"

    declined = _new("create", target, answer="n\n")

    assert declined.exit_code == 1
    assert not target.exists()
    for expected in (str(steam_game), "Copy your game", f"Download SPT {SPT}", "needed", "free", "start?"):
        assert expected in declined.output
    accepted = _new("create", target, answer="y\n")
    assert accepted.exit_code == 0
    assert f"SPT {SPT} is ready in {target}" in accepted.output
    assert contents(target) == finished_installation(steam_game)
    assert _names_no_git(declined)
    assert _names_no_git(accepted)


@pytest.mark.parametrize("is_shared", [True, False], ids=["shared", "full-copy"])
@pytest.mark.usefixtures("source", "steam_game")
def test_the_plan_says_when_the_copy_takes_no_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_shared: bool
) -> None:
    """Setup: the system answers whether both folders can share data; declining keeps it a look."""

    def share(*request: object) -> int:
        del request
        if not is_shared:
            raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP))
        return 0

    monkeypatch.setattr(fcntl, "ioctl", share)

    result = _new("create", tmp_path / "SPT5", answer="n\n")

    assert ("shares its data" in result.output) == is_shared


@pytest.mark.usefixtures("source")
def test_several_games_have_to_be_told_apart(steam_game: Path, home: Path, tmp_path: Path) -> None:
    """Both are named, and ``--game`` chooses.

    Setup: a second game in the drive of the usual Wine prefix.
    """
    second = make_game(home / ".wine/drive_c/Battlestate Games/EFT")
    prefix = home / ".wine"
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices/c:").symlink_to("../drive_c")
    (prefix / "system.reg").write_text(
        "WINE REGISTRY Version 2\n\n"
        "[Software\\\\Wow6432Node\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Uninstall\\\\EscapeFromTarkov] 1\n"
        '"InstallLocation"="C:\\\\Battlestate Games\\\\EFT"\n',
        encoding="utf-8",
    )

    refused = _new("create", tmp_path / "SPT5", "--yes")
    chosen = _new("create", tmp_path / "SPT5", "--yes", "--game", second, "--spt-version", SPT)

    assert refused.exit_code == 23
    assert str(steam_game) in refused.output
    assert "EFT" in refused.output
    assert chosen.exit_code == 0


@pytest.mark.usefixtures("source", "home")
def test_a_game_that_does_not_fit_is_refused_without_asking(tmp_path: Path) -> None:
    """The exit code is the one of every other version mismatch, and the way out is named."""
    game = make_game(tmp_path / "old", OLDER_BUILD)

    result = _new("create", tmp_path / "SPT5", "--game", game)

    assert result.exit_code == 19
    assert "Update the game first" in result.output
    assert "start?" not in result.output


@pytest.mark.usefixtures("source")
def test_a_folder_that_cannot_be_used_or_is_too_small_is_refused(
    steam_game: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both have the exit code of the folder, the one the player can change."""
    del steam_game
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos/holiday.jpg").write_bytes(b"photo")
    used = _new("create", tmp_path / "photos", "--yes")
    full = shutil.disk_usage(tmp_path)._replace(free=1)

    def usage(path: Path) -> object:
        del path
        return full

    monkeypatch.setattr(shutil, "disk_usage", usage)
    small = _new("create", tmp_path / "SPT5", "--yes")

    assert (used.exit_code, small.exit_code) == (24, 24)
    assert "not empty" in used.output
    assert "not enough space" in small.output


def _interrupting(target: Path) -> Callable[[str], None]:
    """End the command as Ctrl+C does."""
    del target

    def act(message: str) -> None:
        del message
        raise KeyboardInterrupt

    return act


def _cancelling(target: Path) -> Callable[[str], None]:
    """Stop the creation from another terminal."""

    def act(message: str) -> None:
        del message
        assert _new("cancel", target).exit_code == 0

    return act


@pytest.mark.parametrize(
    ("stopping", "code", "words"),
    [
        pytest.param(_interrupting, 130, "continue with: sptmod new create", id="ctrl-c"),
        pytest.param(_cancelling, 25, "choosing the same folder again", id="cancel"),
    ],
)
@pytest.mark.usefixtures("source")
def test_a_stopped_creation_says_how_to_continue(
    steam_game: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stopping: Callable[[Path], Callable[[str], None]],
    code: int,
    words: str,
) -> None:
    """The next call shows that it continues and completes the installation.

    Setup: the stop comes while the system is asked to put the first file of
    the copy in its place.
    """
    target = tmp_path / "SPT 5"
    stop = stopping(target)
    really = os.replace

    def replace(old: str | Path, new: str | Path) -> None:
        if "/client/" in str(new):
            stop(str(new))
        really(old, new)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        stopped = _new("create", target, "--yes")

    assert stopped.exit_code == code
    assert words in stopped.output
    assert _names_no_git(stopped)
    continued = _new("create", target, "--yes")
    assert continued.exit_code == 0
    assert "continues the unfinished installation" in continued.output
    assert contents(target) == finished_installation(steam_game)


def test_there_is_nothing_to_cancel_elsewhere(tmp_path: Path) -> None:
    """The folder is refused as every other wrong one."""
    result = _new("cancel", tmp_path)

    assert result.exit_code == 24
    assert "no unfinished installation" in result.output


@pytest.mark.usefixtures("steam_game")
def test_what_setup_has_to_say_is_printed(
    tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> None:
    """A folder with two server folders is set up, and the player learns which one is used.

    Setup: the release brings an empty folder ``SPT`` besides the real one.
    """
    archive = make_archive({**release_files(), "SPT/": ""}, "zip")
    spt_release_source.offer(archive, version=SPT, client_build=str(BUILD))

    result = _new("create", tmp_path / "SPT5", "--yes")

    assert result.exit_code == 0
    assert "warning:" in result.output
    assert "SPT_Runtime as the runtime directory" in result.output


@pytest.mark.usefixtures("source")
def test_the_app_finds_plans_creates_and_cancels_through_rpc(steam_game: Path, tmp_path: Path) -> None:
    """Every function answers with the fields the app reads, and steps arrive with the asked-for ID."""
    target = tmp_path / "SPT5"

    _, [games] = invoke_rpc("find_live_clients", {})
    _, [releases] = invoke_rpc("list_installable_releases", {})
    _, [judged] = invoke_rpc("plan_new_installation", {"source": str(steam_game)})
    code, lines = invoke_rpc(
        "create_new_installation",
        {"source": str(steam_game), "target": str(target), "spt_version": SPT, "operation_id": "op-1"},
    )
    refused, [error] = invoke_rpc("cancel_new_installation", {"target": str(target)})

    assert [game["path"] for game in games["data"]] == [str(steam_game)]
    assert releases["data"][0]["spt_version"] == SPT
    assert (judged["data"]["verdict"], judged["data"]["target"]) == ("fits", None)
    assert code == 0
    assert {line["operation_id"] for line in lines[:-1]} == {"op-1"}
    assert {"copy", "download", "extract", "setup"} <= {line["step"] for line in lines[:-1]}
    assert lines[-1]["data"] == {
        "operation_id": "op-1",
        "game_dir": str(target),
        "spt_version": SPT,
        "client_build": BUILD,
        "warnings": [],
    }
    assert (refused, error["data"]["code"]) == (1, "INSTALLATION_TARGET_UNUSABLE")
    assert services.status(target).spt_version == SPT


@pytest.mark.usefixtures("source")
def test_warnings_about_the_game_come_before_the_question(steam_game: Path, tmp_path: Path) -> None:
    """The player decides knowing that files are missing, and is told again at the end."""
    (steam_game / "EscapeFromTarkov_Data/globalgamemanagers").unlink()

    declined = _new("create", tmp_path / "SPT5", answer="n\n")
    accepted = _new("create", tmp_path / "SPT5", "--yes")

    asked = declined.output.index("start?")
    assert 0 < declined.output.index("warning: 1 file of your game is missing") < asked
    assert accepted.exit_code == 0
    assert accepted.output.count("warning: 1 file of your game is missing") == 2


@pytest.fixture
def call_without_reader(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, dict[str, object]], None]:
    """Call an RPC function whose output goes into a pipe nobody reads, as after the app was closed."""

    def call(name: str, request: dict[str, object]) -> None:
        reading, writing = os.pipe()
        os.close(reading)
        with monkeypatch.context() as patch, os.fdopen(writing, "wb", buffering=0) as output:
            patch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(request).encode())))
            patch.setattr(sys, "stdout", SimpleNamespace(buffer=output))
            with pytest.raises(BrokenPipeError):
                rpc.main(name)

    return call


@pytest.mark.usefixtures("source")
def test_closing_the_app_stops_the_creation_which_can_be_continued(
    steam_game: Path, tmp_path: Path, call_without_reader: Callable[[str, dict[str, object]], None]
) -> None:
    """Nobody would see or stop it any more, and it may still copy for an hour."""
    target = tmp_path / "SPT5"

    call_without_reader(
        "create_new_installation", {"source": str(steam_game), "target": str(target), "spt_version": SPT}
    )

    assert not is_game_dir(target)
    services.create_new_installation(steam_game, target, SPT)
    assert contents(target) == finished_installation(steam_game)


def test_closing_the_app_lets_other_work_finish(
    fake_game_dir: Path, make_archive: MakeArchive, call_without_reader: Callable[[str, dict[str, object]], None]
) -> None:
    """Installing a mod takes seconds and is better done than half done."""
    call_without_reader("install_from_archive", install_request(fake_game_dir, make_archive))

    assert services.list_mods(fake_game_dir)
