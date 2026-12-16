"""Sequences in which mods, players and interruptions get in each other's way.

Each test plays one situation in which files were lost, came back or blocked
everything although no single operation went wrong: two mods sharing a file or
a folder, settings that move between releases, files nobody can read, and a
folder that changed after an interruption. All of them go through public entry
points on a real game folder and compare its complete state.
"""

from pathlib import Path

import pytest
import respx

from after_a_crash import settle
from conftest import clean_repo_at
from fault_injection import Scenario, interrupt_halfway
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
from introduction import is_plain
from sptmod.core import services
from sptmod.core.errors import ConflictError, DirtyTreeError, GitError, ModFileWriteError

CODE = f"{MODS}/CoolMod/mod.js"
CONFIG = f"{MODS}/CoolMod/config/config.json"
SHARED = f"{PLUGINS}/Shared/common.dll"
ADDON = f"{MODS}/CoolMod/addon/addon.js"
EDITED = '{"by": "the player"}'
FIRST = {CODE: "code of 1.0.0", f"{MODS}/CoolMod/a.txt": "a", f"{MODS}/CoolMod/b.txt": "b", CONFIG: "default"}
INSTALLED_FIRST = {f"{MODS}/CoolMod/package.json": package_json("CoolMod", "1.0.0"), **FIRST}
SECOND = {**FIRST, CODE: "code of 2.0.0"}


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


def _contents(root: Path) -> dict[str, str]:
    """Return the managed files of the game folder as text."""
    return {path: entry[0].decode() for path, entry in managed_files(root).items()}


# --- leftovers of older versions ----------------------------------------------


def test_a_leftover_the_player_edited_is_neither_deleted_nor_recorded(game: Path, shelf: ForgeShelf) -> None:
    """The next operation is refused while a file of a disabled mod was edited.

    An older version brought the previous release back when the mod was
    disabled, and the player has worked on it since. Cleaning it up would
    destroy the edit, so nothing may change; once the file is as it was, the
    same operation works and cleans up.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    shelf.upgrade(game, "CoolMod", "2.0.0", SECOND)
    legacy_take_out(game, "CoolMod", "disabled")
    recorded = (game / CODE).read_bytes()
    write_files(game, {CODE: "edited by the player"})
    before = capture(game)

    with pytest.raises(DirtyTreeError, match="CoolMod"):
        services.disable_mod(game, "Neighbour")

    assert not capture(game).differences(before)
    (game / CODE).write_bytes(recorded)
    services.disable_mod(game, "Neighbour")
    assert files_below(game, "CoolMod", "Neighbour") == set()


def test_leftovers_in_a_folder_an_active_mod_uses_stay(game: Path, shelf: ForgeShelf) -> None:
    """A mod that lives in the folder of the disabled one keeps its surroundings.

    The addon was made to work with the files around it, so they are not for
    sptmod to clean up unasked. Only the mod the player disabled may go.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    shelf.upgrade(game, "CoolMod", "2.0.0", SECOND)
    shelf.install(game, "Addon", "1.0.0", {ADDON: "addon"})
    legacy_take_out(game, "CoolMod", "disabled")
    before = capture(game)

    services.disable_mod(game, "Neighbour")

    after = capture(game)
    assert after.files == {path: entry for path, entry in before.files.items() if "Neighbour" not in path}
    assert after.mods == {**before.mods, "Neighbour": ("1.0.0", "disabled")}
    assert not after.unrecorded


def _with_leftovers(root: Path, forge: ForgeShelf, state: str) -> None:
    """Leave the files of CoolMod 1.0.0 behind, in a folder an active mod uses as well."""
    forge.install(root, "CoolMod", "1.0.0", FIRST)
    forge.upgrade(root, "CoolMod", "2.0.0", SECOND)
    forge.install(root, "Addon", "1.0.0", {ADDON: "addon"})
    legacy_take_out(root, "CoolMod", state)


@pytest.mark.parametrize("state", ["disabled", "removed"])
def test_a_mod_is_installed_over_its_own_leftovers(game: Path, shelf: ForgeShelf, state: str) -> None:
    """Installing a mod again needs no force although its old files are in the way.

    They are the mod's own and nobody edited them, so nothing is lost. Calling
    them a conflict makes the player fight a mod that is shown as gone.
    """
    _with_leftovers(game, shelf, state)
    before = _contents(game)
    third = {**FIRST, CODE: "code of 3.0.0"}

    shelf.install(game, "CoolMod", "3.0.0", third)

    package = {f"{MODS}/CoolMod/package.json": package_json("CoolMod", "3.0.0")}
    assert _contents(game) == {**before, **third, **package}
    assert mod_states(game) == {
        "Neighbour": ("1.0.0", "installed"),
        "Addon": ("1.0.0", "installed"),
        "CoolMod": ("3.0.0", "installed"),
    }
    assert not capture(game).unrecorded


