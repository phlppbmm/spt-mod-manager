"""The patched game files of SPT 5.0 across changes of SPT and the return to the state at setup.

sptmod does not record the files of the game itself, so neither a change of SPT
nor its undo touches them: the next start brings them in line. The return to the
state at setup puts the originals back, because a returned folder must not hold
files patched for an SPT it may no longer have.
"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from client_folder import (
    ASSEMBLY,
    CLIENT,
    FIRST_SPT,
    LISTED,
    PATCHES,
    SECOND_SPT,
    ClientFolder,
    Release,
    official_launcher,
)
from fixture_types import MakeArchive
from fixtures_spt import BUILD, SptReleaseSource
from game_sequences import Files, managed_files, write_files
from introduction import RefusedError, plan_return, return_to_setup, set_up
from spt_installation import SERIES_4_1, SERIES_5_0, build_installation
from sptmod.core import change, services
from sptmod.core.errors import ModFileWriteError
from sptmod.core.launch import LAUNCH_LOCK_FILE_NAME
from sptmod.core.launch.client_files import BACKUP_SUFFIX, CLIENT_FILES_NOTE_NAME
from sptmod.core.workspace import acquire_lock, release_lock

pytestmark = pytest.mark.timeout(90)

PROFILE = "SPT_Runtime/user/profiles/abc.json"
HASH_FILE = "BepInEx/interop/assembly-hash.txt"


def _patches(work: Path, patched: Release) -> Files:
    """Return the patch files a release ships that makes ``patched`` of the client."""
    source = ClientFolder(work)
    source.install_spt(CLIENT, patched)
    return {name: content for name, content in source.contents().items() if name.startswith(PATCHES)}


@pytest.fixture(name="game")
def fixture_game(tmp_path: Path) -> ClientFolder:
    """A managed SPT 5.0 folder with an untouched client, never started."""
    root = build_installation(tmp_path / "game", SERIES_5_0)
    folder = ClientFolder(root)
    folder.install_client(CLIENT, BUILD)
    write_files(root, _patches(tmp_path / "first", FIRST_SPT))
    set_up(root, adopt=True)
    return folder


@pytest.fixture(name="update")
def fixture_update(
    game: ClientFolder, tmp_path: Path, spt_release_source: SptReleaseSource, make_archive: MakeArchive
) -> Callable[[], None]:
    """Return the update of ``game`` to a 5.0.x that patches the client differently."""

    def _update() -> None:
        version = SERIES_5_0.newer
        members = {**SERIES_5_0.release(version), **_patches(tmp_path / "second", SECOND_SPT)}
        spt_release_source.offer(make_archive(members, "zip"), version=version, client_build=BUILD)
        services.apply_spt_release(game.root, version)

    return _update


def _start(game: ClientFolder) -> bool:
    """Prepare a start, let the game generate its files, and return whether they had to be made anew."""
    game.prepare()
    generated = not (game / HASH_FILE).exists()
    game.write(HASH_FILE, b"hash")
    return generated


# --------------------------------------------------------------------------
# changing SPT
# --------------------------------------------------------------------------


def test_the_next_start_follows_an_spt_update_and_its_undo(game: ClientFolder, update: Callable[[], None]) -> None:
    """Every start plays on the files of the SPT in place, made from the same original.

    BepInEx generates its files anew only when the game files changed.
    """
    assert _start(game)
    assert not _start(game)

    update()
    assert game.files() == FIRST_SPT
    assert _start(game)
    updated = game.files()
    services.revert_spt_update(game.root)
    assert _start(game)

    assert (updated, game.files(), game.backups()) == (SECOND_SPT, FIRST_SPT, CLIENT)


def test_the_official_launcher_and_sptmod_take_turns_across_an_update(
    game: ClientFolder, update: Callable[[], None]
) -> None:
    """Whoever starts the game next finds an original it can work with, and the return works after both."""
    official_launcher(game.root)
    assert game.files() == FIRST_SPT
    game.prepare()
    update()
    official_launcher(game.root)
    assert game.files() == SECOND_SPT
    game.prepare()
    assert (game.files(), game.backups()) == (SECOND_SPT, CLIENT)

    return_to_setup(game.root)

    assert game.files() == CLIENT


# --------------------------------------------------------------------------
# going back to the state at setup
# --------------------------------------------------------------------------


def _managed(game: ClientFolder) -> dict[str, tuple[bytes, bool]]:
    """Return every file but sptmod's own notes and the file list each start deletes."""
    own = (".sptmod-", LISTED)
    return {name: file for name, file in managed_files(game.root).items() if not name.startswith(own)}


def _originals_are_back(game: ClientFolder) -> bool:
    """Whether the untouched client is in place and nothing of the patching is left."""
    names = game.contents()
    return game.files() == CLIENT and not [
        name for name in names if name.endswith(BACKUP_SUFFIX) or name == CLIENT_FILES_NOTE_NAME
    ]


def test_the_return_puts_the_originals_back_when_nothing_else_changed(game: ClientFolder) -> None:
    """The player is told that the game files were the only change; a second return finds nothing."""
    before = _managed(game)
    _start(game)

    notice = return_to_setup(game.root)

    assert _originals_are_back(game)
    assert not (game / HASH_FILE).exists()
    assert _managed(game) == before
    assert notice == (
        "Nothing else has changed since the setup. The original game files are back in place, "
        "so the next start of the game takes several minutes."
    )
    assert return_to_setup(game.root).startswith("Nothing has changed since the setup")


