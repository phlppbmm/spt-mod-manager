"""What a power cut does to the recorded data, and how the player gets out of it.

A power cut can leave any file that was written last empty, also one sptmod
relies on to undo an interrupted operation. An operation is killed at every one
of its steps, then one piece of what it had recorded is emptied. Whatever is
missing, nothing is discarded, no half-finished work passes for the player's
own, and after being told once in plain words the player goes on.
"""

import ctypes
import dataclasses
import errno
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import respx

from after_a_crash import (
    FIRST,
    SETTINGS,
    build_game,
    complete_state,
    disable_neighbour,
    fail_at_the_last_moment,
    lose,
    marker,
    noted,
    settle,
)
from fault_injection import Fault, Operation, Scenario, interrupt_halfway, problems_after_every_step
from fixture_types import ClientFactory, MakeArchive
from game_sequences import (
    MODS,
    PLUGINS,
    PROFILE,
    ForgeShelf,
    GameState,
    capture,
    git,
    managed_files,
    mod_states,
    write_files,
)
from introduction import is_plain
from sptmod.core import services
from sptmod.core.errors import ModFileWriteError, SptmodError
from sptmod.core.models import ModInfo
from sptmod.core.workspace import LOCK_FILE_NAME, game_lock

pytestmark = pytest.mark.timeout(180)

HAND = f"{PLUGINS}/Hand"
BY_HAND = {f"{HAND}/hand.dll": "MZ made by hand", f"{HAND}/notes.txt": "notes of the player"}
HAND_DLL, NOTES = BY_HAND


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that offers a newer release of CoolMod."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive) -> Path:
    """A folder with three mods, and one copied in by hand before the setup."""
    write_files(fake_game_dir, BY_HAND)
    return build_game(fake_game_dir, shelf, make_archive)


@pytest.fixture
def operations(shelf: ForgeShelf, make_archive: MakeArchive) -> dict[str, Operation]:
    """The operations that are interrupted, by name."""
    forced = make_archive({HAND_DLL: "MZ from the Forge"}, "zip")
    plain = make_archive({f"{PLUGINS}/Third/third.dll": "MZ"}, "zip")
    return {
        "disable": lambda root: services.disable_mod(root, "CoolMod"),
        "update": lambda root: shelf.update(root, "CoolMod"),
        "install": lambda root: services.install_from_archive(root, plain, "Third", "1.0.0"),
        "install-over": lambda root: services.install_from_archive(root, forced, "Hand", "1.0.0", force=True),
    }


def _scenario(template: Path, operation: Operation, scratch: Path) -> Scenario:
    """Return ``operation`` on ``template``, followed by disabling another mod."""
    return Scenario(template=template, operation=operation, follow_up=disable_neighbour, scratch=scratch)


def _lose_the_note(root: Path) -> None:
    """Empty the note about the unfinished operation."""
    marker(root).write_bytes(b"")


def _lose_the_new_commit(root: Path) -> None:
    """Empty the newest record of the state after the operation."""
    lose(root, noted(root)["after_commit"])


def _lose_the_new_files(root: Path) -> None:
    """Empty the list of the files there are after the operation."""
    lose(root, f"{noted(root)['after_tree']}^{{tree}}")


def _lose_a_new_folder(root: Path) -> None:
    """Empty the list of the files in one folder the operation changed."""
    note = noted(root)
    before, after = (_folders(root, note[state]) for state in ("before_tree", "after_tree"))
    lose(root, min(after - before))


def _lose_the_old_files(root: Path) -> None:
    """Empty the list of the files there were before the operation."""
    lose(root, f"{noted(root)['before_tree']}^{{tree}}")


def _folders(root: Path, state: str) -> set[str]:
    """Return the records of every folder in ``state``."""
    lines = git(root, "ls-tree", "-r", "-t", state).splitlines()
    return {line.split()[2] for line in lines if line.split()[1] == "tree"}


def _complete_states(scenario: Scenario, folder: Path) -> tuple[GameState, GameState]:
    """Return the old and the new state, each after the next operation."""
    states: list[GameState] = []
    for name in ("old", "new"):
        root = shutil.copytree(scenario.template, folder / name, symlinks=True)
        if name == "new":
            scenario.operation(root)
        scenario.follow_up(root)
        states.append(complete_state(root))
    return states[0], states[1]


