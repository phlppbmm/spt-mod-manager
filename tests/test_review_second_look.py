"""Shared files, leftovers and interruptions where two of them meet.

The first round of these situations is in ``test_review_sequences``. Here are
the ones behind them: what a rule for one mod does to the other, what an older
version of sptmod did without leaving a trace, and a folder or a note that
cannot be read while an interrupted operation is settled.

Guards that already held: installing over an identical file still needs force,
and a setting that moves to a place for settings is carried along (in
``test_review_sequences``).
"""

import json
import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

import py7zr
import pytest
import respx

from conftest import clean_repo_at
from fault_injection import Fault, Scenario, interrupt_halfway, problems_at_every_step
from fixture_types import ClientFactory
from game_sequences import (
    MODS,
    PLUGINS,
    Files,
    ForgeShelf,
    capture,
    files_below,
    git,
    legacy_take_out,
    managed_files,
    mod_states,
    package_json,
    through_services,
    write_files,
)
from sptmod.core import services
from sptmod.core.errors import ConflictError, DirtyTreeError, GitError, ModFileWriteError

CODE = f"{MODS}/CoolMod/mod.js"
LIBRARY = f"{PLUGINS}/CoolMod/cool.dll"
SHARED = f"{PLUGINS}/Shared/common.dll"
SHARED_SETTINGS = f"{MODS}/Shared/config/shared.json"
EDITED = '{"by": "the player"}'
FIRST: Files = {
    CODE: "code of 1.0.0",
    f"{MODS}/CoolMod/a/one.txt": "one",
    f"{MODS}/CoolMod/b.txt": "b",
    LIBRARY: "the same library",
}
SECOND: Files = {**FIRST, CODE: "code of 2.0.0", LIBRARY: "a newer library"}
NOTE = ".git/sptmod/operation.json"


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that recommends whatever release a test published last."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def game(fake_game_dir: Path, shelf: ForgeShelf) -> Path:
    """A game folder in which one unrelated mod, Neighbour, is installed."""
    clean_repo_at(fake_game_dir)
    shelf.install(fake_game_dir, "Neighbour", "1.0.0", {f"{MODS}/Neighbour/mod.js": "neighbour"})
    return fake_game_dir


def _without(files: Mapping[str, tuple[bytes, bool]], name: str) -> dict[str, tuple[bytes, bool]]:
    """Return ``files`` without the ones in a folder called ``name``."""
    return {path: entry for path, entry in files.items() if f"/{name}/" not in path}


# --- identical files of two mods ----------------------------------------------


def _share_a_library(root: Path, forge: ForgeShelf) -> None:
    """Install Below and, forced over it, Above with the same bytes in one file."""
    forge.install(root, "Below", "1.0.0", {f"{MODS}/Below/mod.js": "1", SHARED: "the same library"})
    forge.install(root, "Above", "1.0.0", {f"{MODS}/Above/mod.js": "1", SHARED: "the same library"}, force=True)


def test_the_mod_below_is_disabled_and_enabled_around_an_identical_file(game: Path, shelf: ForgeShelf) -> None:
    """Pausing the first mod costs the second one nothing, and it comes back whole.

    On its return the library is there already, with exactly the bytes it
    ships, so there is nothing to decide and nothing to refuse.
    """
    untouched = managed_files(game)
    _share_a_library(game, shelf)
    both = capture(game)

    services.disable_mod(game, "Below")
    assert managed_files(game) == _without(both.files, "Below")
    services.enable_mod(game, "Below")

    after = capture(game)
    assert after.files == both.files
    assert after.mods == {**both.mods, "Below": ("1.0.0", "enabled")}
    assert not after.unrecorded
    services.remove_mod(game, "Above")
    assert managed_files(game) == _without(both.files, "Above")
    services.remove_mod(game, "Below")
    assert managed_files(game) == untouched


