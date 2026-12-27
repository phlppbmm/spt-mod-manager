"""Recording and taking back the link of a mod, with ``link_mods`` and ``unlink_mod``.

Both only write down what the player says. No file of the game folder changes,
and nothing about the mod but its link looks different afterwards.
"""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from assembly_builder import client_dll
from conftest import forge_trailers
from fixture_types import InstallCommit
from game_sequences import MODS, PLUGINS, legacy_take_out, managed_files, mod_archive, mod_states, write_files
from link_forge import CLIENT, SERVER, LinkForge, Listing, adopt, adopt_halves, links, plugin_files, server_files
from modded_installations import changes_between, everything
from sptmod.core import services
from sptmod.core.errors import CatalogUnavailableError, ConflictError, ModNotFoundError, SptmodError
from sptmod.core.forge.catalog import NoCompatibleVersionError
from sptmod.core.repo import Repo

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)


@pytest.fixture
def cool(link_game: Path, link_forge: LinkForge) -> Listing:
    """The mod Cool on the Forge, next to one called Other, and adopted in the game folder."""
    listing = link_forge.list_mod(7, "Cool", guid="com.acme.cool")
    link_forge.publish(listing, "1.0.0")
    link_forge.publish(listing, "6.0.2")
    link_forge.list_mod(8, "Other")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Cool", client_dll("com.acme.cool", "Cool", "6.0.2.0"), config="mine"))
    return listing


def _steps(root: Path) -> list[str]:
    """Return the recorded steps, newest first."""
    return [commit.hash for commit in services.history(root)]


@pytest.mark.parametrize("state", ["active", "disabled"])
def test_a_link_changes_nothing_but_the_link(
    link_game: Path, link_forge: LinkForge, cool: Listing, state: str
) -> None:
    """Files, version, state, date and file list stay, also of a disabled mod.

    The Forge calls the version 6.0.2 and the DLL 6.0.2.0, so its version ID is
    known. The link says when nothing was installed, hence the date stays.
    """
    if state == "disabled":
        services.disable_mod(link_game, "Cool")
    files = everything(link_game)
    (before,) = services.list_mods(link_game, include_all=True)
    own = services.mod_files(link_game, "Cool") if state == "active" else []

    (linked,) = services.link_mods(link_game, [services.ModLink("cool", cool.mod_id)], db_path=link_forge.db_path)

    (after,) = services.list_mods(link_game, include_all=True)
    assert after == replace(before, forge_id="7", forge_version_id="701")
    assert linked == after
    assert not changes_between(files, everything(link_game))
    assert (services.mod_files(link_game, "Cool") if state == "active" else []) == own


@pytest.mark.parametrize(
    ("version", "version_id"),
    [("1.0.0", "700"), ("v6.0.2", "701"), ("6.0.3", ""), ("nightly", "702"), ("weekly", "")],
)
def test_the_version_is_recognised_where_the_forge_has_it(
    link_game: Path, link_forge: LinkForge, version: str, version_id: str
) -> None:
    """An equal version, also one written differently, gets its Forge ID and others none."""
    listing = link_forge.list_mod(7, "Cool")
    for published in ("1.0.0", "6.0.2", "nightly"):
        link_forge.publish(listing, published)
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Cool", b"MZ"), version=version)

    link_forge.link(link_game, "Cool", listing)

    (mod,) = services.list_mods(link_game)
    assert (mod.version, mod.forge_version_id) == (version, version_id)


@pytest.mark.parametrize("operation", ["link", "unlink"])
def test_it_works_while_files_wait_to_be_recorded(
    link_game: Path, link_forge: LinkForge, cool: Listing, operation: str
) -> None:
    """Edited settings and a mod copied in by hand are no obstacle and stay exactly as pending."""
    write_files(
        link_game,
        {f"{PLUGINS}/Cool/config.txt": "edited", f"{MODS}/ByHand/mod.js": "x", "BepInEx/config/new.cfg": "new"},
    )
    files, pending = everything(link_game), services.status(link_game)

    if operation == "link":
        link_forge.link(link_game, "Cool", cool)
    else:
        services.unlink_mod(link_game, "Cool")

    assert services.status(link_game) == pending
    assert not changes_between(files, everything(link_game))


def test_the_same_link_again_records_nothing(link_game: Path, link_forge: LinkForge, cool: Listing) -> None:
    """Confirming twice is one answer."""
    link_forge.link(link_game, "Cool", cool)
    steps = _steps(link_game)

    (mod,) = services.link_mods(link_game, [services.ModLink("Cool", 7)], db_path=link_forge.db_path)

    assert mod.forge_id == "7"
    assert _steps(link_game) == steps


