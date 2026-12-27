"""Folders, disks and downloads no new installation is made with."""

import base64
import io
import json
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from blackbox.forge import FakeForge
from blackbox.http_server import Fault
from blackbox.json_values import as_list, as_object
from blackbox.layouts import SPT_41
from blackbox.live_game import LiveGame, fingerprint
from blackbox.new_installation import UNFINISHED, Creation

# For what a false release has on top; both then have the same size.
_ROOM = 8192
_ESCAPED = "escaped.txt"


def _with_a_photo(target: Path, game: LiveGame) -> Path:
    del game
    target.mkdir()
    (target / "photo.jpg").write_bytes(b"jpg")
    return target


def _a_file(target: Path, game: LiveGame) -> Path:
    del game
    target.write_bytes(b"notes")
    return target


def _a_link(target: Path, game: LiveGame) -> Path:
    del game
    (target.parent / "elsewhere").mkdir()
    target.symlink_to(target.parent / "elsewhere")
    return target


def _inside_the_game(target: Path, game: LiveGame) -> Path:
    del target
    return game.root / "SPT"


def _inside_the_game_by_a_link(target: Path, game: LiveGame) -> Path:
    target.symlink_to(game.root)
    return target / "SPT"


def _around_the_game(target: Path, game: LiveGame) -> Path:
    del target
    return game.root.parent


def _the_game_itself(target: Path, game: LiveGame) -> Path:
    del target
    return game.root


@pytest.mark.parametrize(
    ("make", "words"),
    [
        pytest.param(_with_a_photo, "is not empty", id="not-empty"),
        pytest.param(_a_file, "is no folder", id="a-file"),
        pytest.param(_a_link, "is a link to another place", id="a-link"),
        pytest.param(_inside_the_game, "must not lie in one another", id="inside-the-live-game"),
        pytest.param(_inside_the_game_by_a_link, "must not lie in one another", id="inside-the-live-game-by-a-link"),
        pytest.param(_around_the_game, "must not lie in one another", id="around-the-live-game"),
        pytest.param(_the_game_itself, "must not lie in one another", id="the-live-game-itself"),
    ],
)
def test_a_target_that_cannot_be_used(
    creation: Creation, live_game: LiveGame, make: Callable[[Path, LiveGame], Path], words: str
) -> None:
    """Choose a folder that is taken or lies in the wrong place, through RPC and CLI.

    Planning and creating refuse it and say why, and what is there keeps
    every byte, time and mode.
    """
    target = make(creation.target, live_game)
    place = target if target.exists() else target.parent
    before = fingerprint(place)
    request = {**creation.request, "target": str(target)}

    planned = creation.player.rpc("plan_new_installation", path=None, **request)
    created = creation.player.rpc("create_new_installation", path=None, **request)
    typed = creation.player.cli("new", "create", str(target), "--game", str(live_game.root), "--yes")

    for error in (planned.error, created.error):
        assert (error.code, words in error.message) == ("INSTALLATION_TARGET_UNUSABLE", True), error
    assert typed.exit_code == 24, typed.describe()
    assert words in " ".join(typed.errors.split())
    assert fingerprint(place) == before


def test_a_disk_that_is_too_small(creation: Creation, forge: FakeForge) -> None:
    """Let the source announce a release bigger than any disk.

    No disk of the machine has to be full for that. Plan and command line say
    how much is needed and how much is free before anything is written, and
    creating is refused.
    """
    path = urlsplit(forge.releases_url).path
    listing = [
        {
            "tag_name": SPT_41.spt_version,
            "name": f"SPT {SPT_41.spt_version} ({SPT_41.client_build})",
            "html_url": f"{forge.origin}/spt/{SPT_41.spt_version}",
            "published_at": "2025-06-01T12:00:00Z",
            "draft": False,
            "prerelease": False,
            "assets": [
                {
                    "name": "SPT.7z",
                    "browser_download_url": f"{forge.origin}/spt/download/{SPT_41.spt_version}",
                    "size": 10**17,
                }
            ],
        }
    ]
    forge.inject(path, Fault(other_body=json.dumps(listing).encode()))

    plan = as_object(creation.plan().data)
    created = creation.run()
    typed = creation.start_cli().wait()

    assert (plan["verdict"], plan["ready"]) == ("fits", False)
    assert "not enough space" in str(plan["problem"])
    assert created.error.code == "INSTALLATION_TARGET_UNUSABLE"
    assert created.error.message.startswith("There is not enough space for")
    assert typed.exit_code == 24, typed.describe()
    assert "GB needed" in typed.output
    assert not creation.target.exists()