def test_a_mod_is_enabled_where_another_one_brought_its_file_meanwhile(game: Path, shelf: ForgeShelf) -> None:
    """Two mods that never knew of each other share the library from then on.

    The second was installed while the first was disabled, so nobody forced
    anything. Removing either leaves the library to the other.
    """
    shelf.install(game, "Early", "1.0.0", {f"{MODS}/Early/mod.js": "1", SHARED: "the same library"})
    services.disable_mod(game, "Early")
    shelf.install(game, "Late", "1.0.0", {f"{MODS}/Late/mod.js": "1", SHARED: "the same library"})

    services.enable_mod(game, "Early")

    assert mod_states(game)["Early"] == ("1.0.0", "enabled")
    assert files_below(game, "Early", "Late", "Shared") == {
        f"{MODS}/Early/package.json",
        f"{MODS}/Early/mod.js",
        f"{MODS}/Late/package.json",
        f"{MODS}/Late/mod.js",
        SHARED,
    }
    services.remove_mod(game, "Late")
    assert (game / SHARED).read_bytes() == b"the same library"
    services.remove_mod(game, "Early")
    assert files_below(game, "Early", "Late", "Shared") == set()


def test_the_mod_below_is_updated_without_touching_an_identical_file(game: Path, shelf: ForgeShelf) -> None:
    """A new release that still ships the library as it lies there needs no force."""
    _share_a_library(game, shelf)

    shelf.upgrade(game, "Below", "2.0.0", {f"{MODS}/Below/mod.js": "2", SHARED: "the same library"})

    assert (game / f"{MODS}/Below/mod.js").read_bytes() == b"2"
    updated = capture(game)
    assert not updated.unrecorded
    services.remove_mod(game, "Below")
    assert managed_files(game) == _without(updated.files, "Below")


def test_installing_over_an_identical_file_still_needs_force(game: Path, shelf: ForgeShelf) -> None:
    """The refusal names the other mod and changes nothing, however alike the files are."""
    shelf.install(game, "Below", "1.0.0", {SHARED: "the same library"})
    before = capture(game)

    with pytest.raises(ConflictError, match="Below"):
        shelf.install(game, "Above", "1.0.0", {SHARED: "the same library"})

    assert not capture(game).differences(before)


def test_shared_settings_keep_the_edit_when_an_update_gives_them_back(game: Path, shelf: ForgeShelf) -> None:
    """The player's edit survives the mod on top no longer shipping the file.

    Both mods came with the same default, so the edit is as good for the one
    below as it was for the one on top. It then belongs to that mod and goes
    and comes back with it.
    """
    shelf.install(game, "Below", "1.0.0", {f"{MODS}/Below/mod.js": "1", SHARED_SETTINGS: "default"})
    above = {f"{MODS}/Above/mod.js": "1"}
    shelf.install(game, "Above", "1.0.0", {**above, SHARED_SETTINGS: "default"}, force=True)
    write_files(game, {SHARED_SETTINGS: EDITED})

    shelf.upgrade(game, "Above", "2.0.0", above)

    settings = game / SHARED_SETTINGS
    assert settings.read_text(encoding="utf-8") == EDITED
    assert not capture(game).unrecorded
    services.disable_mod(game, "Below")
    assert not settings.exists()
    services.enable_mod(game, "Below")
    assert settings.read_text(encoding="utf-8") == EDITED


# --- settings that move to a place that is none -------------------------------


