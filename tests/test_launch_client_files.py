"""Tests for making the game files ready for an SPT 5.0 start (``core.launch.client_files``).

``client_folder`` builds the game folder and stands in for the official
launcher, which players may use in turn with sptmod.
"""

import ctypes
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from itertools import groupby
from pathlib import Path
from typing import Final

import pytest

from client_folder import (
    ASSEMBLY,
    BUILD,
    CLIENT,
    CORE_CONFIG,
    FIRST_SPT,
    HWECHO,
    LARGER_CLIENT,
    LISTED,
    MARKER,
    METADATA,
    NEXT_BUILD,
    NEXT_CLIENT,
    PATCHES,
    REMOVED,
    SECOND_SPT,
    SETTINGS,
    SIZE,
    Change,
    ClientFolder,
    Disk,
    Release,
    delete,
    official_launcher,
    patched_by,
    write,
)
from fault_injection import Fault, Operation, Scenario, problems_after_every_step
from sptmod.core.errors import LaunchError
from sptmod.core.game_dir import GameLayout, detect_layout
from sptmod.core.launch.client_files import (
    BACKUP_SUFFIX,
    CLIENT_FILES_NOTE_NAME,
    CLIENT_FILES_STEP,
    prepare_client_files,
    restore_client_files,
)


@pytest.fixture(name="disk", autouse=True)
def fixture_disk(monkeypatch: pytest.MonkeyPatch) -> Disk:
    """Keep the tests independent of what else the machine is writing."""
    disk = Disk()
    monkeypatch.setattr(ctypes, "CDLL", disk.load)
    return disk


@pytest.fixture(name="game")
def fixture_game(tmp_path: Path) -> ClientFolder:
    """A game folder with SPT 5.0 and an untouched client of the right version."""
    game = ClientFolder(tmp_path / "game")
    (game / "BepInEx").mkdir(parents=True)
    game.install_client(CLIENT)
    game.install_spt(CLIENT, FIRST_SPT)
    for name in ("version.dll", "winhttp.dll", HWECHO, MARKER, *REMOVED):
        game.write(name, name.encode())
    return game


def test_first_start_patches_and_the_next_one_changes_nothing(game: ClientFolder) -> None:
    """Prepare an untouched client twice; the first run patches and keeps the originals,
    the second one leaves every file alone, because patching makes a start slow."""
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)
    before = game.contents()
    places = {name: (game / name).stat().st_ino for name in before}
    assert not game.prepare()
    assert game.contents() == before
    assert {name: (game / name).stat().st_ino for name in before} == places


def test_progress_names_the_files_and_ends_at_the_end(game: ClientFolder) -> None:
    """Collect the progress of a first start; it only grows, reaches 100 and names each
    file, because patching the real files takes long enough to ask what is going on."""
    calls: list[tuple[str, int, str]] = []

    def note(step: str, percent: int, message: str) -> None:
        calls.append((step, percent, message))

    prepare_client_files(detect_layout(game.root), note)
    percents = [percent for _, percent, _ in calls]
    assert percents == sorted(percents)
    assert percents[-1] == 100
    assert {step for step, _, _ in calls} == {CLIENT_FILES_STEP}
    assert all(any(name in message for _, _, message in calls) for name in (ASSEMBLY, METADATA))


def _started(game: ClientFolder) -> None:
    """Start once with sptmod."""
    assert game.prepare()


def _started_officially(game: ClientFolder) -> None:
    """Start once with the official launcher."""
    official_launcher(game.root)


def _update_spt(game: ClientFolder) -> None:
    """Start with one SPT version, then install the next one for the same client."""
    game.prepare()
    game.install_spt(CLIENT, SECOND_SPT)


def _undo_update(game: ClientFolder) -> None:
    """Start with both SPT versions, then go back to the first one."""
    _update_spt(game)
    game.prepare()
    game.install_spt(CLIENT, FIRST_SPT)


def _update_and_start_officially(game: ClientFolder) -> None:
    """Start with sptmod, update SPT, start with the official launcher."""
    _update_spt(game)
    official_launcher(game.root)


def _update_after_an_official_start(game: ClientFolder) -> None:
    """Start only with the official launcher, then update SPT; sptmod has seen nothing of it."""
    official_launcher(game.root)
    game.install_spt(CLIENT, SECOND_SPT)


def _damage_note(content: str) -> Change:
    """Start once, then leave ``content`` in the note."""

    def change(game: ClientFolder) -> None:
        game.prepare()
        (game / CLIENT_FILES_NOTE_NAME).write_text(content, encoding="utf-8")

    return change