@pytest.mark.parametrize(
    "damage", [_lose_the_note, _lose_the_new_commit, _lose_the_new_files, _lose_a_new_folder]
)
@pytest.mark.parametrize("name", ["disable", "update"])
def test_losing_a_record_of_an_interrupted_operation_leaves_the_old_or_the_new_state(
    game: Path, tmp_path: Path, operations: dict[str, Operation], name: str, damage: Callable[[Path], None]
) -> None:
    """Without the record nobody knows what was half done, yet the mods end whole.

    Taking the missing record for no interruption at all would record the
    half-finished folder as settings the player changed. A file only the new
    release ships may stay, or its empty folder, because nothing is known about
    it any more.
    """
    scenario = _scenario(game, operations[name], tmp_path / "scratch")
    old, new = _complete_states(scenario, tmp_path)

    def judge(root: Path, _: int) -> list[str]:
        if not marker(root).exists():
            return []
        damage(root)
        told, problems = settle(root, scenario.follow_up)
        if problems or not told:
            return problems or ["the player was told nothing"]
        state = complete_state(root)
        brought = {path: file for path, file in new.files.items() if path not in old.files}
        extra = {path: file for path, file in state.files.items() if brought.get(path) == file}
        folders = [folder for folder in state.empty_folders if any(path.startswith(f"{folder}/") for path in brought)]
        old_or_more = dataclasses.replace(old, files={**old.files, **extra}, empty_folders=folders)
        return problems + min(state.differences(old_or_more), state.differences(new), key=len)

    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


def _player_files(root: Path) -> set[bytes]:
    """Return which contents the player made by hand are in the folder."""
    contents = {content for content, _ in managed_files(root).values()}
    return contents.intersection(content.encode() for content in BY_HAND.values())


@pytest.mark.parametrize("damage", [_lose_the_note, _lose_the_new_commit, _lose_the_old_files])
def test_losing_a_record_never_costs_a_file_nobody_manages(
    game: Path, tmp_path: Path, operations: dict[str, Operation], damage: Callable[[Path], None]
) -> None:
    """A forced install goes over a mod made by hand, is killed, and a record is lost.

    The files made by hand are part of no mod, only of the records of this one
    operation. Whatever of them is in the folder when the player comes back is
    still in the folder after the recovery.
    """
    scenario = _scenario(game, operations["install-over"], tmp_path / "scratch")
    mods_before = mod_states(game)

    def judge(root: Path, _: int) -> list[str]:
        if not marker(root).exists() or mod_states(root) != mods_before:
            return []
        damage(root)
        present = _player_files(root)
        told, problems = settle(root, scenario.follow_up)
        if problems or not told:
            return problems or ["the player was told nothing"]
        problems += [f"discarded: {content!r}" for content in present - _player_files(root)]
        mods = mod_states(root)
        if mods != {**mods_before, "Neighbour": ("1.0.0", "disabled")}:
            problems.append(f"the mods are {mods}")
        return problems

    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


def test_a_content_that_is_lost_is_named_and_the_rest_comes_back(
    game: Path, tmp_path: Path, operations: dict[str, Operation]
) -> None:
    """One deleted file cannot be restored; the player learns which one.

    The other files of the mod return. Where the file was not deleted yet,
    there is nothing to restore and it stays as it is.
    """
    lost = f"{PLUGINS}/CoolMod/cool.dll"
    scenario = _scenario(game, operations["disable"], tmp_path / "scratch")
    before, mods_before = managed_files(game), mod_states(game)

    def judge(root: Path, _: int) -> list[str]:
        if not marker(root).exists() or mod_states(root) != mods_before:
            return []
        lose(root, f"{noted(root)['before_tree']}:{lost}")
        expected = {path: before[path] for path in FIRST if path != lost or (root / lost).exists()}
        told, problems = settle(root, scenario.follow_up)
        if lost not in expected and lost not in told:
            problems.append(f"not named: {lost} in {told!r}")
        files = managed_files(root)
        if {path: files[path] for path in FIRST if path in files} != expected:
            problems.append(f"the mod has {sorted(path for path in files if 'CoolMod' in path)}")
        return problems

    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