@pytest.mark.parametrize(
    "namesake",
    [f"{MODS}/CoolMod/db/config/options.json", f"{MODS}/CoolMod/locales/options.json"],
    ids=["below-the-database", "among-other-data"],
)
def test_edited_settings_do_not_overwrite_a_data_file_of_the_same_name(
    game: Path, shelf: ForgeShelf, namesake: str
) -> None:
    """A file that merely shares the name keeps the content of the new release.

    The release has dropped the settings and ships an unrelated file called the
    same. Moving the edit there would break the mod, so the player is told that
    the settings are gone instead.
    """
    options = f"{MODS}/CoolMod/config/options.json"
    shelf.install(game, "CoolMod", "1.0.0", {CODE: "1", options: "default"})
    write_files(game, {options: EDITED})

    result = shelf.upgrade(game, "CoolMod", "2.0.0", {CODE: "2", namesake: "data of 2.0.0"})

    found = {path: entry[0].decode() for path, entry in managed_files(game).items() if "CoolMod" in path}
    assert found == {
        f"{MODS}/CoolMod/package.json": package_json("CoolMod", "2.0.0"),
        CODE: "2",
        namesake: "data of 2.0.0",
    }
    (warning,) = result.warnings
    assert options in warning.message
    assert namesake not in warning.message


# --- leftovers an older version shared without a trace ------------------------


def _install_the_old_way(root: Path, name: str, files: Files) -> None:
    """Record a forced install as older versions did: the files, and no word about shared ones."""
    everything: Files = {f"{MODS}/{name}/package.json": package_json(name, "1.0.0"), **files}
    write_files(root, everything)
    git(root, "add", "--", *everything)
    trailers = {
        "Mod": name,
        "Mod-Version": "1.0.0",
        "Mod-Type": "hybrid",
        "Mod-Author": "Acme",
        "Mod-SPT": "",
        "Mod-Source": f"{name}-1.0.0.zip",
        "Mod-State": "installed",
    }
    text = "".join(f"{key}: {value}\n" for key, value in trailers.items())
    git(root, "commit", "--quiet", "--file=-", stdin=f"mod: {name} 1.0.0\n\n{text}")


def test_leftovers_stay_while_a_mod_that_came_after_them_is_active(game: Path, shelf: ForgeShelf) -> None:
    """A mod the old version forced over a leftover keeps the file it shares with it.

    Both hold the same bytes, so the history does not show that the later mod
    needs the file. Only once that mod is out of the way can the leftovers go.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    shelf.upgrade(game, "CoolMod", "2.0.0", SECOND)
    legacy_take_out(game, "CoolMod", "disabled")
    _install_the_old_way(game, "Later", {f"{MODS}/Later/mod.js": "later", LIBRARY: "the same library"})
    before = capture(game)

    services.disable_mod(game, "Neighbour")

    after = capture(game)
    assert after.files == _without(before.files, "Neighbour")
    assert after.mods == {**before.mods, "Neighbour": ("1.0.0", "disabled")}
    assert not after.unrecorded
    services.disable_mod(game, "Later")
    services.enable_mod(game, "Neighbour")
    assert files_below(game, "CoolMod", "Later") == set()


# --- settling an interruption against resistance ------------------------------


def test_a_leftover_over_the_file_of_another_mod_goes_with_the_next_switch(game: Path, shelf: ForgeShelf) -> None:
    """An older file of the disabled mod lies where another active mod had its own.

    The older version brought back the first release, which covers that file
    just like the second one did. In a folder another mod uses a leftover is
    never deleted on its own. Switching the mod on and off again properly gives
    the mod below its file back.
    """
    shelf.install(game, "Base", "1.0.0", {SHARED: "of Base"})
    before = capture(game)
    shelf.install(game, "CoolMod", "1.0.0", {SHARED: "of CoolMod 1", CODE: "1"}, force=True)
    shelf.publish("CoolMod", "2.0.0", {SHARED: "of CoolMod 2", CODE: "2"})
    shelf.update(game, "CoolMod", force=True)
    legacy_take_out(game, "CoolMod", "disabled")
    assert managed_files(game)[SHARED] == (b"of CoolMod 1", False)

    services.disable_mod(game, "Neighbour")
    services.enable_mod(game, "Neighbour")
    assert managed_files(game) == {**before.files, SHARED: (b"of CoolMod 1", False)}
    services.enable_mod(game, "CoolMod")
    assert managed_files(game)[SHARED] == (b"of CoolMod 2", False)
    services.disable_mod(game, "CoolMod")

    after = capture(game)
    assert after.files == before.files
    assert not after.unrecorded


def test_a_mod_is_enabled_over_its_own_leftovers(game: Path, shelf: ForgeShelf) -> None:
    """Files an older version left behind when it disabled the mod are no obstacle.

    They stay as long as a later mod is active. Enabling brings the second
    release back complete, and the later mod keeps its own files.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    shelf.upgrade(game, "CoolMod", "2.0.0", SECOND)
    enabled = {path: entry for path, entry in managed_files(game).items() if "CoolMod" in path}
    legacy_take_out(game, "CoolMod", "disabled")
    _install_the_old_way(game, "Later", {f"{MODS}/Later/mod.js": "later"})
    later = {path: entry for path, entry in managed_files(game).items() if "Later" in path}

    services.enable_mod(game, "CoolMod")

    files = managed_files(game)
    assert {path: entry for path, entry in files.items() if "CoolMod" in path} == enabled
    assert {path: entry for path, entry in files.items() if "Later" in path} == later
    assert not capture(game).unrecorded


