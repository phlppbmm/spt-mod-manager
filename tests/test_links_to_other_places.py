"""Folders of the game that are links: what lies behind them is never changed.

A player keeps a mod, a part of it or all plugins somewhere else and puts a
link in the game folder. An operation that would write or delete behind such a
link is refused, forced or not, and the message names the link. Undoing an
interrupted operation leaves such a place out and says so.
"""

from pathlib import Path

import pytest
import respx

from after_a_crash import DROPPED, build_game, disable_neighbour, settle
from fault_injection import Scenario, interrupt_halfway
from fixture_types import ClientFactory, MakeArchive
from game_sequences import MODS, PLUGINS, ForgeShelf, managed_files, mod_states, write_files
from introduction import is_plain
from sptmod.core import services
from sptmod.core.errors import ConflictError, SptmodError

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

COOL = f"{PLUGINS}/CoolMod"
OLD = f"{MODS}/CoolMod/old"


@pytest.fixture
def shelf(
    respx_router: respx.MockRouter, client_factory: ClientFactory, db_path: Path, tmp_path: Path
) -> ForgeShelf:
    """A Forge that offers a newer release of CoolMod."""
    return ForgeShelf(respx_router, client_factory(), db_path, tmp_path / "releases")


@pytest.fixture
def elsewhere(tmp_path: Path) -> Path:
    """A folder outside the game with files of the player."""
    folder = tmp_path / "elsewhere"
    write_files(folder, {"own.dll": "MZ my own build", "notes.txt": "mine"})
    return folder


def _move_behind_a_link(folder: Path, place: Path) -> None:
    """Move what is in ``folder`` to ``place`` and put a link in its place."""
    for entry in folder.iterdir() if folder.exists() else ():
        entry.rename(place / entry.name)
    if folder.exists():
        folder.rmdir()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(place)


@pytest.mark.parametrize(
    ("link", "shipped", "force"),
    [
        pytest.param("Dev", "Dev/new.dll", False, id="mod-folder"),
        pytest.param("Dev", "Dev/own.dll", True, id="mod-folder-forced"),
        pytest.param("Dev/data", "Dev/data/new.dll", False, id="deeper-folder"),
        pytest.param("Dev/data", "Dev/data/own.dll", True, id="deeper-folder-forced"),
    ],
)
def test_no_mod_is_installed_through_a_link_that_was_there_at_setup(
    fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive, elsewhere: Path,
    *, link: str, shipped: str, force: bool,
) -> None:
    """A developer's link to a build folder is in the way of a mod of that name.

    Installing it, also by force, would overwrite the developer's own files,
    which nothing in the game folder could bring back.
    """
    _move_behind_a_link(fake_game_dir / PLUGINS / link, elsewhere)
    game = build_game(fake_game_dir, shelf, make_archive)
    archive = make_archive({f"{PLUGINS}/{shipped}": "MZ from the Forge"}, "zip")
    before, mods = managed_files(elsewhere), mod_states(game)

    with pytest.raises(ConflictError) as refusal:
        services.install_from_archive(game, archive, "Dev", "1.0.0", force=force)

    assert f"{PLUGINS}/{link} is a link" in str(refusal.value)
    assert is_plain(str(refusal.value))
    assert managed_files(elsewhere) == before
    assert mod_states(game) == mods


@pytest.mark.parametrize("operation", ["install", "install-forced", "update", "enable"])
def test_nothing_is_written_once_all_plugins_lie_behind_a_link(
    fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive, elsewhere: Path, *, operation: str
) -> None:
    """The player moves the whole plugins folder away after the setup.

    Every operation that puts files into it is refused, and the moved plugins
    stay exactly as they are.
    """
    game = build_game(fake_game_dir, shelf, make_archive)
    services.remove_mod(game, "Loose")
    if operation == "enable":
        services.disable_mod(game, "CoolMod")
    _move_behind_a_link(game / PLUGINS, elsewhere)
    archive = make_archive({f"{PLUGINS}/Third/third.dll": "MZ"}, "zip")
    before, mods = managed_files(elsewhere), mod_states(game)

    with pytest.raises(ConflictError) as refusal:
        if operation == "update":
            shelf.update(game, "CoolMod", force=True)
        elif operation == "enable":
            services.enable_mod(game, "CoolMod")
        else:
            services.install_from_archive(game, archive, "Third", "1.0.0", force=operation == "install-forced")

    assert f"{PLUGINS} is a link" in str(refusal.value)
    assert is_plain(str(refusal.value))
    assert managed_files(elsewhere) == before
    assert mod_states(game) == mods


