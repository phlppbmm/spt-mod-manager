"""Setup and return in folders that are closed, broken or half someone else's.

Folders nobody may write to or open, links in place of managed folders,
bookkeeping that is damaged, and files that became unreadable since setup.
Whatever the answer is, it has to be in words a player understands, and a
refusal leaves everything as it was.
"""

import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from fixture_types import MakeArchive
from game_sequences import MODS, PLUGINS, git, mod_archive, write_files
from introduction import RefusedError, active_mods, call, is_plain, plan_return, return_to_setup, set_up
from modded_installations import CONFIGS, changed_by_setup, changes_between, everything, reopen_folders
from spt_database import write_vanilla_database
from spt_installation import SERIES_4_0, build_installation
from sptmod.core import services
from sptmod.core.errors import ConflictError, DirtyTreeError, GitError, NotAGameDirError, SptmodError

pytestmark = pytest.mark.timeout(60)

GOOD = f"{MODS}/Good"
PROFILE = "SPT/user/profiles/abc.json"


@pytest.fixture(autouse=True)
def clean_up_closed_folders(tmp_path: Path) -> Iterator[None]:
    """Open every folder a test closed, whatever became of the test."""
    yield
    reopen_folders(tmp_path)


@pytest.fixture
def game(tmp_path: Path) -> Path:
    """An untouched installation with one server mod and settings."""
    root = build_installation(tmp_path / "game", SERIES_4_0)
    write_files(
        root,
        {
            f"{GOOD}/package.json": '{"name": "Good", "version": "1.0.0"}',
            f"{GOOD}/config/config.json": "default",
            f"{GOOD}/run.sh": "#!/bin/sh\n",
            f"{CONFIGS}/good.cfg": "by hand",
        },
    )
    (root / GOOD / "run.sh").chmod(0o755)
    return root


def _refuse_writing(root: Path) -> None:
    """Make the game folder itself read-only."""
    root.chmod(0o555)


def _close_a_settings_folder(root: Path) -> None:
    """Let nobody look into a folder below the settings."""
    (root / CONFIGS / "closed").mkdir()
    (root / CONFIGS / "closed").chmod(0)


def _link_the_plugins(root: Path) -> None:
    """Keep the plugins somewhere else, with a link in their place."""
    (root / PLUGINS).rename(root.parent / "plugins")
    (root / PLUGINS).symlink_to(root.parent / "plugins")


@pytest.mark.parametrize("spoil", [_refuse_writing, _close_a_settings_folder, _link_the_plugins])
def test_setup_refuses_a_folder_it_cannot_record(game: Path, spoil: Callable[[Path], None]) -> None:
    """Without seeing or writing everything the recorded state would be incomplete.

    The refusal is worded for a player and leaves no trace.
    """
    spoil(game)
    before = everything(game)

    with pytest.raises(RefusedError) as refusal:
        set_up(game, adopt=True)

    assert refusal.value.code != "INTERNAL_ERROR"
    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(game))
    assert not (game / ".git").exists()
    game.chmod(0o755)


def test_an_empty_folder_on_the_list_is_reported(game: Path) -> None:
    """A folder without a file cannot be adopted, and does not stop the others."""
    (game / MODS / "Empty").mkdir()

    refused = set_up(game, adopt=[f"{MODS}/Empty", GOOD]).refused

    assert list(refused) == [f"{MODS}/Empty"]
    assert is_plain(refused[f"{MODS}/Empty"])
    assert active_mods(game) == {GOOD: ("Good", "1.0.0")}


def test_a_folder_that_belongs_to_a_repository_elsewhere_is_refused(game: Path) -> None:
    """A ``.git`` file, as a linked working copy has, is somebody else's."""
    (game / ".git").write_text("gitdir: /somewhere/else\n", encoding="utf-8")

    with pytest.raises(RefusedError) as refusal:
        set_up(game, adopt=False)

    assert refusal.value.code == "CONFLICT"
    assert (game / ".git").read_text(encoding="utf-8") == "gitdir: /somewhere/else\n"
    assert not (game / ".gitignore").exists()


def test_a_setup_killed_before_its_first_file_is_continued(game: Path) -> None:
    """An empty ``.git`` folder is what is left when the very first step was cut off."""
    before = everything(game)
    (game / ".git" / "objects").mkdir(parents=True)

    set_up(game, adopt=True)

    assert active_mods(game) == {GOOD: ("Good", "1.0.0")}
    assert not changed_by_setup(before, game)