def test_linking_nothing_records_nothing(link_game: Path, link_forge: LinkForge, cool: Listing) -> None:
    """An empty answer is none."""
    del cool
    steps = _steps(link_game)

    assert services.link_mods(link_game, [], db_path=link_forge.db_path) == []
    assert _steps(link_game) == steps


def test_a_wrong_link_is_replaced(link_game: Path, link_forge: LinkForge, cool: Listing) -> None:
    """Linking a linked mod to another Forge mod corrects the link, version ID included."""
    link_forge.link(link_game, "Cool", cool)

    (mod,) = services.link_mods(link_game, [services.ModLink("Cool", 8)], db_path=link_forge.db_path)

    assert (mod.forge_id, mod.forge_version_id) == ("8", "")
    assert links(link_game) == {"Cool": "8"}


@pytest.mark.parametrize(
    ("wrong", "error"),
    [
        pytest.param(services.ModLink("Second", 999), NoCompatibleVersionError, id="unknown-forge-id"),
        pytest.param(services.ModLink("Nobody", 8), ModNotFoundError, id="unknown-mod"),
        pytest.param(services.ModLink("Gone", 8), ModNotFoundError, id="removed-mod"),
        pytest.param(services.ModLink("Second", 7), ConflictError, id="same-as-another-client-mod"),
    ],
)
def test_one_wrong_link_stops_all_of_them(
    link_game: Path, link_forge: LinkForge, cool: Listing, wrong: services.ModLink, error: type[SptmodError]
) -> None:
    """The right link before the wrong one is not recorded either."""
    for name in ("Second", "Gone"):
        adopt(link_game, plugin_files(name, b"MZ"))
    services.remove_mod(link_game, "Gone")
    steps = _steps(link_game)

    with pytest.raises(error):
        services.link_mods(link_game, [services.ModLink("Cool", cool.mod_id), wrong], db_path=link_forge.db_path)

    assert links(link_game) == {"Cool": "", "Second": ""}
    assert _steps(link_game) == steps


def test_two_mods_that_are_no_halves_cannot_share_a_link(
    link_game: Path, link_forge: LinkForge, cool: Listing
) -> None:
    """A second mod of the same kind is refused in a later call too, and the message names the first."""
    link_forge.link(link_game, "Cool", cool)
    adopt(link_game, plugin_files("Second", b"MZ"))

    with pytest.raises(ConflictError, match="Second cannot be linked to the same Forge mod as Cool"):
        link_forge.link(link_game, "Second", cool)

    assert links(link_game) == {"Cool": "7", "Second": ""}


def test_both_halves_of_a_mod_can_be_linked_to_it_at_once(link_game: Path, link_forge: LinkForge) -> None:
    """Server and client half share the link; each answer is a step of its own."""
    adopt_halves(link_game, link_forge)
    steps = _steps(link_game)

    linked = services.link_mods(
        link_game, [services.ModLink(name, 7) for name in (SERVER, CLIENT)], db_path=link_forge.db_path
    )

    assert [mod.name for mod in linked] == [SERVER, CLIENT]
    assert links(link_game) == {SERVER: "7", CLIENT: "7"}
    assert _steps(link_game)[2:] == steps


def test_linking_needs_the_mod_list(link_game: Path, link_forge: LinkForge) -> None:
    """Without a usable mod list nobody can tell whether the Forge mod exists."""
    adopt(link_game, plugin_files("Cool", b"MZ"))
    link_forge.db_path.mkdir()

    with pytest.raises(CatalogUnavailableError):
        services.link_mods(link_game, [services.ModLink("Cool", 7)], db_path=link_forge.db_path)

    assert links(link_game) == {"Cool": ""}


def test_unlinking_takes_the_link_away_and_nothing_else(
    link_game: Path, link_forge: LinkForge, cool: Listing
) -> None:
    """The mod is as before the link; doing it twice records one answer."""
    (before,) = services.list_mods(link_game)
    link_forge.link(link_game, "Cool", cool)
    files = everything(link_game)

    mod = services.unlink_mod(link_game, "COOL")

    steps = _steps(link_game)
    assert [mod] == services.list_mods(link_game) == [before]
    assert not changes_between(files, everything(link_game))
    assert services.unlink_mod(link_game, "Cool") == before
    assert _steps(link_game) == steps


