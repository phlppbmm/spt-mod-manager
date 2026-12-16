"""Files that appear between a crash and the recovery are never lost.

An operation is killed at every one of its steps. Then somebody -- the player,
the game, another program -- writes files where the operation had deleted some,
and the player goes on in sptmod. What was written is still in the folder
afterwards, the mods are completely old or new, and the player is told once.
"""

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import respx

from after_a_crash import (
    COOL_DLL,
    DROPPED,
    FIRST,
    LOOSE,
    NEW_PROFILE,
    SETTINGS,
    build_game,
    complete_state,
    disable_neighbour,
    fail_at_the_last_moment,
    is_kept,
    settle,
)
from fault_injection import Fault, Operation, Scenario, interrupt_halfway, problems_after_every_step
from fixture_types import ClientFactory, MakeArchive
from game_sequences import PLUGINS, PROFILE, ForgeShelf, git, managed_files, mod_states, write_files
from introduction import is_plain
from sptmod.core import services
from sptmod.core.errors import ModFileWriteError

pytestmark = pytest.mark.timeout(180)

WRITTEN = "written after the crash"

type Place = Callable[[Path], None]


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that offers a newer release of CoolMod."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive) -> Path:
    """A folder with three mods, settings and a second profile, everything secured."""
    return build_game(fake_game_dir, shelf, make_archive)


@pytest.fixture
def operations(shelf: ForgeShelf) -> dict[str, Operation]:
    """The operations that delete files, by name."""
    return {
        "disable": lambda root: services.disable_mod(root, "CoolMod"),
        "update": lambda root: shelf.update(root, "CoolMod"),
        "return": services.restore_setup,
        "loose": lambda root: services.disable_mod(root, "Loose"),
    }


DELETED = {
    "disable": [*FIRST],
    "update": [DROPPED],
    "return": [SETTINGS, LOOSE, COOL_DLL],
    "loose": [LOOSE],
}


def _a_file(target: Path) -> None:
    """Write a file of other content."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(WRITTEN, encoding="utf-8")


def _a_folder(target: Path) -> None:
    """Put a folder with a file in it where the deleted file was."""
    _a_file(target / "inner.dll")


def _a_link(target: Path) -> None:
    """Put a link to this very file where the deleted file was."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(__file__)


def _scenario(template: Path, operation: Operation, scratch: Path) -> Scenario:
    """Return ``operation`` on ``template``, followed by disabling another mod."""
    return Scenario(template=template, operation=operation, follow_up=disable_neighbour, scratch=scratch)


@pytest.mark.parametrize(
    ("name", "place"),
    [
        pytest.param("disable", _a_file, id="disable"),
        pytest.param("update", _a_file, id="update"),
        pytest.param("return", _a_file, id="return-to-setup"),
        pytest.param("loose", _a_file, id="loose-plugin"),
        pytest.param("disable", _a_link, id="link-in-the-way"),
        pytest.param("loose", _a_folder, id="folder-in-the-way-of-a-loose-plugin"),
    ],
)
def test_what_was_written_after_a_crash_is_kept(
    game: Path, tmp_path: Path, operations: dict[str, Operation], name: str, place: Place
) -> None:
    """Killed at any step, the operation costs nothing that was written since.

    Every file the operation had deleted by then is replaced by another one.
    If the operation was complete, that is simply a new file. Otherwise the old
    state comes back, the new content lies next to it under a name the player
    is told, and only the first attempt after the crash is refused.
    """
    settled = shutil.copytree(game, tmp_path / "settled", symlinks=True)
    disable_neighbour(settled)
    old, mods_before = complete_state(settled), mod_states(game)

    def judge(root: Path, _: int) -> list[str]:
        gone = [path for path in DELETED[name] if not os.path.lexists(root / path)]
        for path in gone:
            place(root / path)
        if mod_states(root) != mods_before:
            return []
        told, problems = settle(root, disable_neighbour)
        if bool(told) != bool(gone):
            problems.append(f"told {told!r} with {gone} written")
        for path in gone:
            kept = root / f"{path}.kept"
            if Path(path).name + ".kept" not in told:
                problems.append(f"not named: {path}.kept in {told!r}")
            if not _is_what_was_placed(kept, place):
                problems.append(f"lost: what was written to {path}")
        return problems + complete_state(root).differences(old)

    scenario = _scenario(game, operations[name], tmp_path / "scratch")
    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


def _is_what_was_placed(kept: Path, place: Place) -> bool:
    """Return whether ``kept`` is what ``place`` had put there."""
    if place is _a_link:
        return kept.is_symlink()
    file = kept / "inner.dll" if place is _a_folder else kept
    return file.is_file() and file.read_text(encoding="utf-8") == WRITTEN