def _half_a_file(game: ClientFolder) -> None:
    """Start once, then leave half a game file, as a launcher killed while restoring does."""
    game.prepare()
    game.write(ASSEMBLY, CLIENT.assembly[:100])


def _missing_file(game: ClientFolder) -> None:
    """Start once, then lose a game file."""
    game.prepare()
    (game / ASSEMBLY).unlink()


def _originals_put_back(game: ClientFolder) -> None:
    """Start once, then copy the untouched files over the patched ones."""
    game.prepare()
    game.install_client(CLIENT, listed=False)


def _originals_without_backup(game: ClientFolder) -> None:
    """Start once, then copy the untouched files back and delete the kept ones."""
    _originals_put_back(game)
    game.drop_backups()


def _patched_backup(game: ClientFolder) -> None:
    """Untouched files next to backups that are patched files themselves."""
    (game / LISTED).unlink()
    game.write(f"{ASSEMBLY}{BACKUP_SUFFIX}", FIRST_SPT.assembly)


def _damaged_backup(game: ClientFolder) -> None:
    """Start once, copy the untouched files back and damage a kept one without changing its size."""
    _originals_put_back(game)
    game.write(f"{ASSEMBLY}{BACKUP_SUFFIX}", bytes(SIZE))


def _wrong_original_noted(game: ClientFolder) -> None:
    """Start with a damaged file nothing could recognise, then repair the client with its list."""
    (game / LISTED).unlink()
    game.write(ASSEMBLY, bytes(SIZE))
    game.prepare()
    game.install_client(CLIENT)


@pytest.mark.parametrize(
    ("change", "wanted", "patches"),
    [
        (_started, FIRST_SPT, False),
        (_started_officially, FIRST_SPT, False),
        (_update_spt, SECOND_SPT, True),
        (_undo_update, FIRST_SPT, True),
        (_update_and_start_officially, SECOND_SPT, False),
        (_update_after_an_official_start, SECOND_SPT, True),
        (_damage_note("{"), FIRST_SPT, False),
        (_damage_note("[1]"), FIRST_SPT, False),
        (_half_a_file, FIRST_SPT, True),
        (_missing_file, FIRST_SPT, True),
        (_originals_put_back, FIRST_SPT, True),
        (_originals_without_backup, FIRST_SPT, True),
        (_patched_backup, FIRST_SPT, True),
        (_damaged_backup, FIRST_SPT, True),
        (_wrong_original_noted, FIRST_SPT, True),
    ],
    ids=[
        "started-before",
        "started-officially",
        "spt-updated",
        "spt-update-undone",
        "spt-updated-and-started-officially",
        "started-officially-then-spt-updated",
        "note-cut-off",
        "note-of-another-shape",
        "file-cut-off",
        "file-missing",
        "originals-put-back",
        "originals-put-back-without-backup",
        "backup-is-a-patched-file",
        "backup-damaged",
        "damaged-client-repaired",
    ],
)
def test_every_known_state_ends_patched_with_the_original_kept(
    game: ClientFolder, change: Change, wanted: Release, patches: bool
) -> None:
    """Bring the files into one state a player can reach and prepare; the files are those
    of the installed SPT version, the originals are kept, and only a run that really
    changed a game file says so, because the mod loader is slow after that."""
    change(game)
    assert game.prepare() is patches
    assert (game.files(), game.backups()) == (wanted, CLIENT)
    assert not game.prepare()


@pytest.mark.parametrize("listed", [True, False], ids=["with-file-list", "without-file-list"])
@pytest.mark.parametrize("client", [NEXT_CLIENT, LARGER_CLIENT], ids=["same-size", "other-size"])
def test_an_updated_client_replaces_the_backup(game: ClientFolder, client: Release, listed: bool) -> None:
    """Start, then copy a newer client and its SPT version over the folder; the new files
    are the originals now, even where only the noted hash tells the old backup apart."""
    game.prepare()
    patched = patched_by(client, 3)
    game.install_client(client, NEXT_BUILD, listed=listed)
    game.install_spt(client, patched, NEXT_BUILD)
    assert game.prepare()
    assert (game.files(), game.backups()) == (patched, client)


def test_both_launchers_can_be_used_in_turn(game: ClientFolder) -> None:
    """Start in turn with sptmod and the official launcher over an SPT update; both always
    find the originals and leave the same files, so the player can switch at any time."""
    game.prepare()
    official_launcher(game.root)
    assert not game.prepare()
    game.install_spt(CLIENT, SECOND_SPT)
    game.prepare()
    official_launcher(game.root)
    assert (game.files(), game.backups()) == (SECOND_SPT, CLIENT)
    assert not game.prepare()