def test_a_folder_in_place_of_the_rules_file_stays(game: Path) -> None:
    """Something odd called ``.gitignore`` is as much the player's as a file."""
    write_files(game, {".gitignore/note.txt": "why not"})
    before = everything(game)

    set_up(game, adopt=True)
    services.disable_mod(game, "Good")
    services.enable_mod(game, "Good")

    assert not changes_between(before, everything(game))


def test_a_folder_that_was_never_set_up_has_nothing_to_go_back_to(game: Path) -> None:
    """The plan says so instead of failing, and the return refuses with the same words."""
    plan = plan_return(game)
    with pytest.raises(RefusedError) as refusal:
        return_to_setup(game)

    assert not plan.available
    assert is_plain(plan.reason)
    assert str(refusal.value) == plan.reason


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("install_from_archive", {"archive": "{archive}"}),
        ("remove_mod", {"name": "Good"}),
        ("disable_mod", {"name": "Good"}),
        ("enable_mod", {"name": "Good"}),
        ("adopt_mod", {"target": GOOD}),
        ("update_mod", {"name": "Good"}),
        ("snapshot", {}),
        ("clean_profile", {"mod_name": "Good"}),
        ("status", {}),
    ],
    ids=["install", "remove", "disable", "enable", "adopt", "update", "snapshot", "clean-profile", "status"],
)
def test_every_operation_says_that_the_folder_is_not_set_up(
    game: Path, tmp_path: Path, name: str, fields: dict[str, str]
) -> None:
    """The one thing the player has to do first is named, in the same words everywhere.

    Nothing is written into a folder nobody asked sptmod to look after.
    """
    archive = mod_archive(tmp_path / "more", "Newcomer", "1.0.0", {f"{PLUGINS}/Newcomer/new.dll": "MZ"})
    request = {field: value.format(archive=archive) for field, value in fields.items()}
    before = everything(game)

    with pytest.raises(RefusedError) as refusal:
        call(name, {"path": str(game), **request})

    assert str(refusal.value) == "This folder is not set up with sptmod yet."
    assert refusal.value.code == "GIT_ERROR"
    assert not changes_between(before, everything(game))
    assert not (game / ".git").exists()


def test_damaged_records_are_reported_and_change_nothing(game: Path) -> None:
    """With an unreadable configuration of the records nothing is guessed."""
    set_up(game, adopt=True)
    (game / ".git/config").write_text("[broken", encoding="utf-8")
    before = everything(game)

    with pytest.raises(GitError):
        services.disable_mod(game, "Good")
    with pytest.raises(GitError):
        services.list_mods(game)

    assert not changes_between(before, everything(game))


def test_the_execute_permission_survives_where_the_disk_does_not_keep_it(game: Path) -> None:
    """On a disk without permission bits the recorded ones count.

    The setting stands for such a disk; the script loses its bit there, and a
    changed content must not be recorded as a change of the permission.
    """
    set_up(game, adopt=True)
    git(game, "config", "core.filemode", "false")
    write_files(game, {f"{GOOD}/run.sh": "#!/bin/sh\nexit 0\n"})
    (game / GOOD / "run.sh").chmod(0o644)

    services.disable_mod(game, "Good")
    services.enable_mod(game, "Good")

    assert (game / GOOD / "run.sh").read_bytes() == b"#!/bin/sh\nexit 0\n"
    assert stat.S_IMODE((game / GOOD / "run.sh").stat().st_mode) & 0o100


# --- the return ---------------------------------------------------------------


def test_a_recorded_file_that_cannot_be_read_stops_the_return(game: Path) -> None:
    """Its content could not be brought back, so plan and return name it and refuse."""
    set_up(game, adopt=True)
    write_files(game, {f"{CONFIGS}/good.cfg": "changed", PROFILE: '{"played": true}'})
    (game / CONFIGS / "good.cfg").chmod(0)
    before = everything(game)

    plan = plan_return(game)
    with pytest.raises(RefusedError, match=r"good\.cfg") as refusal:
        return_to_setup(game)

    assert (plan.available, plan.reason) == (False, str(refusal.value))
    assert is_plain(plan.reason)
    assert not changes_between(before, everything(game))


def test_an_unreadable_file_that_came_later_stays_and_is_named(game: Path) -> None:
    """The rest goes back to the state at setup, and the notice says what is left."""
    before = everything(game)
    set_up(game, adopt=True)
    later = f"{GOOD}/cache.bin"
    write_files(game, {later: "generated", f"{CONFIGS}/good.cfg": "changed"})
    (game / later).chmod(0)

    notice = return_to_setup(game)

    assert later in notice
    assert is_plain(notice)
    assert [path for path in everything(game) if path not in before] == [".gitignore", later]
    (game / later).unlink()
    assert not changed_by_setup(before, game)