def _interrupted_disabling(root: Path, forge: ForgeShelf, scratch: Path) -> Scenario:
    """Kill the disabling of CoolMod halfway, its first folder being gone already."""
    forge.install(root, "CoolMod", "1.0.0", FIRST)
    scenario = Scenario(
        template=root,
        operation=lambda path: services.disable_mod(path, "CoolMod"),
        follow_up=lambda path: services.disable_mod(path, "Neighbour"),
        scratch=scratch,
    )
    interrupt_halfway(scenario)
    return scenario


@pytest.mark.timeout(120)
def test_a_file_in_the_place_of_a_deleted_folder_is_moved_aside(
    game: Path, shelf: ForgeShelf, tmp_path: Path
) -> None:
    """Recovering rebuilds the folder and keeps the file somebody put in its place.

    As long as the file stands there the folder cannot come back, and every
    operation from then on would fail over it.
    """
    scenario = _interrupted_disabling(game, shelf, tmp_path / "scratch")
    folder = game / MODS / "CoolMod/a"
    assert not (folder / "one.txt").exists()
    if folder.exists():
        folder.rmdir()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("somebody's", encoding="utf-8")

    scenario.follow_up(game)

    found = {path: entry[0].decode() for path, entry in managed_files(game).items() if "CoolMod" in path}
    assert found == {
        f"{MODS}/CoolMod/package.json": package_json("CoolMod", "1.0.0"),
        **FIRST,
        f"{MODS}/CoolMod/a.kept": "somebody's",
    }
    after = capture(game)
    assert after.mods == {"CoolMod": ("1.0.0", "installed"), "Neighbour": ("1.0.0", "disabled")}
    assert not after.unrecorded


@pytest.mark.timeout(120)
def test_an_interruption_whose_note_cannot_be_read_stops_everything(
    game: Path, shelf: ForgeShelf, tmp_path: Path
) -> None:
    """As long as the note is there and locked, nothing is touched or recorded.

    Taking it for no note would record the half-finished folder as the player's
    own work. Once it can be read, the next operation finds the old folder.
    """
    scenario = _interrupted_disabling(game, shelf, tmp_path / "scratch")
    mixed = capture(game)
    note = game / NOTE
    note.chmod(0o000)

    try:
        with pytest.raises(ModFileWriteError, match=re.compile("could not be undone yet.*try again", re.DOTALL)):
            scenario.follow_up(game)
        assert not capture(game).differences(mixed)
        assert note.exists()
    finally:
        if note.exists():
            note.chmod(0o600)

    scenario.follow_up(game)
    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/package.json", *FIRST}
    assert mod_states(game) == {"CoolMod": ("1.0.0", "installed"), "Neighbour": ("1.0.0", "disabled")}


