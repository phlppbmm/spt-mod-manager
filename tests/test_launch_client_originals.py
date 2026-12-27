"""Which file counts as the original of a patched game file, as a full table (``core.launch.client_files``).

Four things tell about a file of the right size: what the game's file list says,
whether the note is about the installed client, whether the note names the file,
and whether the patch shows that it is patched. Every combination is brought
about with real starts, once with the file in the place of the game file and
once as the backup, and then prepared or restored.
"""

import ctypes
from itertools import product
from pathlib import Path
from typing import Final, NamedTuple

import pytest

from client_folder import (
    ASSEMBLY,
    BUILD,
    CLIENT,
    FIRST_SPT,
    LARGER_CLIENT,
    LISTED,
    METADATA,
    NEXT_BUILD,
    NEXT_CLIENT,
    PATCHES,
    SECOND_SPT,
    SIZE,
    Change,
    ClientFolder,
    Disk,
    Release,
    make_delta,
    official_launcher,
    patched_by,
)
from sptmod.core.game_dir import detect_layout
from sptmod.core.launch.client_files import BACKUP_SUFFIX, restore_client_files

BACKUP: Final = f"{ASSEMBLY}{BACKUP_SUFFIX}"
JUDGED: Final = CLIENT.assembly
OTHER: Final = NEXT_CLIENT.assembly
RESULT: Final = patched_by(CLIENT, 1)
LATER: Final = patched_by(CLIENT, 2).assembly
STRANGER: Final = patched_by(CLIENT, 3).assembly

# Without a word from the file list, for a file the patch does not show as patched.
COUNTS: Final = {
    ("same", "noted-original"): True,
    ("same", "noted-result"): False,
    ("same", "not-noted"): False,
    ("other", "noted-original"): False,
    ("other", "noted-result"): False,
    ("other", "not-noted"): True,
    ("unknown", "noted-original"): True,
    ("unknown", "noted-result"): False,
    ("unknown", "not-noted"): True,
}


class Case(NamedTuple):
    """One row of the table."""

    listed: str
    client: str
    noted: str
    shown_patched: bool

    def counts(self) -> bool:
        """Whether the file is an original in this row."""
        if self.listed != "nothing":
            return self.listed == "yes"
        return not self.shown_patched and COUNTS[self.client, self.noted]


CASES: Final = [
    Case(listed, client, noted, shown_patched)
    for listed, (client, noted), shown_patched in product(("yes", "no", "nothing"), COUNTS, (False, True))
]
CASE_IDS: Final = ["-".join(map(str, case)) for case in CASES]


def _brought_about(root: Path, case: Case) -> ClientFolder:
    """Start once so that the note says what the row wants, then change client, patch and file list.

    The game file is the noted result afterwards and the backup the noted original.
    """
    game = ClientFolder(root / "game")
    (game / "BepInEx").mkdir(parents=True)
    for name in ("version.dll", "winhttp.dll"):
        game.write(name, b"MZ")
    original = JUDGED if case.noted == "noted-original" else OTHER
    result = JUDGED if case.noted == "noted-result" else RESULT.assembly
    game.install_client(Release(original, CLIENT.metadata), listed=False)
    game.install_spt(Release(original, CLIENT.metadata), Release(result, RESULT.metadata))
    assert game.prepare()

    build = NEXT_BUILD if case.client == "other" else BUILD
    kept = game.files()
    game.install_client(kept, build, listed=False)
    game.install_spt(CLIENT, RESULT, build)
    if case.client == "unknown":
        game.write("EscapeFromTarkov.exe", b"no version")
    delta = make_delta(OTHER[::-1], JUDGED, True) if case.shown_patched else make_delta(JUDGED, LATER, True)
    game.write(f"{PATCHES}/{ASSEMBLY}.delta", delta)
    if case.listed != "nothing":
        game.list_files(Release(JUDGED if case.listed == "yes" else STRANGER, CLIENT.metadata), build)
    return game


