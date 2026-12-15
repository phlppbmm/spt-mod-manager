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
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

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
from sptmod.core.errors import ConflictError, ModFileWriteError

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