@pytest.mark.timeout(120)
def test_a_note_about_states_nobody_has_counts_as_none(game: Path, shelf: ForgeShelf, tmp_path: Path) -> None:
    """A whole folder with a note naming states that do not exist works as usual.

    The note is a real one whose states are gone, as after a power cut that
    saved the note but not what it speaks of. There is nothing to go back to,
    so it must not block the folder for good.
    """
    interrupted = shutil.copytree(game, tmp_path / "interrupted")
    _interrupted_disabling(interrupted, shelf, tmp_path / "scratch")
    written = (interrupted / NOTE).read_text(encoding="utf-8")
    unknown = re.sub(r"\b[0-9a-f]{40}\b", "0123456789" * 4, written)
    assert unknown != written
    assert json.loads(unknown).keys() == json.loads(written).keys()
    (game / NOTE).parent.mkdir()
    (game / NOTE).write_text(unknown, encoding="utf-8")
    before = capture(game)

    services.disable_mod(game, "Neighbour")

    after = capture(game)
    assert after.files == _without(before.files, "Neighbour")
    assert len(after.history) == len(before.history) + 1
    assert not after.unrecorded
    assert not (game / NOTE).exists()


# --- files nobody can read ----------------------------------------------------

GENERATED = f"{MODS}/CoolMod/cache/secret.bin"


def _lock_generated(root: Path, mode: int) -> None:
    """Give the file CoolMod generated the permissions ``mode`` if it is there."""
    if (root / GENERATED).exists():
        (root / GENERATED).chmod(mode)


@pytest.mark.timeout(180)
@pytest.mark.parametrize("fault", [Fault.KILLED, Fault.REFUSED])
def test_an_unreadable_generated_file_goes_or_stays_with_its_mod(
    game: Path, shelf: ForgeShelf, tmp_path: Path, fault: Fault
) -> None:
    """Disabling is whole at every step, also for a file whose content nobody knows.

    The file is deleted together with the mod or is still there together with
    the mod. Left behind alone it would count as a mod somebody copied in by
    hand, and block everything that follows.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    write_files(game, {GENERATED: "generated"})

    def disable(root: Path) -> None:
        _lock_generated(root, 0o000)
        services.disable_mod(root, "CoolMod")

    def next_operation(root: Path) -> None:
        services.disable_mod(root, "Neighbour")
        _lock_generated(root, 0o644)

    scenario = Scenario(template=game, operation=disable, follow_up=next_operation, scratch=tmp_path / "scratch")

    assert not problems_at_every_step(scenario, fault)


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_an_unreadable_file_that_cannot_be_moved_keeps_the_mod_in_place(
    game: Path, shelf: ForgeShelf, operation: str
) -> None:
    """The operation fails naming the file, and everything is as before.

    The folder holding the file takes no change either. Reporting success
    would leave the file behind without its mod. With the folder open again the
    same operation works.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    write_files(game, {GENERATED: "generated"})
    before = capture(game)
    folder = (game / GENERATED).parent
    _lock_generated(game, 0o000)
    folder.chmod(0o555)

    try:
        with pytest.raises(ModFileWriteError, match=re.escape(GENERATED)):
            through_services(game, operation, "CoolMod")
    finally:
        folder.chmod(0o755)
        _lock_generated(game, 0o644)

    assert not capture(game).differences(before)
    _lock_generated(game, 0o000)
    through_services(game, operation, "CoolMod")
    assert files_below(game, "CoolMod") == set()


# --- putting everything back, against resistance ------------------------------