@pytest.mark.parametrize("edited", [CODE, CONFIG], ids=["code", "settings"])
@pytest.mark.parametrize("state", ["disabled", "removed"])
def test_a_mod_is_not_installed_over_leftovers_the_player_edited(
    game: Path, shelf: ForgeShelf, state: str, edited: str
) -> None:
    """The edit would be lost, so the install is refused, also when it is tried again.

    The first attempt may record the edit on the way. That must not turn it
    into a file the second attempt takes for unedited.
    """
    _with_leftovers(game, shelf, state)
    write_files(game, {edited: EDITED})
    before = capture(game)

    for _ in range(2):
        with pytest.raises((ConflictError, DirtyTreeError), match="CoolMod"):
            shelf.install(game, "CoolMod", "3.0.0", {**FIRST, CODE: "code of 3.0.0"})

    after = capture(game)
    assert after.files == before.files
    assert after.mods == before.mods


# --- two mods shipping the same file ------------------------------------------


@pytest.mark.parametrize("first_out", ["Below", "Above"])
@pytest.mark.parametrize("arrival", ["install", "update", "enable"])
def test_an_identical_file_stays_until_the_last_mod_needing_it_is_gone(
    game: Path, shelf: ForgeShelf, arrival: str, first_out: str
) -> None:
    """A library two mods ship byte for byte is kept as long as one of them needs it.

    The second mod changes nothing on disk, which must not make its claim
    invisible. Whichever of the two goes first takes only its own files along
    and is not held up by the other, and the last one takes the library too.
    """
    untouched = managed_files(game)
    below: Files = {f"{MODS}/Below/mod.js": "below", SHARED: "the same library"}
    shelf.install(game, "Below", "1.0.0", below)
    own = {f"{MODS}/Above/mod.js": "above"}
    both_files = {**own, SHARED: "the same library"}
    shelf.install(game, "Above", "1.0.0", own if arrival == "update" else both_files, force=True)
    if arrival == "update":
        shelf.publish("Above", "2.0.0", both_files)
        shelf.update(game, "Above", force=True)
    if arrival == "enable":
        services.disable_mod(game, "Above")
        services.enable_mod(game, "Above")
    left = {path: entry for path, entry in managed_files(game).items() if f"/{first_out}/" not in path}
    second_out = {"Below": "Above", "Above": "Below"}[first_out]

    services.remove_mod(game, first_out)

    assert managed_files(game) == left
    assert not capture(game).unrecorded
    services.remove_mod(game, second_out)
    assert managed_files(game) == untouched


def test_a_file_an_update_drops_is_given_back_to_the_mod_below(game: Path, shelf: ForgeShelf) -> None:
    """The covered file of an active mod returns when the mod on top stops shipping it.

    Deleting it would leave the first mod active without a file it needs.
    """
    shelf.install(game, "Below", "1.0.0", {SHARED: "of Below"})
    below = managed_files(game)
    above = {f"{MODS}/Above/mod.js": "above"}
    shelf.install(game, "Above", "1.0.0", {**above, SHARED: "of Above"}, force=True)

    shelf.upgrade(game, "Above", "2.0.0", above)

    assert _contents(game).get(SHARED) == "of Below"
    assert not capture(game).unrecorded
    services.remove_mod(game, "Above")
    assert managed_files(game) == below