def test_a_return_that_fails_leaves_no_copies_of_profiles(game: Path) -> None:
    """A settings folder nobody may write to stops the switch; everything is as before."""
    set_up(game, adopt=True)
    write_files(game, {f"{GOOD}/config/config.json": "changed", PROFILE: '{"played": true}'})
    (game / GOOD / "config").chmod(0o555)
    before = everything(game)

    with pytest.raises(RefusedError, match=r"config\.json") as refusal:
        return_to_setup(game)

    assert refusal.value.code == "MOD_FILE_WRITE_FAILED"
    assert not changes_between(before, everything(game))
    assert not list((game / "SPT/user/profiles/backups").rglob("*.json"))
    (game / GOOD / "config").chmod(0o755)


# --- names and files in the way -----------------------------------------------


def test_an_archive_with_a_name_nobody_can_record_is_refused(game: Path, make_archive: MakeArchive) -> None:
    """A file name of two lines cannot be recorded, so nothing of the mod is installed."""
    set_up(game, adopt=True)
    before = everything(game)
    package = '{"name": "Odd", "version": "1.0.0"}'
    archive = make_archive({f"{MODS}/Odd/package.json": package, f"{MODS}/Odd/two\nlines.js": "x"}, "zip")

    with pytest.raises(SptmodError) as refusal:
        services.install_from_archive(game, archive)

    assert is_plain(str(refusal.value))
    assert not changes_between(before, everything(game))


def test_a_second_mod_of_the_same_name_needs_the_first_one_gone(game: Path, tmp_path: Path) -> None:
    """Two active mods of one name could not be told apart afterwards."""
    set_up(game, adopt=True)
    before = everything(game)
    archive = mod_archive(tmp_path / "more", "good", "2.0.0", {f"{PLUGINS}/good/good.dll": "MZ"})

    with pytest.raises(ConflictError, match="already installed in other files"):
        services.install_from_archive(game, archive)

    assert not changes_between(before, everything(game))


def test_a_disabled_mod_does_not_overwrite_what_was_put_in_its_place(game: Path) -> None:
    """A file copied in by hand where the mod had one stops enabling, with its name."""
    set_up(game, adopt=True)
    services.disable_mod(game, "Good")
    write_files(game, {f"{GOOD}/package.json": "mine"})
    before = everything(game)

    with pytest.raises((ConflictError, DirtyTreeError), match="Good"):
        services.enable_mod(game, "Good")

    assert not changes_between(before, everything(game))


def test_a_file_back_in_the_place_a_disabled_mod_had_is_not_overwritten(game: Path, tmp_path: Path) -> None:
    """A mod nobody adopted returned by hand to where another one was forced over it.

    Such files never stop an operation in general, so enabling the other mod
    has to notice them itself, name them, and leave them alone.
    """
    library = f"{PLUGINS}/LeftAlone/left.dll"
    write_files(game, {library: "MZ left"})
    set_up(game, adopt=[GOOD])
    (game / library).unlink()
    services.install_from_archive(game, mod_archive(tmp_path / "more", "Forced", "1.0.0", {library: "MZ forced"}))
    services.disable_mod(game, "Forced")
    write_files(game, {library: "MZ left"})
    before = everything(game)

    with pytest.raises(ConflictError, match=r"left\.dll was put there by hand"):
        services.enable_mod(game, "Forced")

    assert not changes_between(before, everything(game))


def test_a_closed_folder_in_spts_database_stops_a_profile_cleanup(game: Path) -> None:
    """Without the whole database nobody knows which content is SPT's own."""
    set_up(game, adopt=False)
    items = '{"5c0d1b8b86f7744bb2683cfa": {"_id": "5c0d1b8b86f7744bb2683cfa"}}'
    write_files(game, {f"{GOOD}/db/templates/items.json": items})
    services.adopt_mod(game, Path(GOOD))
    write_vanilla_database(game)
    closed = game / "SPT/SPT_Data/database/templates/closed"
    closed.mkdir()
    closed.chmod(0)
    before = everything(game)

    with pytest.raises(NotAGameDirError):
        services.plan_profile_cleanup(game, "Good")

    assert not changes_between(before, everything(game))
    os.chmod(closed, 0o755)