@pytest.mark.parametrize("name", ["Nobody", "Gone"])
def test_a_mod_that_is_not_there_cannot_be_unlinked(
    link_game: Path, link_forge: LinkForge, cool: Listing, name: str
) -> None:
    """Neither an unknown nor a removed mod can be answered for."""
    del link_forge, cool
    adopt(link_game, plugin_files("Gone", b"MZ"))
    services.remove_mod(link_game, "Gone")

    with pytest.raises(ModNotFoundError):
        services.unlink_mod(link_game, name)


def _disable(root: Path, _: Path) -> None:
    services.disable_mod(root, "Cool")


def _enable(root: Path, _: Path) -> None:
    services.disable_mod(root, "Cool")
    services.enable_mod(root, "Cool")


def _reinstall(root: Path, work: Path) -> None:
    services.remove_mod(root, "Cool")
    services.install_from_archive(root, mod_archive(work, "Cool", "1.0.0", {}))


def _install_over(root: Path, work: Path) -> None:
    services.install_from_archive(root, mod_archive(work, "Cool", "1.5.0", {}), force=True)


@pytest.mark.parametrize("change", [_disable, _enable, _reinstall, _install_over])
def test_a_declined_mod_is_never_asked_about_again(
    link_game: Path, link_forge: LinkForge, tmp_path: Path, change: Callable[[Path, Path], None]
) -> None:
    """The answer outlives whatever happens to the mod, and can still be changed by hand."""
    listing = link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    services.install_from_archive(link_game, mod_archive(tmp_path / "first", "Cool", "1.0.0", {}))
    services.unlink_mod(link_game, "Cool")

    change(link_game, tmp_path / "second")

    assert link_forge.suggest(link_game) == services.LinkSuggestions()
    link_forge.link(link_game, "Cool", listing)
    assert links(link_game) == {"Cool": "7"}


def test_the_last_answer_counts(link_game: Path, link_forge: LinkForge, cool: Listing) -> None:
    """Declined, linked and declined again leaves the mod without a link and without a question."""
    services.unlink_mod(link_game, "Cool")
    link_forge.link(link_game, "Cool", cool)
    assert links(link_game) == {"Cool": "7"}

    services.unlink_mod(link_game, "Cool")

    assert links(link_game) == {"Cool": ""}
    assert not link_forge.suggest(link_game).suggestions


def test_a_folder_from_before_links_gets_suggestions(
    clean_repo: Repo, link_forge: LinkForge, install_commit: InstallCommit
) -> None:
    """Mods an older version adopted carry neither link nor GUID, and are found by their DLLs.

    One that came from the Forge has its ID and is not asked about.
    """
    link_forge.list_mod(7, "Cool Mod", guid="com.acme.cool")
    link_forge.list_mod(8, "Loaded")
    link_forge.sync(clean_repo.path)
    files = plugin_files("Odd", client_dll("com.acme.cool", "Cool", "6.0.2.0"))
    install_commit(clean_repo, "Odd", "1.0.0", files=files)
    install_commit(clean_repo, "Loaded", minute=2, **forge_trailers("8"))

    (found,) = link_forge.suggest(clean_repo.path).suggestions

    assert links(clean_repo.path) == {"Odd": "", "Loaded": "8"}
    assert (found.name, found.candidates[0].mod_id, found.clear) == ("Odd", 7, True)


@pytest.mark.parametrize("answer", ["link", "unlink"])
def test_leftovers_of_an_older_version_still_go_after_an_answer(
    link_game: Path, link_forge: LinkForge, answer: str
) -> None:
    """Files an older version brought back by mistake are cleaned up whatever was linked since.

    They stay only where a mod was installed after them. An answer about a mod
    that was there before is no such thing.
    """
    neighbour = link_forge.list_mod(9, "Neighbour")
    listing = link_forge.list_mod(7, "Cool")
    link_forge.publish(listing, "1.0.0", server_files("Cool", b"MZ 1", old="1"))
    link_forge.sync(link_game)
    for name in ("Neighbour", "Extra"):
        adopt(link_game, plugin_files(name, b"MZ"))
    link_forge.install(link_game, listing)
    link_forge.publish(listing, "2.0.0", server_files("Cool", b"MZ 2"))
    link_forge.update(link_game, "Cool")
    legacy_take_out(link_game, "Cool", "disabled")
    assert (link_game / MODS / "Cool/old.txt").exists()

    if answer == "link":
        link_forge.link(link_game, "Neighbour", neighbour)
    else:
        services.unlink_mod(link_game, "Neighbour")
    services.disable_mod(link_game, "Extra")

    assert not [path for path in managed_files(link_game) if path.startswith(f"{MODS}/Cool")]
    assert mod_states(link_game)["Cool"] == ("2.0.0", "disabled")