def test_losing_the_commit_an_interrupted_operation_started_from_keeps_the_files(
    game: Path, operations: dict[str, Operation], tmp_path: Path
) -> None:
    """Interrupt a disabling, then lose the newest commit, which it had not replaced yet.

    The note still knows every file from before, also the ones nobody had
    recorded, so all of them come back. A message that the mods are back while
    files are missing would be the worst outcome.
    """
    preset = f"{MODS}/CoolMod/presets/mine.json"
    write_files(game, {preset: "hours of tuning"})
    before = managed_files(game)
    scenario = _scenario(game, operations["disable"], tmp_path / "scratch")
    interrupt_halfway(scenario)
    assert managed_files(game) != before
    lose(game, noted(game)["before_commit"])

    with pytest.raises(ModFileWriteError) as told:
        disable_neighbour(game)

    assert is_plain(str(told.value))
    assert managed_files(game) == before
    assert (game / preset).read_text(encoding="utf-8") == "hours of tuning"


@pytest.mark.parametrize("name", ["disable", "update"])
def test_losing_the_automatic_snapshot_of_an_interrupted_operation_keeps_the_progress(
    game: Path, operations: dict[str, Operation], tmp_path: Path, name: str
) -> None:
    """Play, interrupt an operation, then lose the snapshot it had made first.

    Only older profiles and settings are recorded then. The ones in the folder
    are the newest there are, so they stay in use, and the next operation works.
    """
    setting = "BepInEx/config/plugin.cfg"
    played = {PROFILE: '{"level": 42}', setting: "tuned"}
    write_files(game, played)
    interrupt_halfway(_scenario(game, operations[name], tmp_path / "scratch"))
    lose(game, noted(game)["before_commit"])

    told, problems = settle(game, disable_neighbour)

    assert not problems
    assert is_plain(told)
    assert {file: (game / file).read_text(encoding="utf-8") for file in played} == played


def _lose_nothing(root: Path) -> None:
    """Leave every record as it is."""
    assert marker(root).exists()


@pytest.mark.parametrize("damage", [_lose_nothing, _lose_the_new_commit, _lose_the_note])
def test_files_an_earlier_version_moved_away_come_back(
    game: Path, tmp_path: Path, operations: dict[str, Operation], damage: Callable[[Path], None]
) -> None:
    """The only copy of a file lies inside sptmod's own folder after the crash.

    An earlier version moved files it could not read there and listed them in
    its note. They return to the mod with the list and without it; cleaning up
    first would delete them for good.
    """
    moved = f"{PLUGINS}/CoolMod/runtime.dat"
    interrupt_halfway(_scenario(game, operations["disable"], tmp_path / "scratch"))
    write_files(game / ".git/sptmod/moved", {moved: "the only copy"})
    marker(game).write_text(json.dumps({**noted(game), "moved": [moved]}), encoding="utf-8")
    damage(game)

    told, problems = settle(game, disable_neighbour)

    assert not problems
    assert bool(told) == (damage is not _lose_nothing)
    files = managed_files(game)
    assert files.get(moved) == (b"the only copy", False)
    assert files.keys() >= FIRST.keys()


# --- an operation that was still preparing -------------------------------------


def _recorded(root: Path) -> dict[str, str]:
    """Return the kind of every recorded piece of data by its number."""
    lines = git(root, "cat-file", "--batch-all-objects", "--batch-check").splitlines()
    return {line.split()[0]: line.split()[1] for line in lines}


def _disable_and_enable(root: Path, mod: str) -> None:
    """Take the mod out and back in, which needs everything recorded about it."""
    services.disable_mod(root, mod)
    services.enable_mod(root, mod)


# What follows the operation until every file it had recorded was needed again.
_AFTERWARDS: dict[str, Operation] = {
    "disable": lambda root: services.enable_mod(root, "CoolMod"),
    "update": lambda root: _disable_and_enable(root, "CoolMod"),
    "install": lambda root: _disable_and_enable(root, "Third"),
}


@pytest.mark.parametrize("lost", [("blob",), ("tree",), ("blob", "tree", "commit")], ids=["contents", "lists", "all"])
@pytest.mark.parametrize("name", list(_AFTERWARDS))
def test_an_operation_that_was_still_preparing_can_be_repeated(
    game: Path, tmp_path: Path, operations: dict[str, Operation], name: str, lost: tuple[str, ...]
) -> None:
    """The power fails before any file changed, and what was recorded last is empty.

    Nothing in the game folder shows that. The same operation records the same
    contents again and must not take the empty ones for them: it works at once,
    and disabling and enabling bring back every file, the preset of the player
    included, exactly as without the power cut.
    """
    write_files(game, {f"{PLUGINS}/CoolMod/presets/mine.json": "hours of tuning"})
    mods_before, known = mod_states(game), _recorded(game)
    undisturbed = shutil.copytree(game, tmp_path / "undisturbed", symlinks=True)
    operations[name](undisturbed)
    _AFTERWARDS[name](undisturbed)
    expected = complete_state(undisturbed)

    def judge(root: Path, _: int) -> list[str]:
        if marker(root).exists() or mod_states(root) != mods_before:
            return []
        saved = {*known, *(line.split()[0] for line in git(root, "rev-list", "--objects", "HEAD").splitlines())}
        for number, kind in _recorded(root).items():
            if number not in saved and kind in lost:
                lose(root, number)
        try:
            operations[name](root)
            _AFTERWARDS[name](root)
        except SptmodError as error:
            return [f"repeating is blocked: {error}"]
        return complete_state(root).differences(expected)

    scenario = _scenario(game, operations[name], tmp_path / "scratch")
    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