@pytest.mark.parametrize("first_out", ["Below", "Above"])
def test_a_covered_file_an_update_drops_neither_returns_nor_blocks(
    game: Path, shelf: ForgeShelf, first_out: str
) -> None:
    """Once the mod below no longer ships the file, it has nothing to do with it.

    The file belongs to the mod on top alone. The mod below can therefore be
    removed right away, and removing the mod on top does not bring a file of a
    release back that is not installed any more.
    """
    untouched = managed_files(game)
    shelf.install(game, "Below", "1.0.0", {f"{MODS}/Below/mod.js": "1", SHARED: "of Below 1"})
    shelf.install(game, "Above", "1.0.0", {SHARED: "of Above"}, force=True)
    shelf.upgrade(game, "Below", "2.0.0", {f"{MODS}/Below/mod.js": "2"})
    assert (game / SHARED).read_bytes() == b"of Above"
    second_out = {"Below": "Above", "Above": "Below"}[first_out]
    left = {path: entry for path, entry in managed_files(game).items() if f"/{first_out}/" not in path}
    if first_out == "Above":
        del left[SHARED]

    services.remove_mod(game, first_out)
    assert managed_files(game) == left
    services.remove_mod(game, second_out)
    assert managed_files(game) == untouched


# --- settings through an update -----------------------------------------------


def test_an_adopted_mod_keeps_only_its_real_settings_through_an_update(game: Path, shelf: ForgeShelf) -> None:
    """Data files of an adopted mod take the new release, its settings stay.

    Nobody knows what an adopted mod shipped, so every settings-like file could
    be edited. Keeping the item database of the old release with the code of
    the new one breaks the mod; only what is named or placed as a setting, and
    does not lie in the database, may stay. Adopting links no Forge id, and
    without one nothing is updated, so the id is added to what adopting recorded.
    """
    folder = f"{MODS}/ByHand"
    settings = dict.fromkeys(
        [f"{folder}/config/values.json", f"{folder}/options.cfg", f"{folder}/Settings.json"], "kept"
    )
    data = {
        f"{folder}/db/templates/items.json": "old",
        f"{folder}/db/config.json": "old",
        f"{folder}/locales/en.json": "old",
        f"{folder}/README.txt": "old",
    }
    write_files(game, {f"{folder}/package.json": package_json("ByHand", "1.0.0"), **settings, **data})
    services.adopt_mod(game, Path(folder))
    recorded = git(game, "log", "-1", "--format=%B")
    linked = recorded.replace("Mod-Forge-Id:", f"Mod-Forge-Id: {shelf.register('ByHand')}")
    git(game, "commit", "--amend", "--quiet", f"--message={linked}")

    shelf.upgrade(game, "ByHand", "2.0.0", dict.fromkeys([*settings, *data], "new"))

    found = {path: content for path, content in _contents(game).items() if "ByHand" in path}
    assert found == {
        f"{folder}/package.json": package_json("ByHand", "2.0.0"),
        **settings,
        **dict.fromkeys(data, "new"),
    }


@pytest.mark.parametrize(
    "moved_to",
    [f"{MODS}/CoolMod/Config/Config.json", f"{MODS}/CoolMod/user/settings/config.json"],
    ids=["other-spelling", "other-folder"],
)
def test_edited_settings_follow_their_file_to_a_new_place(game: Path, shelf: ForgeShelf, moved_to: str) -> None:
    """The player's edit is found where the new release looks for its settings.

    The old file is gone, the new place holds the edit instead of the default,
    and the warning names both, so the player can tell what happened.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    write_files(game, {CONFIG: EDITED})
    newer = {CODE: "code of 2.0.0", moved_to: "new default"}

    result = shelf.upgrade(game, "CoolMod", "2.0.0", newer)

    found = {path: content for path, content in _contents(game).items() if "CoolMod" in path}
    assert found == {f"{MODS}/CoolMod/package.json": package_json("CoolMod", "2.0.0"), **newer, moved_to: EDITED}
    (warning,) = result.warnings
    assert CONFIG in warning.message
    assert moved_to in warning.message


def test_edited_settings_without_a_place_in_the_new_release_are_announced(game: Path, shelf: ForgeShelf) -> None:
    """The result says that an edited file went with the old release.

    The new release has no settings at all. Dropping the edit silently would
    leave the player to find out by playing.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    write_files(game, {CONFIG: EDITED})

    result = shelf.upgrade(game, "CoolMod", "2.0.0", {CODE: "code of 2.0.0"})

    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/package.json", CODE}
    (warning,) = result.warnings
    assert CONFIG in warning.message


