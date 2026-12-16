"""Files of the player next to mods that are linked to the Forge.

Linking records an answer without touching a file, and an update of two halves
changes two mods at once. Neither may make sptmod forget the presets in the
folders of these mods, put them into the folder of a half that is off, or leave
anything behind that blocks the next operation.
"""

from pathlib import Path

import pytest

from game_sequences import MODS, PLUGINS, mod_states, package_json, write_files
from introduction import return_to_setup, set_up
from link_forge import (
    CLIENT,
    SERVER,
    LinkForge,
    Listing,
    adopt,
    adopt_halves,
    client_half,
    content,
    links,
    mod_content,
    server_files,
    server_half,
)
from modded_installations import changed_by_setup, everything
from spt_installation import SERIES_4_1, build_installation
from sptmod.core import services
from sptmod.core.errors import ConflictError

pytestmark = pytest.mark.timeout(60)

SERVER_PRESET, CLIENT_PRESET = f"{MODS}/Cool/Presets/mine.bin", f"{PLUGINS}/Cool/Presets/mine.bin"
PRESETS = {SERVER_PRESET: b"\x00of the server", CLIENT_PRESET: b"\x00of the client"}
SETTINGS = {
    f"{MODS}/Cool/config.txt": b"server settings of 1.0.0",
    f"{PLUGINS}/Cool/config.txt": b"client settings of 1.0.0",
}


def _unowned(root: Path) -> list[Path]:
    """Return the mods and files in the folder that would block the next operation."""
    report = services.status(root)
    return [*(mod.path for mod in report.manual_mods), *report.other_untracked, *report.other_modified]


@pytest.fixture
def halves(link_game: Path, link_forge: LinkForge) -> Path:
    """A game folder with both halves of Cool 1.0.0 adopted and linked, and a preset in each folder."""
    adopt_halves(link_game, link_forge)
    both = [services.ModLink(name, 7) for name in (SERVER, CLIENT)]
    services.link_mods(link_game, both, db_path=link_forge.db_path)
    write_files(link_game, PRESETS)
    return link_game


# --- one adopted mod ----------------------------------------------------------


def _release(version: str) -> dict[str, str | bytes]:
    """Return the files of one version of the server mod Solo, without any settings."""
    return server_files("Solo", version.encode(), data=f"data {version}")


@pytest.fixture
def solo(link_game: Path, link_forge: LinkForge) -> tuple[Path, Listing]:
    """A game folder with Solo 1.0.0 adopted but not linked, a preset next to it, and 2.0.0 on the Forge."""
    listing = link_forge.list_mod(9, "Solo")
    for version in ("1.0.0", "2.0.0"):
        link_forge.publish(listing, version, _release(version))
    link_forge.sync(link_game)
    adopt(link_game, _release("1.0.0"), version="1.0.0")
    write_files(link_game, {f"{MODS}/Solo/Presets/mine.bin": b"\x00mine"})
    return link_game, listing


def test_files_next_to_an_adopted_mod_stay_when_it_is_linked_and_updated(
    solo: tuple[Path, Listing], link_forge: LinkForge
) -> None:
    """The update replaces the files of the mod and nothing else in its folder."""
    root, listing = solo

    link_forge.link(root, "Solo", listing)
    link_forge.update(root, "Solo")

    assert mod_content(root) == {**content(_release("2.0.0")), f"{MODS}/Solo/Presets/mine.bin": b"\x00mine"}
    assert mod_states(root) == {"Solo": ("2.0.0", "updated")}
    assert not _unowned(root)


@pytest.mark.parametrize("answers", [("link",), ("unlink",), ("link", "unlink", "link")], ids="-".join)
def test_an_answer_given_while_the_mod_is_off_does_not_lose_its_files(
    solo: tuple[Path, Listing], link_forge: LinkForge, answers: tuple[str, ...]
) -> None:
    """Disable, answer, enable: the preset is back, and the next release still leaves it alone.

    The answer is the newest entry of a disabled mod, where sptmod looks for
    what it kept. It comes with no files of its own.
    """
    root, listing = solo
    before = mod_content(root)
    services.disable_mod(root, "Solo")
    for answer in answers:
        if answer == "link":
            link_forge.link(root, "Solo", listing)
        else:
            services.unlink_mod(root, "Solo")
    assert not mod_content(root)

    result = services.enable_mod(root, "Solo")

    assert mod_content(root) == before
    assert not result.kept_files
    assert links(root) == {"Solo": "9" if answers[-1] == "link" else ""}
    assert not _unowned(root)
    if answers[-1] == "link":
        link_forge.update(root, "Solo")
        assert mod_content(root) == {**before, **content(_release("2.0.0"))}


# --- two halves with one link -------------------------------------------------


@pytest.mark.parametrize("name", [SERVER, CLIENT], ids=["server", "client"])
def test_updating_both_halves_keeps_the_files_next_to_each(
    halves: Path, link_forge: LinkForge, name: str
) -> None:
    """One update replaces two mods; each preset stays in its folder and belongs to neither mod."""
    link_forge.update(halves, name)

    assert mod_content(halves) == {
        **content({**server_half("2.0.0"), **client_half("2.0.0")}),
        **SETTINGS,
        **PRESETS,
    }
    assert mod_states(halves) == {SERVER: ("2.0.0", "updated"), CLIENT: ("2.0.0", "updated")}
    for half in (SERVER, CLIENT):
        assert {file.path.as_posix() for file in services.mod_files(halves, half)}.isdisjoint(PRESETS)
    assert not _unowned(halves)