def test_the_return_takes_an_spt_update_and_the_patched_files_back(
    game: ClientFolder, update: Callable[[], None]
) -> None:
    """The folder holds the SPT of the setup and the untouched client, ready for the next start."""
    before = _managed(game)
    update()
    _start(game)

    notice = return_to_setup(game.root)

    assert _originals_are_back(game)
    assert _managed(game) == before
    assert "The original game files are back in place" in notice
    game.prepare()
    assert game.files() == FIRST_SPT


def test_the_return_names_the_game_files_it_cannot_put_back(game: ClientFolder) -> None:
    """A file without its original stays patched and is named; the other one and the profile return."""
    game.prepare()
    (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").unlink()
    game.write(PROFILE, json.dumps({"characters": {}, "played": True}).encode())

    notice = return_to_setup(game.root)

    assert game.files() == Release(FIRST_SPT.assembly, CLIENT.metadata)
    assert f"These game files stay patched, because no original of them is kept: {ASSEMBLY}." in notice
    assert b"played" not in (game / PROFILE).read_bytes()


def test_the_return_says_when_it_cannot_tell_which_files_are_patched(game: ClientFolder) -> None:
    """Everything else goes back, and a start makes the damaged note good, so the return can be repeated."""
    game.prepare()
    game.write(CLIENT_FILES_NOTE_NAME, b"{")
    game.write(PROFILE, b'{"characters": {}, "played": true}')

    notice = return_to_setup(game.root)

    assert "Start the game once, then try again." in notice
    assert b"played" not in (game / PROFILE).read_bytes()
    game.prepare()
    return_to_setup(game.root)
    assert _originals_are_back(game)


def test_a_return_that_fails_keeps_the_patched_files_and_can_be_repeated(
    game: ClientFolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The originals go back last, so a disk that fails before leaves a folder that still starts."""
    game.prepare()
    game.write(PROFILE, b'{"characters": {}, "played": true}')
    patched = game.contents()

    def _full(*_arguments: object, **_options: object) -> None:
        raise ModFileWriteError("the disk is full")

    with monkeypatch.context() as broken:
        broken.setattr(change, "flush", _full)
        with pytest.raises(RefusedError):
            return_to_setup(game.root)
    assert game.files() == FIRST_SPT
    assert (game / PROFILE).read_bytes() == patched[PROFILE]

    return_to_setup(game.root)

    assert _originals_are_back(game)


def test_an_interruption_before_the_originals_are_back_is_completed_by_the_next_return(
    game: ClientFolder, tmp_path: Path
) -> None:
    """When everything recorded is back already, the return still sees to the game files."""
    game.prepare()
    backup = game / f"{ASSEMBLY}{BACKUP_SUFFIX}"
    aside = backup.rename(tmp_path / "aside")
    game.write(PROFILE, b'{"characters": {}, "played": true}')
    return_to_setup(game.root)
    assert game.files().assembly == FIRST_SPT.assembly
    aside.rename(backup)

    return_to_setup(game.root)

    assert _originals_are_back(game)


@pytest.mark.parametrize(
    ("holder", "expected"),
    [
        pytest.param("starting the game", "A launch is already in progress", id="launch"),
        pytest.param("closing the game and its server", "still being closed", id="stop"),
    ],
)
def test_the_return_is_refused_while_a_launch_holds_the_folder(
    game: ClientFolder, holder: str, expected: str
) -> None:
    """A launch may be patching the very files, so nothing at all is touched."""
    game.prepare()
    before = game.contents()
    handle = acquire_lock(game / LAUNCH_LOCK_FILE_NAME, holder, None, 0.0, 0.0)
    try:
        with pytest.raises(RefusedError, match=expected) as refused:
            return_to_setup(game.root)
    finally:
        release_lock(handle)

    assert refused.value.code == "LAUNCH_FAILED"
    after = game.contents()
    assert {name: content for name, content in after.items() if name in before} == before


def test_the_plan_reads_only(game: ClientFolder) -> None:
    """Asking what the return would change leaves the patched files and their note alone."""
    game.prepare()
    before = game.contents()

    assert plan_return(game.root).available

    assert game.contents() == before


def test_the_return_of_an_older_spt_leaves_the_game_files_alone(tmp_path: Path) -> None:
    """SPT 4.1 is patched by its own launcher only: its backups stay and no launch is kept out."""
    root = build_installation(tmp_path / "game", SERIES_4_1)
    target = "EscapeFromTarkov_Data/Managed/Assembly-CSharp.dll"
    note = json.dumps({"client": "", "files": {target: {"original": "0" * 64}}})
    write_files(root, {target: "patched", f"{target}{BACKUP_SUFFIX}": "original", CLIENT_FILES_NOTE_NAME: note})
    set_up(root, adopt=True)
    names = {entry.name for entry in root.iterdir()}
    before = managed_files(root)

    notice = return_to_setup(root)

    assert notice.startswith("Nothing has changed since the setup")
    assert managed_files(root) == before
    assert {entry.name for entry in root.iterdir()} == names