# --- files nobody can read ----------------------------------------------------


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_an_unreadable_file_a_mod_wrote_keeps_it_in_place_until_it_can_be_read(
    game: Path, shelf: ForgeShelf, operation: str
) -> None:
    """Taking a mod out is refused while one of its generated files cannot be read.

    Generated files are kept for when the mod comes back, and the content of
    this one could not be. The error names the file and nothing changes; once
    it can be read, the mod goes and leaves no folder behind.
    """
    untouched = capture(game)
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    generated = game / MODS / "CoolMod/cache/secret.bin"
    generated.parent.mkdir()
    generated.write_bytes(b"generated")
    before = capture(game)
    generated.chmod(0o000)

    try:
        with pytest.raises(ModFileWriteError, match="CoolMod/cache/secret.bin"):
            through_services(game, operation, "CoolMod")
    finally:
        if generated.exists():
            generated.chmod(0o644)

    assert not capture(game).differences(before)
    through_services(game, operation, "CoolMod")
    after = capture(game)
    assert after.files == untouched.files
    assert not after.empty_folders
    assert not after.unrecorded


def test_an_unreadable_file_of_the_mod_stops_its_update_in_plain_words(game: Path, shelf: ForgeShelf) -> None:
    """The error names the file, and the update works once the file can be read.

    Its content could not be brought back if the update failed later on, so it
    must not be replaced.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    before = capture(game)
    shelf.publish("CoolMod", "2.0.0", SECOND)
    (game / CODE).chmod(0o000)

    try:
        with pytest.raises(ModFileWriteError, match=CODE):
            shelf.update(game, "CoolMod")
    finally:
        (game / CODE).chmod(0o644)

    assert not capture(game).differences(before)
    shelf.update(game, "CoolMod")
    assert (game / CODE).read_bytes() == b"code of 2.0.0"


# --- a folder that changed after an interruption ------------------------------


def _interrupted_disabling(root: Path, forge: ForgeShelf, scratch: Path) -> tuple[Scenario, str]:
    """Kill the disabling of CoolMod halfway and name a file it had deleted."""
    forge.install(root, "CoolMod", "1.0.0", FIRST)
    whole = files_below(root, "CoolMod")
    scenario = Scenario(
        template=root,
        operation=lambda path: services.disable_mod(path, "CoolMod"),
        follow_up=lambda path: services.disable_mod(path, "Neighbour"),
        scratch=scratch,
    )
    interrupt_halfway(scenario)
    return scenario, min(whole - files_below(root, "CoolMod"))


@pytest.mark.timeout(120)
def test_a_folder_in_the_place_of_a_deleted_file_is_moved_aside(
    game: Path, shelf: ForgeShelf, tmp_path: Path
) -> None:
    """Recovering puts the file back and keeps what somebody put in its place.

    A folder of that name with foreign content appeared after the crash. Both
    matter: the mod needs its file, and the content is nobody's to delete, so
    the folder stays under another name, which the player is told once.
    """
    scenario, deleted = _interrupted_disabling(game, shelf, tmp_path / "scratch")
    write_files(game, {f"{deleted}/foreign.txt": "somebody's"})

    told, problems = settle(game, scenario.follow_up)

    assert not problems
    assert f"{deleted}.kept" in told
    found = _contents(game)
    assert found.pop(f"{deleted}.kept/foreign.txt") == "somebody's"
    assert {path: content for path, content in found.items() if "CoolMod" in path} == INSTALLED_FIRST
    after = capture(game)
    assert after.mods == {"CoolMod": ("1.0.0", "installed"), "Neighbour": ("1.0.0", "disabled")}
    assert not after.unrecorded


@pytest.mark.timeout(120)
def test_a_deleted_file_that_reappears_differently_is_restored(
    game: Path, shelf: ForgeShelf, tmp_path: Path
) -> None:
    """Recovering returns to the state before, also where a file was made anew.

    The mod started without its file and wrote a fresh default. The file from
    before the crash gets its place back. The new one is kept next to it,
    because nobody knows who wrote it; the player is told once, and it is not
    recorded as a change of settings.
    """
    scenario, deleted = _interrupted_disabling(game, shelf, tmp_path / "scratch")
    write_files(game, {deleted: "made anew"})
    history = capture(game).history

    told, problems = settle(game, scenario.follow_up)

    assert not problems
    assert f"{deleted}.kept" in told
    after = capture(game)
    found = _contents(game)
    assert found.pop(f"{deleted}.kept") == "made anew"
    assert {path: content for path, content in found.items() if "CoolMod" in path} == INSTALLED_FIRST
    assert len(after.history) == len(history) + 1
    assert not after.unrecorded


@pytest.mark.parametrize(
    "content",
    [b"", b'{"operation": "disabling Cool', b"[]", b'{"operation": "x"}', b"\x00\xff\xfe\x00"],
    ids=["empty", "cut-off", "no-object", "fields-missing", "no-text"],
)
def test_a_damaged_note_about_an_interruption_blocks_nothing(game: Path, shelf: ForgeShelf, content: bytes) -> None:
    """A note nobody can read is told once, and then operations go on as usual.

    A power cut can leave the note empty or cut off. With nothing else wrong,
    the newest state is in place already: the message changes no file and
    records nothing, and the same operation and the one after it work.
    """
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    expected = {path: content for path, content in managed_files(game).items() if "Neighbour" not in path}
    note = game / ".git/sptmod/operation.json"
    note.parent.mkdir(exist_ok=True)
    note.write_bytes(content)
    before = capture(game)

    with pytest.raises(ModFileWriteError, match="damaged.*try it again") as told:
        services.disable_mod(game, "Neighbour")

    assert is_plain(str(told.value))
    assert not capture(game).differences(before)
    services.disable_mod(game, "Neighbour")
    assert managed_files(game) == expected
    assert not capture(game).unrecorded
    assert not note.exists()
    services.disable_mod(game, "CoolMod")
    assert files_below(game, "CoolMod") == set()


# --- repositories that are not sptmod's ---------------------------------------


def test_a_git_folder_inside_an_archive_is_not_installed(game: Path, shelf: ForgeShelf) -> None:
    """Everything but the author's own git data is installed, recorded and taken out.

    Authors zip their working copy now and then. Those files cannot be
    recorded, so they would stay behind when the mod goes; other files whose
    name merely starts like that are ordinary files of the mod.
    """
    untouched = managed_files(game)
    shipped = {**FIRST, f"{MODS}/CoolMod/.gitignore": "*.log\n", f"{MODS}/CoolMod/.github/about.txt": "about"}
    author = {f"{MODS}/CoolMod/.git/HEAD": "ref: refs/heads/main\n", f"{PLUGINS}/CoolMod/.git/objects/ab/cd": "x"}

    shelf.install(game, "CoolMod", "1.0.0", {**shipped, **author})

    assert files_below(game, "CoolMod") == {f"{MODS}/CoolMod/package.json", *shipped}
    after = capture(game)
    assert after.mods["CoolMod"] == ("1.0.0", "installed")
    assert (after.unrecorded, after.empty_folders) == ([], [])
    services.remove_mod(game, "CoolMod")
    assert managed_files(game) == untouched


def test_an_empty_repository_of_somebody_else_is_left_alone(fake_game_dir: Path) -> None:
    """An operation refuses a repository sptmod did not create, and changes nothing in it.

    Somebody has just set up git for the game folder, with files prepared for
    the first commit and a git still running. Both look like leftovers of an
    interrupted operation, but they are not sptmod's to clean up.
    """
    git(fake_game_dir, "init", "--quiet")
    git(fake_game_dir, "add", "--", "SPT/user/profiles/abc.json")
    (fake_game_dir / ".git/index.lock").touch()

    def repository() -> dict[str, bytes]:
        files = (path for path in (fake_game_dir / ".git").rglob("*") if path.is_file())
        return {path.as_posix(): path.read_bytes() for path in files}

    before, files = repository(), managed_files(fake_game_dir)

    with pytest.raises(GitError, match="somebody else keeps"):
        services.disable_mod(fake_game_dir, "CoolMod")

    assert repository() == before
    assert managed_files(fake_game_dir) == files


# --- two mods in one folder ---------------------------------------------------


@pytest.mark.parametrize("operation", ["disable", "remove"])
def test_generated_files_stay_while_another_mod_uses_the_folder(
    game: Path, shelf: ForgeShelf, operation: str
) -> None:
    """Only the files of the mod itself leave a folder another active mod shares.

    Nobody can tell which of the two wrote a generated file, so it stays until
    the last mod of that folder goes.
    """
    untouched = managed_files(game)
    shelf.install(game, "CoolMod", "1.0.0", FIRST)
    shelf.install(game, "Addon", "1.0.0", {ADDON: "addon"})
    generated = f"{MODS}/CoolMod/generated.bin"
    write_files(game, {generated: "generated while playing"})

    through_services(game, operation, "CoolMod")

    assert files_below(game, "CoolMod") == {ADDON, generated}
    assert mod_states(game)["Addon"] == ("1.0.0", "installed")
    services.remove_mod(game, "Addon")
    assert managed_files(game) == untouched