@pytest.mark.parametrize(("off", "on"), [(CLIENT, SERVER), (SERVER, CLIENT)], ids=["client-off", "server-off"])
def test_files_of_a_half_that_was_off_during_the_update_come_back_with_it(
    halves: Path, link_forge: LinkForge, off: str, on: str
) -> None:
    """Disable one half, update the other, enable the first again and let it follow.

    While the half is off, its folder stays away, although the release ships
    files for it and the update is one of the same Forge mod.
    """
    folder = {SERVER: f"{MODS}/Cool/", CLIENT: f"{PLUGINS}/Cool/"}
    before = mod_content(halves)
    services.disable_mod(halves, off)

    link_forge.update(halves, on)

    assert not [path for path in mod_content(halves) if path.startswith(folder[off])]
    assert not _unowned(halves)
    services.enable_mod(halves, off)
    after = mod_content(halves)
    assert {path: data for path, data in after.items() if path.startswith(folder[off])} == {
        path: data for path, data in before.items() if path.startswith(folder[off])
    }
    assert {path: after[path] for path in PRESETS} == PRESETS
    assert not _unowned(halves)

    link_forge.update(halves, off)

    assert mod_states(halves) == {SERVER: ("2.0.0", "updated"), CLIENT: ("2.0.0", "updated")}
    assert {path: mod_content(halves)[path] for path in PRESETS} == PRESETS


# --- the new version ships the same file --------------------------------------


def test_a_release_that_ships_the_players_file_replaces_it_only_by_force(
    halves: Path, link_forge: LinkForge
) -> None:
    """The update is refused over the player's preset; forced, the preset is put back when the mod goes.

    That is the rule for every file nobody manages, and it has to hold for the
    half the player did not name as well.
    """
    listing = link_forge.list_mod(7, "Cool", guid="com.acme.cool")
    for version in ("1.0.0", "2.0.0"):
        link_forge.publish(listing, version, {**server_half(version), **client_half(version), CLIENT_PRESET: "theirs"})
    before = mod_content(halves)

    with pytest.raises(ConflictError, match=r"mine\.bin"):
        link_forge.update(halves, SERVER)
    assert mod_content(halves) == before
    assert mod_states(halves) == {SERVER: ("1.0.0", "installed"), CLIENT: ("1.0.0", "installed")}

    link_forge.update(halves, SERVER, force=True)
    updated = mod_content(halves)
    assert updated[CLIENT_PRESET] == b"theirs"
    assert updated[SERVER_PRESET] == PRESETS[SERVER_PRESET]

    services.disable_mod(halves, CLIENT)
    assert mod_content(halves)[CLIENT_PRESET] == PRESETS[CLIENT_PRESET]
    services.disable_mod(halves, SERVER)
    services.enable_mod(halves, SERVER)
    services.enable_mod(halves, CLIENT)
    assert mod_content(halves) == updated


# --- return to setup ----------------------------------------------------------


@pytest.mark.parametrize("is_off", [False, True], ids=["both-on", "client-off"])
def test_the_return_to_setup_keeps_the_links_and_no_file_from_later(
    tmp_path: Path, link_forge: LinkForge, is_off: bool
) -> None:
    """Link, play, switch and update both halves, then go back: the folder of that day, with both links.

    A link says what a mod is, so it outlives the return; presets written later
    do not, whether they lie in the folder or were kept with a half that is off.
    """
    root = build_installation(tmp_path / "game", SERIES_4_1)
    server, client = (
        {path.replace(MODS, f"{SERIES_4_1.runtime}/user/mods"): data for path, data in files.items()}
        for files in (server_half("1.0.0"), client_half("1.0.0"))
    )
    write_files(root, {**server, **client})
    package = f"{SERIES_4_1.runtime}/user/mods/Cool/package.json"
    write_files(root, {package: package_json("Cool", "1.0.0")})
    before = everything(root)
    listing = link_forge.list_mod(7, "Cool", guid="com.acme.cool")
    for version in ("1.0.0", "2.0.0"):
        link_forge.publish(listing, version, {**server_half(version), **client_half(version)})
    link_forge.sync(root)
    set_up(root, adopt=True)
    names = sorted(links(root))
    assert len(names) == 2
    services.link_mods(root, [services.ModLink(name, 7) for name in names], db_path=link_forge.db_path)
    write_files(root, {package.replace("package.json", "mine.bin"): b"\x00later", CLIENT_PRESET: b"\x00later"})
    (client_name,) = (mod.name for mod in services.list_mods(root) if mod.source.startswith(PLUGINS))
    (server_name,) = set(names) - {client_name}
    services.disable_mod(root, client_name)
    link_forge.update(root, server_name)
    if not is_off:
        services.enable_mod(root, client_name)

    return_to_setup(root)

    assert not changed_by_setup(before, root)
    assert links(root) == dict.fromkeys(names, "7")
    assert {mod.name: mod.version for mod in services.list_mods(root)} == dict.fromkeys(names, "1.0.0")
    assert not _unowned(root)