def test_patched_files_without_an_original_are_left_alone(game: ClientFolder) -> None:
    """Lose note and originals of a patched folder; the start goes on, the log says each
    time that no original is kept, and the patched file never becomes the backup."""
    game.prepare()
    game.drop_backups()
    (game / CLIENT_FILES_NOTE_NAME).unlink()
    for _ in range(2):
        assert not game.prepare()
        assert game.files() == FIRST_SPT
        assert not (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").exists()
    assert game.log().count(f"No original of {ASSEMBLY} is kept") == 2


def test_an_spt_update_without_an_original_is_refused(game: ClientFolder) -> None:
    """Update SPT when only the patched files are left; the start is refused and asks for
    the original, because the file still has the size the new patch expects."""
    test_patched_files_without_an_original_are_left_alone(game)
    game.install_spt(CLIENT, SECOND_SPT)
    message = game.refusal()
    assert f" does not belong to Escape from Tarkov 1.3.5.1.{BUILD}" in message
    assert "Copy it again" in message
    assert LISTED in message


def test_a_patched_copy_of_a_newer_client_never_becomes_the_original(game: ClientFolder) -> None:
    """Start, then copy a newer client over the folder that is patched already; without
    its originals or file list only the patch tells, and no backup is made of it."""
    game.prepare()
    patched = patched_by(NEXT_CLIENT, 3)
    game.install_client(patched, NEXT_BUILD, listed=False)
    game.install_spt(NEXT_CLIENT, patched, NEXT_BUILD)
    assert not game.prepare()
    assert game.files() == patched
    assert (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").read_bytes() == CLIENT.assembly
    assert f"No original of {ASSEMBLY} is kept" in game.log()


def test_a_repaired_client_is_accepted_with_its_file_list(game: ClientFolder) -> None:
    """Start with a damaged file nothing could recognise and lose its backup; the repaired
    file alone is refused, because the note names another one, and the message names the
    file list, with which it is accepted."""
    (game / LISTED).unlink()
    game.write(ASSEMBLY, bytes(SIZE))
    game.prepare()
    (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").unlink()
    game.write(ASSEMBLY, CLIENT.assembly)
    assert LISTED in game.refusal()
    game.list_files(CLIENT)
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)


def _drop_a_patch(game: ClientFolder) -> None:
    """Start once, then install an SPT version that leaves one of the files alone."""
    game.prepare()
    (game / f"{PATCHES}/{ASSEMBLY}.delta").unlink()


def test_a_file_spt_no_longer_patches_gets_its_original_back(game: ClientFolder) -> None:
    """Update to an SPT version with fewer patches; the file it leaves alone is the original
    again, as the official launcher does it, and later starts change nothing."""
    _drop_a_patch(game)
    assert game.prepare()
    assert game.files() == Release(CLIENT.assembly, FIRST_SPT.metadata)
    assert not game.prepare()
    assert game.files() == Release(CLIENT.assembly, FIRST_SPT.metadata)


@pytest.mark.parametrize("current", [FIRST_SPT.assembly, SECOND_SPT.assembly, None], ids=["noted", "other", "missing"])
def test_a_file_spt_no_longer_patches_is_refused_without_its_original(
    game: ClientFolder, current: bytes | None
) -> None:
    """Update to an SPT version with fewer patches after a backup was lost; a file patched by
    any version would not fit it, so the start is refused, and works with a new copy."""
    _drop_a_patch(game)
    (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").unlink()
    (game / ASSEMBLY).unlink()
    if current:
        game.write(ASSEMBLY, current)
    assert ASSEMBLY in game.refusal()
    game.write(ASSEMBLY, CLIENT.assembly)
    assert not game.prepare()


def test_a_file_of_a_newer_client_that_is_not_patched_stays(game: ClientFolder) -> None:
    """Update the client together with an SPT version that has fewer patches; the new file
    stays, because the kept original belongs to the client before."""
    game.prepare()
    game.install_client(NEXT_CLIENT, NEXT_BUILD, listed=False)
    game.install_spt(NEXT_CLIENT, patched_by(NEXT_CLIENT, 3), NEXT_BUILD)
    (game / f"{PATCHES}/{ASSEMBLY}.delta").unlink()
    assert game.prepare()
    assert game.files() == Release(NEXT_CLIENT.assembly, patched_by(NEXT_CLIENT, 3).metadata)


def test_a_backup_that_is_a_link_to_the_game_file_is_replaced(game: ClientFolder) -> None:
    """Link the backup name to the game file; a real copy takes its place, because the link
    would lead to the patched file afterwards."""
    (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").symlink_to(game / ASSEMBLY)
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)


def test_a_file_that_changes_while_it_is_patched_is_refused(game: ClientFolder) -> None:
    """Change a game file after it was checked, as another launcher would; the start is
    refused and no backup is made of the changed file."""

    def change(step: str, percent: int, message: str) -> None:
        if ASSEMBLY in message:
            assert (step, percent) != ("", 0)
            game.write(ASSEMBLY, FIRST_SPT.assembly)

    with pytest.raises(LaunchError, match="changed while"):
        prepare_client_files(detect_layout(game.root), change)
    assert not (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").exists()


def test_the_noted_original_is_preferred_when_the_client_is_unknown(game: ClientFolder) -> None:
    """Damage a backup and put the original over the game file while no version can be read;
    the file the note names is used, not the damaged one of the same size."""
    _damaged_backup(game)
    game.write("EscapeFromTarkov.exe", b"no version")
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)


def test_a_damaged_backup_is_logged(game: ClientFolder) -> None:
    """Damage a backup of a patched folder; the game can start, and the log says that the
    file cannot be put back any more."""
    game.prepare()
    game.write(f"{ASSEMBLY}{BACKUP_SUFFIX}", bytes(SIZE))
    assert not game.prepare()
    assert f"No original of {ASSEMBLY} is kept" in game.log()


def test_the_file_list_is_remembered_after_it_is_deleted(game: ClientFolder) -> None:
    """Start once, which deletes the file list, then replace a file and lose its backup;
    the noted sum still tells that the file is no original of this client."""
    game.prepare()
    assert not (game / LISTED).exists()
    (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").unlink()
    game.write(ASSEMBLY, NEXT_CLIENT.assembly)
    assert ASSEMBLY in game.refusal()


def _list_of_the_next_client(game: ClientFolder) -> None:
    """The file list of another client."""
    game.list_files(NEXT_CLIENT, NEXT_BUILD)


@pytest.mark.parametrize(
    "change",
    [
        write(LISTED, b'{"Version": null, "Entries": [{"Path": "GameAssembly.dll", "Size": 1}, 7]}'),
        write(LISTED, b"[]"),
        write(LISTED, b'{"Entries": 5}'),
        write(LISTED, b"\xff\xfe{"),
        _list_of_the_next_client,
    ],
    ids=["no-checksum", "no-object", "no-entries", "unreadable", "list-of-another-client"],
)
def test_a_file_list_that_says_nothing_is_ignored(game: ClientFolder, change: Change) -> None:
    """Prepare next to a file list that proves nothing about this client; the size decides
    then, as for the official launcher, because players rarely still have a good list."""
    change(game)
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)


def test_a_client_without_a_readable_version_can_be_started(game: ClientFolder) -> None:
    """Prepare twice when neither side names its version; the files themselves still fit,
    and refusing would lock out a player over missing information."""
    game.write("EscapeFromTarkov.exe", b"no version")
    game.write(CORE_CONFIG, b"{}")
    assert game.prepare()
    assert not game.prepare()
    assert game.backups() == CLIENT


def _missing_patches(game: ClientFolder) -> None:
    """An SPT installation without its patches."""
    shutil.rmtree(game / PATCHES)


def _older_client(game: ClientFolder) -> None:
    """A client of an older version than SPT needs."""
    game.install_client(CLIENT, "46911")


def _second_patch(game: ClientFolder) -> None:
    """Two patch folders for the same files."""
    shutil.copytree(game / PATCHES, game / f"{PATCHES}-2")


def _patch_cut_off(game: ClientFolder) -> None:
    """A patch that turns out to be damaged only while it is applied."""
    delta = game / f"{PATCHES}/{METADATA}.delta"
    game.write(f"{PATCHES}/{METADATA}.delta", delta.read_bytes()[:-5])


def _untouched(game: ClientFolder) -> None:
    """An untouched client, as the folder starts out."""
    assert game.files() == CLIENT


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (delete("version.dll"), "version.dll is missing"),
        (delete("winhttp.dll"), "Antivirus programs"),
        (_older_client, "Escape from Tarkov build 46911 is installed"),
        (delete(METADATA), f"{METADATA} is missing"),
        (write(METADATA, b"short"), f"{METADATA} does not belong"),
        (write(ASSEMBLY, NEXT_CLIENT.assembly), f"{ASSEMBLY} does not belong"),
        (_missing_patches, "Install SPT again"),
        (write(f"{PATCHES}/{METADATA}.delta", b"nothing"), "Install SPT again"),
        (_patch_cut_off, "Install SPT again"),
        (write(f"{PATCHES}/...delta", b""), "outside the game folder"),
        (_second_patch, "Install SPT again"),
    ],
    ids=[
        "loader-missing",
        "doorstop-missing",
        "client-of-another-version",
        "file-missing",
        "file-of-another-size",
        "file-of-another-client",
        "patches-missing",
        "patch-damaged",
        "patch-cut-off",
        "patch-leaves-the-folder",
        "two-patches-for-one-file",
    ],
)
def test_what_does_not_fit_is_refused_before_anything_changes(
    game: ClientFolder, change: Change, message: str
) -> None:
    """Prepare a folder with one thing wrong; the message names it and not one file is
    changed, not even of the parts that fit, because half a client cannot be started."""
    change(game)
    assert message in game.refusal()


def test_a_client_of_another_version_is_told_what_is_needed(game: ClientFolder) -> None:
    """Prepare with an older client; the message names both versions, so the player knows
    which one to change."""
    game.install_client(CLIENT, "46911")
    message = game.refusal()
    assert "46911" in message
    assert BUILD in message


def test_too_little_free_space_is_refused_beforehand(game: ClientFolder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave one byte less than backups and results take; the start is refused before the
    first file is written, and with that byte it works."""
    usage = shutil.disk_usage(game.root)
    room = sum(map(len, (*CLIENT, *FIRST_SPT))) - 1

    def disk_usage(path: Path) -> object:
        assert path == game.root
        return usage._replace(free=room)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    assert "free space" in game.refusal()
    room += 1
    assert game.prepare()


def test_a_folder_that_cannot_be_written_is_refused(game: ClientFolder) -> None:
    """Take away the right to write into the folder of one file; the message says so and
    the other file, which could be written, stays as it was."""
    folder = (game / METADATA).parent
    folder.chmod(0o500)
    try:
        assert "cannot be prepared" in game.refusal()
    finally:
        folder.chmod(0o700)


@pytest.mark.skipif(sys.platform != "linux", reason="flushes a whole file system, which only Linux does")
def test_a_disk_that_cannot_save_keeps_the_original_files(game: ClientFolder, disk: Disk) -> None:
    """Let the flush fail after the backups were made; the start is refused with the game
    files still untouched, and works once the disk does."""
    disk.works = False
    with pytest.raises(LaunchError, match="cannot be prepared"):
        game.prepare()
    assert game.files() == CLIENT
    disk.works = True
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)


@pytest.mark.parametrize("operation", [prepare_client_files, restore_client_files], ids=["prepare", "restore"])
def test_a_marker_that_cannot_be_deleted_stops_before_a_game_file_changes(
    game: ClientFolder, operation: Callable[[GameLayout], object]
) -> None:
    """Protect the folder of BepInEx's marker; neither patching nor restoring touches a game
    file then, because BepInEx would run the changed game with files made for the old one."""
    if operation is restore_client_files:
        game.prepare()
        game.write(MARKER, b"ready")
    before = game.files()
    folder = (game / MARKER).parent
    folder.chmod(0o500)
    try:
        with pytest.raises(LaunchError, match="assembly-hash"):
            operation(detect_layout(game.root))
    finally:
        folder.chmod(0o700)
    assert game.files() == before


def test_the_marker_goes_only_when_a_game_file_changes(game: ClientFolder) -> None:
    """Prepare twice, restore twice; BepInEx's marker goes with each change and stays
    otherwise, because without it the next start takes minutes."""
    for operation in (prepare_client_files, restore_client_files):
        game.write(MARKER, b"ready")
        operation(detect_layout(game.root))
        assert not (game / MARKER).exists()
        game.write(MARKER, b"ready")
        operation(detect_layout(game.root))
        assert (game / MARKER).exists()


def test_read_only_files_are_patched(game: ClientFolder) -> None:
    """Prepare write-protected files, as copied from a disc or a store; they are patched,
    and the official launcher can still write the backup."""
    for name in (ASSEMBLY, METADATA):
        (game / name).chmod(0o400)
    assert game.prepare()
    assert game.files() == FIRST_SPT
    assert os.access(game / f"{ASSEMBLY}{BACKUP_SUFFIX}", os.W_OK)


@pytest.mark.parametrize("link", [os.link, os.symlink], ids=["hard-link", "symbolic-link"])
def test_a_file_shared_with_another_installation_stays_there(
    game: ClientFolder, tmp_path: Path, link: Callable[[Path, Path], None]
) -> None:
    """Share a game file with another installation; only this folder gets the patched file,
    the other installation and later writes to the backup do not touch each other."""
    other = tmp_path / ASSEMBLY
    other.write_bytes(CLIENT.assembly)
    (game / ASSEMBLY).unlink()
    link(other, game / ASSEMBLY)
    assert game.prepare()
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)
    (game / f"{ASSEMBLY}{BACKUP_SUFFIX}").write_bytes(b"")
    assert other.read_bytes() == CLIENT.assembly


def test_a_linked_folder_of_another_installation_is_refused(game: ClientFolder, tmp_path: Path) -> None:
    """Replace the data folder by a link into another installation; patching would change
    that one, so the start is refused and says where the file would be."""
    (game / "EscapeFromTarkov_Data").rename(tmp_path / "other")
    (game / "EscapeFromTarkov_Data").symlink_to(tmp_path / "other")
    assert "outside the game folder" in game.refusal()


def test_names_in_another_casing_are_the_same_file(game: ClientFolder) -> None:
    """Spell folder and file names differently from the patch; the files that are there are
    patched and none appears beside them, because the game sees only one of the two."""
    (game / "EscapeFromTarkov_Data/il2cpp_data").rename(game / "EscapeFromTarkov_Data/IL2CPP_Data")
    (game / ASSEMBLY).rename(game / "gameassembly.dll")
    (game / "version.dll").rename(game / "Version.dll")
    assert game.prepare()
    assert (game / "gameassembly.dll").read_bytes() == FIRST_SPT.assembly
    assert not (game / ASSEMBLY).exists()
    assert not (game / "EscapeFromTarkov_Data/il2cpp_data").exists()


def test_clean_up_removes_exactly_what_the_official_launcher_removes(game: ClientFolder, tmp_path: Path) -> None:
    """Prepare next to files of the same names elsewhere and a linked log folder; only the
    entries of the game folder itself go, never what a link leads to."""
    game.write("BepInEx/Logs/mod.log", b"kept")
    shutil.rmtree(game / "Logs")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/precious.log").write_bytes(b"kept")
    (game / "Logs").symlink_to(tmp_path / "logs")
    game.prepare()
    gone = {*(name.split("/", maxsplit=1)[0] for name in REMOVED), LISTED, HWECHO}
    assert not [name for name in gone if os.path.lexists(game / name)]
    assert (tmp_path / "logs/precious.log").exists()
    assert (game / "BepInEx/Logs/mod.log").exists()


def test_clean_up_leaves_what_the_player_excluded(game: ClientFolder) -> None:
    """Exclude some names in the launcher settings; they stay, except the one file the
    official launcher never lets a player keep."""
    excluded = ["Logs", LISTED, "hwecho.dll", HWECHO]
    game.write(SETTINGS, json.dumps({"ExcludeFromCleanup": excluded}).encode())
    game.prepare()
    assert (game / "Logs").is_dir()
    assert (game / LISTED).exists()
    assert not (game / "BattlEye").exists()
    assert not (game / HWECHO).exists()


@pytest.mark.parametrize("content", [b"{", b'{"ExcludeFromCleanup": 5}'], ids=["cut-off", "no-list"])
def test_clean_up_keeps_everything_when_the_exclusions_are_unreadable(game: ClientFolder, content: bytes) -> None:
    """Damage the launcher settings; nothing that could be excluded is deleted, because a
    deleted file does not come back, and the start goes on."""
    game.write(SETTINGS, content)
    assert game.prepare()
    assert all((game / name).exists() for name in REMOVED)
    assert not (game / HWECHO).exists()


def test_a_file_that_cannot_be_cleaned_up_does_not_stop_the_start(game: ClientFolder) -> None:
    """Protect the log folder; the start goes on with a line in the log, because the game
    runs with these files as well."""
    folder = game / "Logs/log_1"
    folder.chmod(0o500)
    try:
        assert game.prepare()
    finally:
        folder.chmod(0o700)
    assert "Logs cannot be deleted" in game.log()
    assert not (game / "Uninstall.exe").exists()


def test_the_start_fails_when_hwecho_cannot_be_deleted(game: ClientFolder) -> None:
    """Protect the folder of hwecho.dll; the start fails and names the file, because the
    game does not work with it."""
    folder = (game / HWECHO).parent
    folder.chmod(0o500)
    try:
        with pytest.raises(LaunchError, match=r"hwecho\.dll cannot be deleted"):
            game.prepare()
    finally:
        folder.chmod(0o700)


def test_restore_puts_the_originals_back(game: ClientFolder) -> None:
    """Restore a patched folder; the files are the originals and neither backup nor note is
    left, a second restore finds nothing to do, and the next start patches again."""
    game.prepare()
    assert not restore_client_files(detect_layout(game.root))
    assert game.files() == CLIENT
    assert not [name for name in game.contents() if name.endswith(BACKUP_SUFFIX) or name.startswith(".sptmod")]
    assert not restore_client_files(detect_layout(game.root))
    assert game.prepare()


_lose_backup: Final = delete(f"{ASSEMBLY}{BACKUP_SUFFIX}")


def _forget_original(game: ClientFolder) -> None:
    """Start with a patched file of which no original was ever kept."""
    _lose_backup(game)
    (game / CLIENT_FILES_NOTE_NAME).unlink()
    game.prepare()


@pytest.mark.parametrize(
    "change",
    [_lose_backup, _forget_original, write(f"{ASSEMBLY}{BACKUP_SUFFIX}", bytes(SIZE))],
    ids=["backup-lost", "never-kept", "backup-damaged"],
)
def test_restore_names_what_it_cannot_put_back(game: ClientFolder, change: Change) -> None:
    """Restore without a usable original of one file; the other one is put back, this one
    stays and is returned each time, and it is still known as patched."""
    game.prepare()
    change(game)
    for _ in range(2):
        assert restore_client_files(detect_layout(game.root)) == (Path(ASSEMBLY),)
        assert game.files() == Release(FIRST_SPT.assembly, CLIENT.metadata)
    game.install_spt(CLIENT, SECOND_SPT)
    assert ASSEMBLY in game.refusal()


def test_restore_accepts_an_original_that_is_already_back(game: ClientFolder) -> None:
    """Copy the original over a patched file and lose the backup; there is nothing left to
    put back, so nothing is reported."""
    game.prepare()
    _lose_backup(game)
    game.write(ASSEMBLY, CLIENT.assembly)
    assert not restore_client_files(detect_layout(game.root))
    assert game.files() == CLIENT


def test_restore_never_puts_an_old_client_over_a_new_one(game: ClientFolder) -> None:
    """Install a newer client, then restore before any start; its files stay and are
    returned, because the kept originals belong to the client before."""
    game.prepare()
    game.install_client(NEXT_CLIENT, NEXT_BUILD)
    assert restore_client_files(detect_layout(game.root)) == (Path(METADATA), Path(ASSEMBLY))
    assert game.files() == NEXT_CLIENT


def test_restore_says_when_the_note_is_damaged(game: ClientFolder) -> None:
    """Damage the note; restoring is refused with a message instead of silently leaving
    patched files in the folder."""
    _damage_note("{")(game)
    with pytest.raises(LaunchError, match="cannot tell"):
        restore_client_files(detect_layout(game.root))


def test_restore_names_a_damaged_patch(game: ClientFolder) -> None:
    """Damage a patch before restoring a client without a file list; the patch would tell whether a
    kept original is one, so nothing is put back and the message says what to do."""
    (game / LISTED).unlink()
    game.prepare()
    write(f"{PATCHES}/{METADATA}.delta", b"nothing")(game)
    with pytest.raises(LaunchError, match="Install SPT again"):
        restore_client_files(detect_layout(game.root))
    assert (game.files(), game.backups()) == (FIRST_SPT, CLIENT)


def test_restore_reports_a_folder_that_cannot_be_written(game: ClientFolder) -> None:
    """Protect the folder of one file; the message says that not everything was put back,
    and once the folder is open again the next restore completes it."""
    game.prepare()
    folder = (game / METADATA).parent
    folder.chmod(0o500)
    try:
        with pytest.raises(LaunchError, match="Not all original game files can be put back"):
            restore_client_files(detect_layout(game.root))
    finally:
        folder.chmod(0o700)
    assert not restore_client_files(detect_layout(game.root))
    assert game.files() == CLIENT


def _prepare_at(root: Path) -> None:
    """Prepare the folder at ``root``."""
    ClientFolder(root).prepare()


def _restore_at(root: Path) -> None:
    """Restore the folder at ``root``."""
    restore_client_files(detect_layout(root))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("fault", list(Fault))
@pytest.mark.parametrize(
    ("before", "operation", "wanted"),
    [
        (_untouched, _prepare_at, FIRST_SPT),
        (_update_spt, _prepare_at, SECOND_SPT),
        (_started, _restore_at, FIRST_SPT),
    ],
    ids=["first-start", "spt-updated", "restore"],
)
def test_disturbed_at_any_step_the_next_start_completes_it(
    game: ClientFolder, tmp_path: Path, before: Change, operation: Operation, wanted: Release, fault: Fault
) -> None:
    """Kill the operation, refuse a step or fill the disk at every single step; each file is
    whole at that moment, its original is always there, no changed file lies next to the
    marker that BepInEx is ready for it, and the next start ends with patched files, kept
    originals and nothing left over."""
    before(game)
    game.write(MARKER, b"ready")
    at_first = game.files()
    allowed = {CLIENT.assembly, FIRST_SPT.assembly, SECOND_SPT.assembly}

    def judge(root: Path, ended: int) -> list[str]:
        folder = ClientFolder(root)
        found = [] if folder.files().assembly in allowed else ["the game file is not whole"]
        backup = root / f"{ASSEMBLY}{BACKUP_SUFFIX}"
        if CLIENT.assembly not in {folder.files().assembly, backup.read_bytes() if backup.exists() else b""}:
            found.append("the original is lost")
        if folder.files() != at_first and (root / MARKER).exists():
            found.append("BepInEx would not notice the change")
        try:
            folder.prepare()
        except LaunchError as error:
            return [*found, f"the next start is refused after {ended}: {error}"]
        if (folder.files(), folder.backups()) != (wanted, CLIENT):
            found.append("the next start did not complete it")
        return found + [f"{name} is left" for name in folder.contents() if ".hdiff-" in name]

    scenario = Scenario(template=game.root, operation=operation, follow_up=_prepare_at, scratch=tmp_path / "scratch")
    assert problems_after_every_step(scenario, fault, judge) == []


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("cc"), reason="needs Linux and a C compiler")
@pytest.mark.parametrize("before", [_untouched, _originals_without_backup], ids=["first-start", "note-already-right"])
def test_the_backups_reach_the_disk_before_an_original_is_replaced(
    game: ClientFolder, tmp_path: Path, before: Change
) -> None:
    """Write down every move, deletion and flush of a run that makes backups; the disk is
    flushed after the backups and before the first game file, because a power cut could
    otherwise keep the patched file and lose the only original."""
    before(game)
    game.list_files(CLIENT)
    game.write(MARKER, b"ready")
    library, trace = tmp_path / "trace_disk.so", tmp_path / "trace"
    source = Path(__file__).parent / "data" / "trace_disk.c"
    subprocess.run(["cc", "-shared", "-fPIC", "-o", library, source, "-ldl"], check=True)
    code = (
        "import sys; from pathlib import Path; from sptmod.core.game_dir import detect_layout; "
        "from sptmod.core.launch.client_files import prepare_client_files; "
        "prepare_client_files(detect_layout(Path(sys.argv[1])))"
    )
    environment = {**os.environ, "LD_PRELOAD": str(library), "TRACE": str(trace)}
    subprocess.run([sys.executable, "-c", code, game.root], env=environment, check=True)

    kinds = {
        BACKUP_SUFFIX: "backup",
        CLIENT_FILES_NOTE_NAME: "note",
        MARKER: "marker goes",
        ASSEMBLY: "file",
        METADATA: "file",
        LISTED: "list goes",
    }
    lines = [line for line in trace.read_text(encoding="utf-8").splitlines() if not line.endswith((".new", ".tmp"))]
    named = [next((kind for end, kind in kinds.items() if line.endswith(end)), line.split()[0]) for line in lines]
    order = [kind for kind, _ in groupby(kind for kind in named if kind in ("flush", *kinds.values()))]
    assert order == ["backup", "note", "flush", "marker goes", "flush", "file", "list goes"]


def test_an_interrupt_leaves_the_client_as_it_was(game: ClientFolder) -> None:
    """Press Ctrl+C while the second file is about to be patched; the interrupt goes through, both
    files are untouched and no unfinished file is left."""
    before = game.contents()

    def interrupt(step: str, percent: int, message: str) -> None:
        if ASSEMBLY in message:
            raise KeyboardInterrupt(step, percent)

    with pytest.raises(KeyboardInterrupt):
        prepare_client_files(detect_layout(game.root), interrupt)
    assert game.contents() == before
