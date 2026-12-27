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
    LISTED,
    METADATA,
    NEXT_BUILD,
    NEXT_CLIENT,
    PATCHES,
    SIZE,
    ClientFolder,
    Disk,
    Release,
    make_delta,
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