def _archive(files: Mapping[str, bytes], size: int) -> bytes:
    """Return a zip of exactly ``size`` bytes with ``files`` in it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    filled = len(buffer.getvalue())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.comment = b"." * (size - filled)
    return buffer.getvalue()


type Falsify = Callable[[Mapping[str, bytes], int], bytes]


def _with(path: str, content: bytes = b"x") -> Falsify:
    return lambda files, size: _archive({**files, path: content}, size)


def _without(*names: str) -> Falsify:
    return lambda files, size: _archive(
        {path: content for path, content in files.items() if not path.endswith(names)}, size
    )


def _seven_zip(encoded: str) -> Falsify:
    return lambda _, size: base64.b64decode(encoded).ljust(size, b"\0")


# Real releases are 7z archives, whose links are unpacked as links. These hold
# "BepInEx/away", a link to "../../../../tmp", and the second one also a file
# "BepInEx/away/escaped.txt". Nothing here can write one, so they are ready-made.
_LINK = (
    "N3q8ryccAASg2rJCZgAAAAAAAAAUAAAAAAAAAHcOUxMuLi8uLi8uLi8uLi90bXABAFIBBAYAAQkPAAcLAQABAQAMDwAICgHP7LpM"
    "AAAFARkBABEbAEIAZQBwAEkAbgBFAHgALwBhAHcAYQB5AAAAFAoBAKCIRhIPlt0BFQYBACCE/6EAAAAXBg8BCVcABwsBAAEhIQEY"
    "DFMAAA=="
)
_LINK_AND_A_FILE_THROUGH_IT = (
    "N3q8ryccAARrLwNTkgAAAAAAAAAWAAAAAAAAANVlYPkuLi8uLi8uLi8uLi90bXB44ACYAHpdAACBMweuD87ysgwHyEQP2/iaT6XM"
    "hwUeKuP58Bmh1pKLjqnAXQIhm0mrQ/E4bVPnJDGNhrjM5XEDVkPVsJKpT37dd0yZaoUSXQBqbjY23j9Vp1XNhfxNJVmCOUsvArl5"
    "mXHLhaidtBWTdUw3O/z1TVhV8RqI/Kx4QAAAABcGEAEJgIIABwsBAAEhIQEYDICZAAA="
)


@pytest.mark.parametrize(
    "falsify",
    [
        pytest.param(_with(f"../../{_ESCAPED}"), id="a-path-out-of-the-folder"),
        pytest.param(_with(f"BepInEx\\..\\..\\..\\{_ESCAPED}"), id="a-windows-path-out-of-the-folder"),
        pytest.param(_with(f"/var/tmp/{_ESCAPED}"), id="an-absolute-path"),
        pytest.param(_seven_zip(_LINK), id="a-link"),
        pytest.param(_seven_zip(_LINK_AND_A_FILE_THROUGH_IT), id="a-file-through-a-link"),
        pytest.param(_with(".git/config", b"[core]\n\tfsmonitor = touch escaped\n"), id="a-history"),
        pytest.param(_with("BepInEx/plugins/x/.GIT/config"), id="a-history-deep-inside"),
        pytest.param(_with(".gitignore", b"*\n"), id="rules-of-sptmod"),
        pytest.param(_with(f"{UNFINISHED}/state.json", b"{}"), id="a-state-of-sptmod"),
        pytest.param(_without("SPT.Server.exe", "SPT.Server.Linux"), id="without-the-server"),
        pytest.param(_without("winhttp.dll"), id="without-the-loader"),
    ],
)
def test_a_release_that_is_not_what_it_says(creation: Creation, forge: FakeForge, falsify: Falsify) -> None:
    """Serve a release that would write elsewhere, brings what sptmod keeps itself, or is not whole.

    Creating is refused, nothing lands outside of the unfinished folder, and
    once the source serves the true release, creating again completes it: the
    bad download is not kept.
    """
    release = creation.offered.release
    size = len(release.archive) + _ROOM
    forge.releases[:] = [replace(release, archive=_archive(creation.offered.files, size))]
    forge.inject(release.file_path, Fault(other_body=falsify(creation.offered.files, size)))

    refused = creation.run()

    assert refused.error.code == "ARCHIVE_ERROR", refused.describe()
    assert {entry.name for entry in creation.target.iterdir()} == {UNFINISHED}
    places = [Path("/tmp"), Path("/var/tmp"), *creation.target.parents[:4]]
    assert not [place for place in places if (place / _ESCAPED).exists()]
    creation.assert_unfinished()
    forge.heal(release.file_path)
    creation.assert_continues()


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param(Fault(cut_after=1_000_000), id="cut-off"),
        pytest.param(Fault(short_body=1_000_000), id="shorter-than-announced"),
        pytest.param(Fault(other_body=b"PK\x03\x04" + b"?" * 9_000_000), id="longer-than-announced"),
        pytest.param(Fault(status=503), id="refused-by-the-server"),
    ],
)
def test_a_download_that_does_not_arrive(creation: Creation, forge: FakeForge, fault: Fault) -> None:
    """Let the download of the release end early, have another size, or not start.

    Creating fails with an error of its own and the folder stays unfinished;
    with a working server, creating again completes it.
    """
    path = creation.offered.release.file_path
    forge.inject(path, fault)

    failed = creation.run()

    assert failed.error.code in {"ARCHIVE_ERROR", "FORGE_UNAVAILABLE"}, failed.describe()
    creation.assert_unfinished()
    forge.heal(path)
    creation.assert_continues()


def test_the_source_cannot_be_reached(creation: Creation, forge: FakeForge) -> None:
    """Plan and create while the release list does not answer, then again when it does.

    There is nothing to judge the game by, so both fail with the code of the
    release source and write nothing.
    """
    path = urlsplit(forge.releases_url).path
    forge.inject(path, Fault(status=500))

    assert creation.plan().error.code == "SPT_RELEASE_UNAVAILABLE"
    assert creation.run().error.code == "SPT_RELEASE_UNAVAILABLE"
    assert not creation.target.exists()

    forge.heal(path)
    assert as_list(creation.player.rpc("list_installable_releases", path=None).data)
    creation.assert_continues()