def test_no_update_is_written_behind_a_link_inside_the_mod(
    fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive, elsewhere: Path
) -> None:
    """One folder of an installed mod became a link, and the next release has files in it."""
    game = build_game(fake_game_dir, shelf, make_archive)
    link = f"{MODS}/CoolMod/new"
    _move_behind_a_link(game / link, elsewhere)
    before, mods = managed_files(elsewhere), mod_states(game)

    with pytest.raises(ConflictError) as refusal:
        shelf.update(game, "CoolMod")

    assert f"{link} is a link" in str(refusal.value)
    assert is_plain(str(refusal.value))
    assert managed_files(elsewhere) == before
    assert mod_states(game) == mods


@pytest.mark.parametrize("link", [PLUGINS, COOL], ids=["all-plugins", "mod-folder"])
def test_disabling_a_mod_that_lies_behind_a_link_deletes_nothing_there(
    fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive, elsewhere: Path, *, link: str
) -> None:
    """The player moved the mod away; whatever sptmod answers, its files stay.

    There may be nothing left to delete in the game folder itself, so only the
    outcome counts here: no file behind the link changes, and a refusal is
    worded for a player.
    """
    game = build_game(fake_game_dir, shelf, make_archive)
    _move_behind_a_link(game / link, elsewhere)
    before = managed_files(elsewhere)

    answer = "disabled"
    try:
        services.disable_mod(game, "CoolMod")
    except SptmodError as refusal:
        answer = str(refusal)

    assert is_plain(answer)
    assert managed_files(elsewhere) == before


def test_returning_to_setup_takes_a_link_away_and_not_what_lies_behind_it(
    fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive, elsewhere: Path
) -> None:
    """A mod folder from the setup was replaced by a link to another build of the mod.

    The link is what changed since the setup, so it goes and the real folder
    comes back with its files. The other build, which has a file of the same
    name, stays as it is.
    """
    folder = fake_game_dir / PLUGINS / "Dev"
    at_setup = {"own.dll": (b"MZ at setup", False), "data/table.txt": (b"at setup", False)}
    write_files(folder, {path: content for path, (content, _) in at_setup.items()})
    game = build_game(fake_game_dir, shelf, make_archive)
    folder.rename(elsewhere.parent / "put away")
    folder.symlink_to(elsewhere)
    before = managed_files(elsewhere)

    services.restore_setup(game)

    assert not folder.is_symlink()
    assert managed_files(folder) == at_setup
    assert managed_files(elsewhere) == before


@pytest.mark.timeout(120)
def test_undoing_an_interruption_leaves_out_what_lies_behind_a_link(
    fake_game_dir: Path, shelf: ForgeShelf, make_archive: MakeArchive, elsewhere: Path, *, tmp_path: Path
) -> None:
    """After the crash a folder inside the mod is a link to a file of the same name.

    Restoring the mod there would overwrite it. The rest of the mod comes
    back, the player is told which folder was left out, and goes on.
    """
    game = build_game(fake_game_dir, shelf, make_archive)
    rest = {path: file for path, file in managed_files(game).items() if "CoolMod" in path and path != DROPPED}
    write_files(elsewhere, {"dropped.txt": "my own text"})
    before = managed_files(elsewhere)
    interrupt_halfway(
        Scenario(
            template=game,
            operation=lambda root: services.disable_mod(root, "CoolMod"),
            follow_up=disable_neighbour,
            scratch=tmp_path / "scratch",
        )
    )
    (game / DROPPED).unlink(missing_ok=True)
    if (game / OLD).exists():
        (game / OLD).rmdir()
    (game / OLD).parent.mkdir(parents=True, exist_ok=True)
    (game / OLD).symlink_to(elsewhere)

    told, problems = settle(game, disable_neighbour)

    assert not problems
    assert OLD in told
    assert managed_files(elsewhere) == before
    after = managed_files(game)
    assert {path: after.get(path) for path in rest} == rest