@pytest.fixture(name="disk", autouse=True)
def fixture_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the tests independent of what else the machine is writing."""
    monkeypatch.setattr(ctypes, "CDLL", Disk().load)


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
@pytest.mark.parametrize("place", [ASSEMBLY, BACKUP], ids=["game-file", "backup"])
def test_only_an_original_is_patched_and_kept(tmp_path: Path, case: Case, place: str) -> None:
    """Prepare with the file of the row in one place and nothing usable in the other; it is
    patched and kept exactly when it counts as an original. Otherwise a file that is
    patched already stays, and everything else is refused without changing a file."""
    game = _brought_about(tmp_path, case)
    (game / BACKUP).unlink()
    game.write(ASSEMBLY, b"cut off")
    game.write(place, JUDGED)
    if case.counts():
        assert game.prepare()
        assert (game / BACKUP).read_bytes() == JUDGED
        assert len(game.files().assembly) == SIZE
        assert case.shown_patched or game.files().assembly == LATER
    elif case.shown_patched and place == ASSEMBLY:
        assert not game.prepare()
        assert game.files().assembly == JUDGED
        assert not (game / BACKUP).exists()
    else:
        assert ASSEMBLY in game.refusal()


@pytest.mark.parametrize("case", CASES, ids=CASE_IDS)
@pytest.mark.parametrize("current", ["noted-result", "stranger"])
def test_only_the_noted_original_is_put_back(tmp_path: Path, case: Case, current: str) -> None:
    """Restore with the file of the row as the backup; it is put back exactly when it is the
    noted original and counts as one. With an unknown client the game file has to be the
    noted result as well, or an old file could replace one of a newer client. Whatever is
    not put back is returned and stays as it was."""
    game = _brought_about(tmp_path, case)
    game.write(BACKUP, JUDGED)
    if current == "stranger":
        game.write(ASSEMBLY, STRANGER)
    before = game.files().assembly
    fits = case.client == "same" or (case.client == "unknown" and current == "noted-result")
    wanted = case.noted == "noted-original" and case.counts() and fits
    left = restore_client_files(detect_layout(game.root))
    assert (Path(ASSEMBLY) not in left) is wanted
    assert game.files().assembly == (JUDGED if wanted else before)
    assert (game / BACKUP).exists() is not wanted
    assert (Path(METADATA) in left) is (case.client == "other")


@pytest.mark.parametrize("build", [b"no version", b""], ids=["unreadable", "empty"])
def test_a_file_judged_without_a_version_is_not_tied_to_the_client(tmp_path: Path, build: bytes) -> None:
    """Start with a client whose version cannot be read, then with one that can; the note
    still cannot tell which client it was about, so a newer original is accepted."""
    game = _brought_about(tmp_path, Case("nothing", "same", "not-noted", False))
    (game / BACKUP).unlink()
    game.write(ASSEMBLY, JUDGED)
    game.write("EscapeFromTarkov.exe", build)
    assert game.prepare()
    game.install_client(Release(OTHER, CLIENT.metadata), listed=False)
    (game / BACKUP).unlink()
    assert game.prepare()
    assert (game / BACKUP).read_bytes() == OTHER
    assert not (game / LISTED).exists()


@pytest.fixture(name="unlisted")
def fixture_unlisted(tmp_path: Path) -> ClientFolder:
    """An untouched client without a file list, so that nothing proves its files, and the first SPT version."""
    game = ClientFolder(tmp_path / "game")
    (game / "BepInEx").mkdir(parents=True)
    for name in ("version.dll", "winhttp.dll"):
        game.write(name, b"MZ")
    game.install_client(CLIENT, listed=False)
    game.install_spt(CLIENT, FIRST_SPT)
    return game


@pytest.mark.parametrize("other_file", ["patched", "missing"])
def test_a_file_without_backup_is_refused_next_to_one_of_another_spt_version(
    unlisted: ClientFolder, other_file: str
) -> None:
    """Start with the official launcher, lose one backup and update SPT; the other file, or
    only its backup, shows that another version patched this folder, so the file without a
    backup is refused. A new copy with the file list is accepted."""
    official_launcher(unlisted.root)
    (unlisted / BACKUP).unlink()
    if other_file == "missing":
        (unlisted / METADATA).unlink()
    unlisted.install_spt(CLIENT, SECOND_SPT)
    assert ASSEMBLY in unlisted.refusal()
    unlisted.write(ASSEMBLY, CLIENT.assembly)
    unlisted.list_files(CLIENT)
    assert unlisted.prepare()
    assert (unlisted.files(), unlisted.backups()) == (SECOND_SPT, CLIENT)


def _killed_before(name: str) -> Change:
    """The official launcher, killed after it patched every file but ``name``."""

    def change(game: ClientFolder) -> None:
        official_launcher(game.root)
        (game / f"{name}{BACKUP_SUFFIX}").replace(game / name)

    return change


def _killed_after_a_backup(game: ClientFolder) -> None:
    """The official launcher, killed when it had made its first backup."""
    game.write(f"{METADATA}{BACKUP_SUFFIX}", CLIENT.metadata)


def _copied_over_patched_files(game: ClientFolder) -> None:
    """An untouched client copied over a folder of another SPT version that kept one backup."""
    game.install_spt(CLIENT, SECOND_SPT)
    official_launcher(game.root)
    (game / BACKUP).unlink()
    game.install_client(CLIENT, listed=False)
    game.install_spt(CLIENT, FIRST_SPT)


def _copied_over_another_client(game: ClientFolder) -> None:
    """An untouched client copied over a patched one of another version, whose backups are left."""
    game.install_client(LARGER_CLIENT, NEXT_BUILD, listed=False)
    game.install_spt(LARGER_CLIENT, patched_by(LARGER_CLIENT, 3), NEXT_BUILD)
    official_launcher(game.root)
    (game / BACKUP).unlink()
    game.install_client(CLIENT, listed=False)
    game.install_spt(CLIENT, FIRST_SPT)


def _patch_added(game: ClientFolder) -> None:
    """A start with an SPT version that patches one file, then one that patches both."""
    game.install_spt(CLIENT, SECOND_SPT)
    (game / f"{PATCHES}/{ASSEMBLY}.delta").unlink()
    game.prepare()
    game.install_spt(CLIENT, FIRST_SPT)


@pytest.mark.parametrize(
    "change",
    [
        _killed_before(ASSEMBLY),
        _killed_before(METADATA),
        _killed_after_a_backup,
        _copied_over_patched_files,
        _copied_over_another_client,
        _patch_added,
    ],
    ids=[
        "launcher-killed-before-the-assembly",
        "launcher-killed-before-the-metadata",
        "launcher-killed-after-a-backup",
        "client-copied-over-patched-files",
        "client-copied-over-another-one",
        "spt-patches-one-more-file",
    ],
)
def test_an_original_without_backup_is_accepted_in_a_healthy_folder(unlisted: ClientFolder, change: Change) -> None:
    """Bring about the states in which one file is a true original without a backup while the
    other one has a backup or is patched; nothing there comes from another SPT version
    that sptmod does not know about, so the start goes on and keeps the originals."""
    change(unlisted)
    assert unlisted.prepare()
    assert (unlisted.files(), unlisted.backups()) == (FIRST_SPT, CLIENT)