def test_an_emptied_record_that_cannot_be_cleared_away_stops_the_operation(
    game: Path, operations: dict[str, Operation]
) -> None:
    """Going on would take the empty record for a good one later, so nothing starts.

    The folder holding it is write-protected. The player is told in plain
    words and no file changes; once it is writable the operation works.
    """
    number = git(game, "hash-object", "-w", "--stdin", stdin="left by a power cut").strip()
    lose(game, number)
    folder = game / ".git/objects" / number[:2]
    before = capture(game)
    folder.chmod(0o555)
    try:
        with pytest.raises(ModFileWriteError) as told:
            operations["disable"](game)
        assert is_plain(str(told.value))
        assert not capture(game).differences(before)
    finally:
        folder.chmod(0o755)

    operations["disable"](game)

    assert mod_states(game)["CoolMod"] == ("1.0.0", "disabled")


# --- the newest record of a finished operation --------------------------------


def _lose_the_newest_commit(root: Path) -> None:
    """Empty the record of the last finished operation."""
    lose(root, "HEAD")


def _lose_the_newest_commit_and_its_files(root: Path) -> None:
    """Empty the record of the last finished operation and its list of files."""
    lose(root, "HEAD^{tree}")
    _lose_the_newest_commit(root)


def _lose_the_newest_commit_on_a_disk_without_modes(root: Path) -> None:
    """Empty the newest record in a folder whose disk does not say what may be run, as on Windows."""
    git(root, "config", "core.filemode", "false")
    _lose_the_newest_commit(root)


def _lose_the_reference(root: Path) -> None:
    """Empty the file that names the newest record."""
    (root / ".git" / git(root, "symbolic-ref", "HEAD").strip()).write_bytes(b"")


ENTRIES: dict[str, Operation] = {
    "list": services.list_mods,
    "status": services.status,
    "disable": disable_neighbour,
}


@pytest.mark.parametrize(
    "damage",
    [
        _lose_the_newest_commit,
        _lose_the_newest_commit_and_its_files,
        _lose_the_newest_commit_on_a_disk_without_modes,
        _lose_the_reference,
    ],
)
@pytest.mark.parametrize("entry", list(ENTRIES))
@pytest.mark.parametrize("name", ["disable", "update", "install"])
def test_losing_the_newest_record_locks_nobody_out(
    game: Path, operations: dict[str, Operation], *, name: str, entry: str, damage: Callable[[Path], None]
) -> None:
    """Whatever the player does first, sptmod says what happened once and works again.

    The folder is then completely as before or completely as after the last
    operation. Listing the mods and asking for the state are part of it,
    because the app starts with them.
    """
    old = complete_state(game)
    operations[name](game)
    new = complete_state(game)
    damage(game)

    with pytest.raises(SptmodError) as told:
        ENTRIES[entry](game)

    assert is_plain(str(told.value))
    state = complete_state(game)
    assert min(state.differences(old), state.differences(new), key=len) == []
    ENTRIES[entry](game)
    disabled = mod_states(game)["Neighbour"] == ("1.0.0", "disabled")
    assert disabled == (entry == "disable")