def test_a_file_changed_before_it_was_deleted_is_kept_too(
    game: Path, tmp_path: Path, operations: dict[str, Operation]
) -> None:
    """Halfway through, files still there and files already gone are treated alike.

    All files of the mod get another content after the crash. The mod comes
    back as it was, and each new content lies next to its old file.
    """
    before = managed_files(game)
    interrupt_halfway(_scenario(game, operations["disable"], tmp_path / "scratch"))
    write_files(game, {path: f"new {path}" for path in FIRST})

    told, problems = settle(game, disable_neighbour)

    after = managed_files(game)
    assert not problems
    assert {path for path in FIRST if Path(path).name + ".kept" not in told} == set()
    assert {path: after[path] for path in FIRST} == {path: before[path] for path in FIRST}
    assert {path: after.get(f"{path}.kept") for path in FIRST} == {
        path: (f"new {path}".encode(), False) for path in FIRST
    }


def test_a_file_written_while_an_operation_fails_is_kept(
    game: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operation fails at its end and undoes itself, without any crash.

    A file was written in the meantime where one had been deleted. The same
    holds as after a crash: the mod is back, the new file lies next to the old
    one, the player is told, and the next operation works.
    """
    before = complete_state(game)
    with monkeypatch.context() as context:
        fail_at_the_last_moment(context, tmp_path / "bin", f"printf '{WRITTEN}' > '{game / LOOSE}'")
        with pytest.raises(ModFileWriteError) as told:
            services.disable_mod(game, "Loose")

    assert is_plain(str(told.value))
    assert f"{LOOSE}.kept" in str(told.value)
    assert (game / f"{LOOSE}.kept").read_text(encoding="utf-8") == WRITTEN
    assert not complete_state(game).differences(before)
    services.disable_mod(game, "Loose")
    assert mod_states(game)["Loose"] == ("1.0.0", "disabled")


def test_a_profile_written_after_a_crash_stays_in_its_place(
    game: Path, tmp_path: Path, operations: dict[str, Operation]
) -> None:
    """The return deletes a profile, is killed, and the game saves that profile anew.

    Progress of the player is newer than anything recorded, so it keeps its
    name, nothing is put aside, and there is nothing to tell.
    """
    mods_before = mod_states(game)

    def judge(root: Path, _: int) -> list[str]:
        if (root / NEW_PROFILE).exists():
            return []
        write_files(root, {NEW_PROFILE: WRITTEN})
        told, problems = settle(root, disable_neighbour) if mod_states(root) == mods_before else ("", [])
        files = managed_files(root)
        if files[NEW_PROFILE][0] != WRITTEN.encode() or any(is_kept(path) for path in files):
            problems.append("the progress is not in its place")
        return [*problems, *([told] if told else [])]

    scenario = _scenario(game, operations["return"], tmp_path / "scratch")
    assert problems_after_every_step(scenario, Fault.KILLED, judge) == []


@pytest.mark.parametrize(
    "kept",
    [
        pytest.param(f"{LOOSE}.kept", id="loose-plugin"),
        pytest.param(f"{LOOSE}.kept2", id="second-of-its-name"),
        pytest.param(f"{LOOSE}.kept/inner.dll", id="in-a-folder-put-aside"),
        pytest.param(f"{PLUGINS}/Gone/gone.dll.kept", id="in-the-folder-of-no-mod"),
        pytest.param(f"{SETTINGS}.kept", id="settings"),
        pytest.param("SPT/SPT_Data/configs/core.json.kept", id="game-file"),
    ],
)
def test_a_file_put_aside_is_nobodys_business_afterwards(
    game: Path, make_archive: MakeArchive, kept: str
) -> None:
    """It neither blocks a later operation nor is it recorded or reported.

    Otherwise the player would be told about files in the way, or find sptmod's
    own copies in the history, after every recovery.
    """
    write_files(game, {kept: WRITTEN, PROFILE: '{"raids": 2}'})

    report = services.status(game)
    services.snapshot(game)
    services.disable_mod(game, "Neighbour")
    services.install_from_archive(
        game, make_archive({f"{PLUGINS}/Later/later.dll": "MZ"}, "zip"), "Later", "1.0.0"
    )
    services.enable_mod(game, "Neighbour")

    assert ".kept" not in repr(report)
    assert ".kept" not in git(game, "log", "--all", "--name-only", "--format=")
    assert (game / kept).read_text(encoding="utf-8") == WRITTEN