def test_a_change_git_cannot_finish_puts_every_file_back(game: Path, shelf: ForgeShelf) -> None:
    """The files were switched already when the last step of git is refused.

    The folder in which git notes the newest state takes no file. The mod has
    to be there again as if nothing had happened, and disabling it works once
    the folder allows it.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    before = capture(game)
    heads = game / ".git/refs/heads"
    heads.chmod(0o555)

    try:
        with pytest.raises(GitError):
            services.disable_mod(game, "CoolMod")
    finally:
        heads.chmod(0o755)

    assert not capture(game).differences(before)
    services.disable_mod(game, "CoolMod")
    assert files_below(game, "CoolMod") == set()


def test_files_that_could_not_be_put_back_at_once_come_back_later(
    game: Path, shelf: ForgeShelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error promises the files with the next operation, and that keeps it.

    A folder that takes no change stops the disabling partway, and the disk
    refuses to bring the files deleted before that back.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    real_replace = os.replace

    def disk_is_full(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        if ".git" not in Path(target).parts:
            raise OSError(28, "No space left on device")
        real_replace(source, target)

    folder = game / MODS / "CoolMod"
    folder.chmod(0o555)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", disk_is_full)
        try:
            with pytest.raises(ModFileWriteError, match="come back with the next thing you do"):
                services.disable_mod(game, "CoolMod")
        finally:
            folder.chmod(0o755)
    assert files_below(game, "CoolMod") != {f"{MODS}/CoolMod/package.json", *FIRST}

    services.disable_mod(game, "Neighbour")

    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/package.json", *FIRST}
    assert mod_states(game) == {"CoolMod": ("1.0.0", "installed"), "Neighbour": ("1.0.0", "disabled")}


@pytest.mark.timeout(120)
def test_settling_waits_for_a_folder_that_takes_no_files(game: Path, shelf: ForgeShelf, tmp_path: Path) -> None:
    """Recovering stops in plain words and is made up for once the folder opens.

    Nothing may be recorded meanwhile, or the half-finished state would count
    as the player's own work.
    """
    scenario = _interrupted_disabling(game, shelf, tmp_path / "scratch")
    history = capture(game).history
    mods = game / MODS
    folders = [mods, *(folder for folder in mods.rglob("*") if folder.is_dir())]
    for folder in folders:
        folder.chmod(0o555)

    try:
        with pytest.raises(ModFileWriteError, match="could not be undone yet"):
            scenario.follow_up(game)
    finally:
        for folder in folders:
            folder.chmod(0o755)

    assert capture(game).history == history
    scenario.follow_up(game)
    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/package.json", *FIRST}


@pytest.mark.timeout(120)
@pytest.mark.parametrize("content", [(), ("foreign.txt",)], ids=["empty-folder", "second-time-in-the-way"])
def test_a_folder_in_the_way_never_replaces_what_was_kept_before(
    game: Path, shelf: ForgeShelf, tmp_path: Path, content: tuple[str, ...]
) -> None:
    """An empty folder just goes; one with content finds a name that is still free.

    The name a kept folder usually gets is taken by an earlier one, which must
    survive as well.
    """
    scenario = _interrupted_disabling(game, shelf, tmp_path / "scratch")
    one = f"{MODS}/CoolMod/a/one.txt"
    assert not (game / one).exists()
    (game / one).mkdir(parents=True)
    write_files(game, {f"{one}/{name}": "somebody's" for name in content})
    write_files(game, {f"{one}.kept/earlier.txt": "kept before"})

    scenario.follow_up(game)

    assert files_below(game, "CoolMod") == {
        f"{MODS}/CoolMod/package.json",
        *FIRST,
        f"{one}.kept/earlier.txt",
        *(f"{one}.kept2/{name}" for name in content),
    }
    assert (game / one).read_bytes() == b"one"


@pytest.mark.timeout(120)
def test_an_operation_killed_after_its_last_step_counts_as_done(
    game: Path, shelf: ForgeShelf, tmp_path: Path
) -> None:
    """Only the note about the operation is left, and everything it did is there.

    The next operation must not take it back: the mod stays disabled. The note
    is the one an interrupted disabling really left; the same disabling then
    ran to its end, and the note speaks of that result.
    """
    _interrupted_disabling(game, shelf, tmp_path / "scratch")
    note = json.loads((game / NOTE).read_text(encoding="utf-8"))
    services.disable_mod(game, "CoolMod")
    done = capture(game)
    note["after_commit"] = git(game, "rev-parse", "HEAD").strip()
    (game / NOTE).parent.mkdir(exist_ok=True)
    (game / NOTE).write_text(json.dumps(note), encoding="utf-8")

    services.disable_mod(game, "Neighbour")

    after = capture(game)
    assert after.files == _without(done.files, "Neighbour")
    assert after.mods == {"CoolMod": ("1.0.0", "disabled"), "Neighbour": ("1.0.0", "disabled")}
    assert len(after.history) == len(done.history) + 1
    assert not (game / NOTE).exists()


# --- traces of older versions and of other tools ------------------------------


def test_a_folder_recorded_only_as_a_link_is_not_taken_out(game: Path, shelf: ForgeShelf) -> None:
    """A developer copy an older version recorded without its files stays in place.

    None of its files are in the history, so disabling the mod would lose them
    for good. The refusal names the folder and changes nothing.
    """
    copy = f"{MODS}/CoolMod/developer"
    write_files(game, {f"{copy}/code.js": "unpublished work"})
    git(game / copy, "init", "--quiet")
    git(game / copy, "add", "--", "code.js")
    git(game / copy, "commit", "--quiet", "-m", "work in progress")
    _install_the_old_way(game, "CoolMod", {})
    git(game, "add", "--", copy)
    git(game, "commit", "--quiet", "--amend", "--no-edit")
    assert git(game, "ls-files", "--stage", "--", copy).startswith("160000")
    before = capture(game)

    with pytest.raises(ConflictError, match=copy):
        services.disable_mod(game, "CoolMod")

    assert not capture(game).differences(before)


def test_a_file_in_the_place_of_a_leftover_folder_is_kept(game: Path, shelf: ForgeShelf) -> None:
    """Cleaning up after an older version does not touch what replaced its leftovers.

    The player put a file of their own where a folder of the disabled mod had
    been. The leftovers go, the file stays and is named as one nobody manages.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    shelf.upgrade(game, "CoolMod", "2.0.0", SECOND)
    legacy_take_out(game, "CoolMod", "disabled")
    folder = game / MODS / "CoolMod/a"
    (folder / "one.txt").unlink()
    folder.rmdir()
    folder.write_text("the player's own", encoding="utf-8")

    with pytest.raises(DirtyTreeError, match="CoolMod"):
        services.disable_mod(game, "Neighbour")

    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/a"}
    assert folder.read_text(encoding="utf-8") == "the player's own"


def test_a_program_stays_one_when_only_the_archive_says_so(game: Path, tmp_path: Path) -> None:
    """The permission an archive stores is enough to make a file runnable.

    The content gives no hint here, unlike a script with an interpreter line.
    The bit has to survive disabling and enabling as well.
    """
    source = tmp_path / "tool"
    source.write_text("no interpreter named", encoding="utf-8")
    source.chmod(0o755)
    package = tmp_path / "package.json"
    package.write_text(package_json("CoolMod", "1.0.0"), encoding="utf-8")
    archive = tmp_path / "CoolMod.7z"
    with py7zr.SevenZipFile(archive, "w") as target:
        target.write(source, f"{MODS}/CoolMod/tool")
        target.write(package, f"{MODS}/CoolMod/package.json")

    services.install_from_archive(game, archive)
    services.disable_mod(game, "CoolMod")
    services.enable_mod(game, "CoolMod")

    runnable = {path: entry[1] for path, entry in managed_files(game).items() if "CoolMod" in path}
    assert runnable == {f"{MODS}/CoolMod/tool": True, f"{MODS}/CoolMod/package.json": False}