@pytest.mark.parametrize(
    ("edited", "stays"),
    [
        pytest.param([PROFILE, SETTINGS], True, id="profile-and-configs"),
        pytest.param([f"{MODS}/CoolMod/mod.js"], False, id="settings-of-a-mod"),
    ],
)
@pytest.mark.parametrize("entry", list(ENTRIES))
def test_losing_a_finished_snapshot_keeps_what_the_player_changed(
    game: Path, entry: str, edited: list[str], stays: bool
) -> None:
    """The lost record only said what the player had changed, not that sptmod changed anything.

    A profile and the configs keep their new content in their place. The
    settings of a mod may go back with the mod, but the new ones lie next to
    the old ones then, under a name the player is told.
    """
    write_files(game, {path: f"new {path}" for path in edited})
    services.snapshot(game)
    _lose_the_newest_commit(game)

    told, problems = settle(game, ENTRIES[entry])

    assert not problems
    assert told
    files = managed_files(game)
    for path in edited:
        if stays or files[path][0] == f"new {path}".encode():
            assert files[path] == (f"new {path}".encode(), False)
        else:
            assert files[f"{path}.kept"] == (f"new {path}".encode(), False)
            assert f"{path}.kept" in told


def test_losing_the_newest_record_never_costs_a_file_nobody_manages(
    game: Path, operations: dict[str, Operation]
) -> None:
    """A forced install next to files made by hand is taken back with the lost record.

    Only the lost record and the one before it knew those files. Taking the
    install back must not take them for files of the mod.
    """
    operations["install-over"](game)
    _lose_the_newest_commit(game)

    told, problems = settle(game, disable_neighbour)

    assert not problems
    assert told
    assert _player_files(game) == {BY_HAND[NOTES].encode()}


@pytest.mark.skipif(sys.platform != "linux", reason="sees in /proc who waits for the folder")
def test_a_record_another_sptmod_repairs_meanwhile_is_simply_read(game: Path) -> None:
    """Two windows find the newest record lost, and the other one is faster.

    Listing the mods waits its turn. By then everything is in place again, so
    it answers as usual and tells nobody about damage that is gone.
    """
    expected = services.list_mods(game)
    reference = game / ".git" / git(game, "symbolic-ref", "HEAD").strip()
    newest = reference.read_bytes()
    answers: list[list[ModInfo]] = []
    listing = threading.Thread(target=lambda: answers.append(services.list_mods(game)))

    def users_of_the_lock() -> int:
        handles = (os.path.join("/proc/self/fd", name) for name in os.listdir("/proc/self/fd"))
        return sum(os.path.realpath(handle) == str(game / LOCK_FILE_NAME) for handle in handles)

    with game_lock(game, "repairing in the other window"):
        _lose_the_reference(game)
        listing.start()
        while listing.is_alive() and users_of_the_lock() < 2:
            time.sleep(0.01)
        reference.write_bytes(newest)
    listing.join()

    assert answers == [expected]


def _lose_every_commit(root: Path) -> None:
    """Empty every commit there is."""
    for number, kind in _recorded(root).items():
        if kind == "commit":
            lose(root, number)


def _lose_the_commit_and_the_log(root: Path) -> None:
    """Empty the newest commit, where nothing lists the ones before."""
    _lose_the_newest_commit(root)
    (root / ".git/logs/HEAD").unlink()


@pytest.mark.parametrize("damage", [_lose_every_commit, _lose_the_commit_and_the_log])
@pytest.mark.parametrize("entry", list(ENTRIES))
def test_with_nothing_left_to_go_back_to_nothing_is_touched(
    game: Path, entry: str, damage: Callable[[Path], None]
) -> None:
    """Where no earlier state can be found, sptmod says so and changes no file.

    Guessing would mean deleting files nobody could bring back. It answers the
    same when asked again.
    """
    damage(game)
    before = managed_files(game)

    for _ in range(2):
        with pytest.raises(SptmodError) as told:
            ENTRIES[entry](game)
        assert is_plain(str(told.value))

    assert managed_files(game) == before


def test_a_change_that_was_recorded_stays_though_git_reports_a_failure(
    game: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The newest record is in place when git fails, so the files must stay as they are now.

    Putting the old files back would leave a folder that does not fit its
    record. The mod is disabled completely, and the next operation works.
    """
    with monkeypatch.context() as context:
        fail_at_the_last_moment(context, tmp_path / "bin", '"$real" "$@"')
        with pytest.raises(SptmodError):
            services.disable_mod(game, "CoolMod")

    assert mod_states(game)["CoolMod"] == ("1.0.0", "disabled")
    assert not FIRST.keys() & managed_files(game).keys()
    assert settle(game, disable_neighbour) == ("", [])
    assert not complete_state(game).unrecorded


class _FailingDisk:
    """The C library of a system whose disk fails at some flushes.

    ``flushes`` counts them; the ones in ``failing`` report an error.
    """

    def __init__(self, failing: range) -> None:
        """Let the flushes fail whose number, the first being 0, is in ``failing``."""
        self._failing = failing
        self.flushes = 0

    def load(self, name: str | None, **options: bool) -> "_FailingDisk":
        """Take the place of loading the library."""
        del name, options
        return self

    def syncfs(self, handle: int) -> int:
        """Answer like the system call, without flushing anything."""
        del handle
        number, self.flushes = self.flushes, self.flushes + 1
        ctypes.set_errno(errno.EIO)
        return -1 if number in self._failing else 0


@pytest.mark.skipif(sys.platform != "linux", reason="flushes a whole file system, which only Linux does")
@pytest.mark.parametrize("length", [1, 1000], ids=["one-flush", "every-flush-from-there"])
def test_a_disk_that_fails_to_save_leaves_the_old_or_the_new_state(
    game: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    """Each flush of an operation fails in turn, alone or with all that follow.

    A reported success is one, a failure is worded for a player, and once the
    disk works again the folder is completely old or completely new.
    """
    scenario = _scenario(game, lambda root: services.disable_mod(root, "CoolMod"), tmp_path)
    old, new = _complete_states(scenario, tmp_path)
    refused: list[int] = []
    for first in itertools.count():
        root = shutil.copytree(game, tmp_path / f"flush-{first}", symlinks=True)
        disk = _FailingDisk(range(first, first + length))
        with monkeypatch.context() as context:
            context.setattr(ctypes, "CDLL", disk.load)
            try:
                scenario.operation(root)
            except SptmodError as error:
                assert is_plain(str(error))
                refused.append(first)
        assert settle(root, scenario.follow_up) == ("", []), f"flush {first}"
        state = complete_state(root)
        allowed = [old, new] if first in refused else [new]
        assert [] in [state.differences(expected) for expected in allowed], f"flush {first}"
        if disk.flushes <= first:
            break
    assert refused[:1] == [0]


# --- the order in which things reach the disk ---------------------------------


@pytest.fixture
def disk_trace(tmp_path: Path) -> Path:
    """The library that writes down flushes, moves and deletions, freshly built."""
    library = tmp_path / "trace_disk.so"
    source = Path(__file__).parent / "data" / "trace_disk.c"
    subprocess.run(["cc", "-shared", "-fPIC", "-o", library, source, "-ldl"], check=True)
    return library


def _kind(line: str, root: Path) -> str:
    """Name what a line of the trace is about, empty for what does not matter here."""
    what, _, path = line.partition(" ")
    if what == "flush":
        return "flush"
    if path.endswith("sptmod/operation.json"):
        return "note" if what == "move" else "note goes"
    if what == "move" and re.search(r"\.git/(HEAD|refs/heads/\w+)$", path):
        return "record"
    inside = path.startswith(f"{root}{os.sep}") and not path.startswith(f"{root / '.git'}")
    return "files" if inside else ""


@pytest.mark.skipif(
    sys.platform != "linux" or not all(map(shutil.which, ("cc", "sptmod"))),
    reason="needs Linux, a C compiler and sptmod on PATH",
)
@pytest.mark.parametrize("name", ["disable", "install"])
def test_everything_reaches_the_disk_before_what_relies_on_it(
    game: Path, tmp_path: Path, disk_trace: Path, make_archive: MakeArchive, name: str
) -> None:
    """The disk is flushed between every two things that depend on each other.

    The note needs what it names, changing files needs the note, the newest
    record needs the files, and the note may only go when that record is safe.
    Without a flush a power cut can keep the later one and lose the earlier.
    The real program runs, so its git is watched as well.
    """
    request = {"path": str(game), "name": "CoolMod"}
    if name == "install":
        archive = make_archive({f"{PLUGINS}/Third/third.dll": "MZ"}, "zip")
        request = {"path": str(game), "archive": str(archive), "name_override": "Third", "version_override": "1.0.0"}
    call = {"disable": "disable_mod", "install": "install_from_archive"}[name]
    trace = tmp_path / "trace"

    subprocess.run(
        ["sptmod", "rpc", call],
        input=json.dumps(request),
        env={**os.environ, "LD_PRELOAD": str(disk_trace), "TRACE": str(trace)},
        capture_output=True,
        text=True,
        check=True,
    )

    kinds = [_kind(line, game) for line in trace.read_text(encoding="utf-8").splitlines()]
    order = [kind for kind, _ in itertools.groupby(filter(None, kinds))]
    assert order == ["flush", "note", "flush", "files", "flush", "record", "flush", "note goes", "flush"]
