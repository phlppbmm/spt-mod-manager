"""What ``suggest_links`` takes the unlinked mods of a game folder for.

A suggestion only asks the player something, but a ``clear`` one is linked with
a single confirmation for all of them. So whatever leaves a doubt must not be
clear, and a mod that is none of the Forge's must not be nagged about.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from assembly_builder import client_dll, server_dll
from conftest import invoke_rpc
from game_sequences import MODS, PLUGINS, Files, capture, mod_archive, write_files
from link_forge import TOO_NEW, LinkForge, adopt, detail_url, plugin_files, server_files
from localsource_builds import write_build
from sptmod.core import services

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

type Found = list[tuple[str, list[int], bool]]


def _found(root: Path, forge: LinkForge) -> Found:
    """Return name, candidates and whether it is clear of every suggestion."""
    return [
        (item.name, [candidate.mod_id for candidate in item.candidates], item.clear)
        for item in forge.suggest(root).suggestions
    ]


def test_a_suggestion_tells_everything_the_player_decides_by(link_game: Path, link_forge: LinkForge) -> None:
    """The installed mod and the candidate are described completely, and asking changes nothing."""
    listing = link_forge.list_mod(7, "Cool Mod", guid="com.acme.cool", author="Ada")
    link_forge.publish(listing, "6.1.0")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Something", client_dll("com.acme.cool", "Cool", "6.0.2.0")))
    before = capture(link_game)

    (found,) = link_forge.suggest(link_game).suggestions

    assert found == services.LinkSuggestion(
        name="Something",
        author="",
        installed_version="6.0.2.0",
        source=f"{PLUGINS}/Something",
        candidates=[
            services.LinkCandidate(
                mod_id=7,
                name="Cool Mod",
                author="Ada",
                latest_version="6.1.0",
                detail_url=detail_url(listing),
                reason="identifier",
            )
        ],
        clear=True,
    )
    assert not capture(link_game).differences(before)


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(plugin_files("Odd", client_dll("COM.acme.Cool")), id="plugin-attribute"),
        pytest.param(server_files("Odd", server_dll(stored=["com.acme.cool"])), id="stored-in-a-field"),
        pytest.param(server_files("Odd", server_dll(returned=["com.acme.cool"])), id="returned"),
        pytest.param(
            {f"{PLUGINS}/Odd/Odd.dll": b"MZ", f"{PLUGINS}/Odd/lib/Core.DLL": client_dll("com.acme.cool")},
            id="another-dll-of-the-mod",
        ),
        pytest.param(
            {f"{MODS}/Odd/package.json": '{"name": "Odd", "version": "1.0.0", "guid": "com.acme.cool"}'},
            id="recorded",
        ),
    ],
)
def test_the_identifier_leads_to_the_mod_whatever_it_is_called(
    link_game: Path, link_forge: LinkForge, files: Files
) -> None:
    """A GUID in a client DLL, in a server DLL or recorded at adoption is enough, in any casing.

    The mod of the same name is not suggested then: the identifier knows better.
    """
    link_forge.list_mod(7, "Cool Mod", guid="com.acme.cool")
    link_forge.list_mod(8, "Odd", guid="com.other.odd")
    link_forge.sync(link_game)
    adopt(link_game, files)

    (found,) = link_forge.suggest(link_game).suggestions

    assert [(candidate.mod_id, candidate.reason) for candidate in found.candidates] == [(7, "identifier")]
    assert found.clear


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {
                f"{PLUGINS}/Fork/Fork.dll": client_dll("com.me.fork"),
                f"{PLUGINS}/Fork/Library.dll": client_dll("com.acme.library"),
            },
            id="bundled-library",
        ),
        pytest.param(
            server_files("Fork", server_dll(stored=["com.me.fork", "com.acme.library"])), id="server-mod-storing-both"
        ),
        pytest.param(
            {
                f"{MODS}/Fork/package.json": '{"name": "Fork", "version": "1.0.0", "guid": "com.me.fork"}',
                f"{MODS}/Fork/Fork.dll": server_dll(stored=["com.acme.library"]),
            },
            id="recorded-and-stored",
        ),
    ],
)
def test_a_mod_naming_several_identifiers_is_never_clear(
    link_game: Path, link_forge: LinkForge, files: Files
) -> None:
    """A fork that brings a library or stores its GUID is not that library.

    Linked as such, its next update would replace the fork by the library. The
    suggestion stays, because the one known to the Forge may be the mod's own.
    """
    link_forge.list_mod(7, "Library", guid="com.acme.library")
    link_forge.sync(link_game)
    adopt(link_game, files)

    assert _found(link_game, link_forge) == [("Fork", [7], False)]


def test_a_literal_does_not_count_next_to_a_declared_plugin(link_game: Path, link_forge: LinkForge) -> None:
    """A plugin says what it is, so a GUID in its code is the one of another mod."""
    link_forge.list_mod(7, "Library", guid="com.acme.library")
    link_forge.list_mod(8, "Cool Mod", guid="com.acme.cool")
    link_forge.sync(link_game)
    storing = server_dll(stored=["com.acme.library"])
    adopt(link_game, plugin_files("Fork", client_dll("com.me.fork") + storing))
    adopt(
        link_game,
        {f"{PLUGINS}/Odd/Odd.dll": client_dll("com.acme.cool"), f"{PLUGINS}/Odd/Helper.dll": storing},
    )

    assert _found(link_game, link_forge) == [("Odd", [8], True)]


def test_a_disabled_mod_without_a_recorded_guid_is_never_clear(link_game: Path, link_forge: LinkForge) -> None:
    """Its DLL is gone, and only that could have said that the mod is a fork of the same name."""
    link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    adopt(link_game, server_files("Cool", server_dll(stored=["com.me.fork"])))
    assert _found(link_game, link_forge) == [("Cool", [7], True)]

    services.disable_mod(link_game, "Cool")

    assert _found(link_game, link_forge) == [("Cool", [7], False)]


def test_the_guid_of_a_dependency_is_not_taken_for_the_mod(link_game: Path, link_forge: LinkForge) -> None:
    """A mod that asks for a library is not suggested to be that library, on either side."""
    link_forge.list_mod(7, "Library", guid="com.needed.library")
    link_forge.sync(link_game)
    adopt(link_game, server_files("ServerSide", server_dll(passed_on=["com.needed.library"])))
    adopt(link_game, plugin_files("ClientSide", client_dll("com.acme.other")))

    assert link_forge.suggest(link_game) == services.LinkSuggestions()


@pytest.mark.parametrize(
    ("installed", "is_clear"),
    [
        pytest.param("Cool-Mod", False, id="slug"),
        pytest.param("Cool Mod", True, id="equal"),
        pytest.param("cool mod", False, id="casing"),
        pytest.param("CoolMod", False, id="punctuation"),
        pytest.param("Ada-CoolMod", False, id="author-and-name"),
    ],
)
def test_a_name_leads_to_the_mod_and_only_an_equal_one_is_clear(
    link_game: Path, link_forge: LinkForge, installed: str, is_clear: bool
) -> None:
    """Name, slug and author with name are found in any spelling.

    Only the very name is clear; a fork is often called almost like the original.
    """
    link_forge.list_mod(7, "Cool Mod", author="Ada")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files(installed, b"MZ"))

    (found,) = link_forge.suggest(link_game).suggestions

    assert [(candidate.mod_id, candidate.reason) for candidate in found.candidates] == [(7, "name")]
    assert found.clear == is_clear


@pytest.mark.parametrize(
    ("installed", "guid", "is_clear"),
    [
        pytest.param(plugin_files("Cool", client_dll("com.me.cool")), "com.acme.cool", False, id="plugin-differs"),
        pytest.param(
            server_files("Cool", server_dll(stored=["com.me.cool"])), "com.acme.cool", False, id="server-mod-differs"
        ),
        pytest.param(plugin_files("Cool", b"MZ"), "com.acme.cool", True, id="mod-without-one"),
        pytest.param(plugin_files("Cool", client_dll("com.me.cool")), None, True, id="forge-without-one"),
    ],
)
def test_an_equal_name_is_not_clear_when_the_identifiers_differ(
    link_game: Path, link_forge: LinkForge, installed: Files, guid: str | None, is_clear: bool
) -> None:
    """A fork that kept the name and got a GUID of its own is still suggested, but only as a question.

    Where one side has no identifier there is nothing that could differ.
    """
    link_forge.list_mod(7, "Cool", guid=guid)
    link_forge.sync(link_game)
    adopt(link_game, installed)

    assert _found(link_game, link_forge) == [("Cool", [7], is_clear)]


@pytest.mark.parametrize(
    ("installed", "candidates"),
    [
        pytest.param(plugin_files("Twin", b"MZ"), [7, 8], id="same-name"),
        pytest.param(plugin_files("Odd", client_dll("com.acme.twin")), [7, 8], id="same-identifier"),
        pytest.param(plugin_files("Tw", b"MZ"), [], id="part-of-a-name"),
    ],
)
def test_several_candidates_are_all_shown_and_never_clear(
    link_game: Path, link_forge: LinkForge, installed: Files, candidates: list[int]
) -> None:
    """Where the Forge has two fitting mods only the player can tell which it is."""
    for mod_id in (7, 8):
        link_forge.list_mod(mod_id, "Twin", guid="com.acme.twin")
    link_forge.sync(link_game)
    name = adopt(link_game, installed)

    assert _found(link_game, link_forge) == ([(name, candidates, False)] if candidates else [])


@pytest.mark.parametrize(
    ("author", "is_clear"),
    [
        pytest.param("Ada", True, id="same"),
        pytest.param("ada_", True, id="other-spelling"),
        pytest.param("Ada Lovelace", True, id="longer"),
        pytest.param("", True, id="unknown"),
        pytest.param("Bob", False, id="another"),
    ],
)
@pytest.mark.parametrize("guid", ["", "com.acme.cool"], ids=["by-name", "by-identifier"])
def test_another_author_makes_a_suggestion_unclear(
    link_game: Path, link_forge: LinkForge, guid: str, author: str, is_clear: bool
) -> None:
    """A mod of somebody else is probably a fork, also where it kept the GUID."""
    link_forge.list_mod(7, "Cool", guid="com.acme.cool", author="Ada")
    link_forge.sync(link_game)
    package = f'{{"name": "Cool", "version": "1.0.0", "author": "{author}", "guid": "{guid}"}}'
    adopt(link_game, {f"{MODS}/Cool/package.json": package})

    assert _found(link_game, link_forge) == [("Cool", [7], is_clear)]


def test_two_mods_competing_for_one_are_both_unclear(link_game: Path, link_forge: LinkForge) -> None:
    """Two client mods cannot both be the Forge mod, so neither is linked without a look."""
    link_forge.list_mod(7, "Cool", guid="com.acme.cool")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Cool", client_dll("com.acme.cool")))
    adopt(link_game, plugin_files("Cool-backup", client_dll("com.acme.cool")))

    assert _found(link_game, link_forge) == [("Cool", [7], False), ("Cool-backup", [7], False)]


def test_the_two_halves_of_one_mod_are_both_clear(link_game: Path, link_forge: LinkForge) -> None:
    """The server and the client half are found by name, although adopting had to rename one."""
    link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    adopt(link_game, server_files("Cool", b"MZ"))
    adopt(link_game, plugin_files("Cool", b"MZ"))

    assert _found(link_game, link_forge) == [("Cool", [7], True), ("Cool (client)", [7], True)]


def test_three_mods_for_one_are_no_halves(link_game: Path, link_forge: LinkForge) -> None:
    """With two client mods next to the server half nobody knows which is the other half."""
    link_forge.list_mod(7, "Cool", guid="com.acme.cool")
    link_forge.sync(link_game)
    adopt(link_game, server_files("Cool", server_dll(stored=["com.acme.cool"])))
    adopt(link_game, plugin_files("Cool", client_dll("com.acme.cool")))
    adopt(link_game, plugin_files("Old", client_dll("com.acme.cool")))

    assert [clear for *_, clear in _found(link_game, link_forge)] == [False, False, False]


def test_a_forge_mod_that_is_linked_already_is_left_to_its_other_half(link_game: Path, link_forge: LinkForge) -> None:
    """Once the server half is linked the client half is still suggested, a second server mod is not."""
    listing = link_forge.list_mod(7, "Cool", guid="com.acme.cool")
    link_forge.sync(link_game)
    for files in (
        server_files("Cool", server_dll(stored=["com.acme.cool"])),
        plugin_files("Cool", client_dll("com.acme.cool")),
        server_files("CoolCopy", server_dll(stored=["com.acme.cool"])),
    ):
        adopt(link_game, files)

    link_forge.link(link_game, "Cool", listing)

    assert _found(link_game, link_forge) == [("Cool (client)", [7], True)]


def _decline(root: Path, _: LinkForge) -> None:
    services.unlink_mod(root, "Cool")


def _link(root: Path, forge: LinkForge) -> None:
    services.link_mods(root, [services.ModLink("Cool", 7)], db_path=forge.db_path)


def _remove(root: Path, _: LinkForge) -> None:
    services.remove_mod(root, "Cool")


@pytest.mark.parametrize("answer", [_decline, _link, _remove], ids=["declined", "linked", "removed"])
def test_an_answered_or_removed_mod_is_not_asked_about(
    link_game: Path, link_forge: LinkForge, answer: Callable[[Path, LinkForge], None]
) -> None:
    """There is a suggestion before the player decides and none, nor a notice, afterwards."""
    link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Cool", b"MZ"))
    assert _found(link_game, link_forge) == [("Cool", [7], True)]

    answer(link_game, link_forge)

    assert link_forge.suggest(link_game) == services.LinkSuggestions()


def test_the_build_of_a_project_folder_is_never_asked_about(
    link_game: Path, link_forge: LinkForge, tmp_path: Path, local_source_store: Path
) -> None:
    """A mod the player builds is their own, whatever the Forge has under that name.

    The same mod installed from a downloaded archive is asked about.
    """
    link_forge.list_mod(7, "Mine")
    link_forge.list_mod(8, "Loaded")
    link_forge.sync(link_game)
    project = tmp_path / "project"
    write_build(project, "mine.zip", mod_name="Mine")
    services.add_local_source(link_game, project, store_path=local_source_store)
    services.install_local_source(link_game, project, "Mine", store_path=local_source_store)
    services.install_from_archive(link_game, mod_archive(tmp_path / "loaded", "Loaded", "1.0.0", {}))

    assert _found(link_game, link_forge) == [("Loaded", [8], True)]


def test_a_disabled_mod_is_suggested_by_what_is_recorded(link_game: Path, link_forge: LinkForge) -> None:
    """Its files are gone, but the GUID noted at adoption still leads to the Forge mod."""
    link_forge.list_mod(7, "Cool Mod", guid="com.acme.cool")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Odd", client_dll("com.acme.cool")))
    services.disable_mod(link_game, "Odd")

    assert _found(link_game, link_forge) == [("Odd", [7], True)]


def test_mods_whose_dlls_cannot_be_read_are_found_by_name(link_game: Path, link_forge: LinkForge) -> None:
    """A DLL that broke, vanished or was closed since is no obstacle for the others."""
    for mod_id, name in enumerate(("Broken", "Closed", "Gone", "Whole"), 1):
        link_forge.list_mod(mod_id, name)
        adopt(link_game, plugin_files(name, client_dll("com.acme.unknown")))
    link_forge.sync(link_game)
    dlls = {name: link_game / PLUGINS / name / f"{name}.dll" for name in ("Broken", "Closed", "Gone")}
    dlls["Broken"].write_bytes(client_dll("com.acme.unknown")[:20])
    dlls["Closed"].chmod(0)
    dlls["Gone"].unlink()

    assert _found(link_game, link_forge) == [
        ("Broken", [1], True),
        ("Closed", [2], True),
        ("Gone", [3], True),
        ("Whole", [4], True),
    ]


@pytest.mark.parametrize(
    ("releases", "latest"),
    [
        pytest.param([("1.0.0", "^4.0.0"), ("2.0.0", "^4.0.0")], "2.0.0", id="newest"),
        pytest.param([("1.0.0", "^4.0.0"), ("2.0.0", TOO_NEW)], "1.0.0", id="newest-for-this-spt"),
        pytest.param([("1.0.0", TOO_NEW), ("2.0.0", TOO_NEW)], "2.0.0", id="none-for-this-spt"),
        pytest.param([], "", id="none-at-all"),
    ],
)
def test_the_latest_version_is_the_one_for_this_spt(
    link_game: Path, link_forge: LinkForge, releases: list[tuple[str, str]], latest: str
) -> None:
    """A version for another SPT is named only when there is no other."""
    listing = link_forge.list_mod(7, "Cool")
    for version, spt in releases:
        link_forge.publish(listing, version, spt=spt)
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Cool", b"MZ"))

    (found,) = link_forge.suggest(link_game).suggestions

    assert found.candidates[0].latest_version == latest


def test_suggestions_are_sorted_by_name(link_game: Path, link_forge: LinkForge) -> None:
    """The order is that of the names, whatever was adopted first."""
    for mod_id, name in enumerate(("beta", "Alpha", "Gamma"), 1):
        link_forge.list_mod(mod_id, name)
        adopt(link_game, plugin_files(name, b"MZ"))
    link_forge.sync(link_game)

    assert [name for name, *_ in _found(link_game, link_forge)] == ["Alpha", "beta", "Gamma"]


@pytest.mark.parametrize("state", ["missing", "empty", "unopenable"])
@pytest.mark.parametrize("has_mod", [True, False], ids=["unlinked-mod", "nothing-to-look-for"])
def test_without_a_mod_list_there_is_a_notice_and_no_error(
    link_game: Path, link_forge: LinkForge, state: str, has_mod: bool
) -> None:
    """The notice says in plain words what to do, and stays away where no mod would profit."""
    if state == "empty":
        link_forge.sync(link_game)
    if state == "unopenable":
        link_forge.db_path.mkdir()
    if has_mod:
        adopt(link_game, plugin_files("Cool", b"MZ"))

    found = link_forge.suggest(link_game)

    assert found.suggestions == []
    assert ("sync the catalog" in found.notice) == has_mod
    assert bool(found.notice) == has_mod


def test_a_mod_list_that_knows_none_of_the_mods_is_no_reason_for_a_notice(
    link_game: Path, link_forge: LinkForge
) -> None:
    """Nothing fits, which is an ordinary answer."""
    link_forge.list_mod(7, "Unrelated")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files("Homemade", client_dll("com.mine.homemade")))

    assert link_forge.suggest(link_game) == services.LinkSuggestions()


@pytest.mark.parametrize("name", ["---", "!!!"])
def test_a_name_without_letters_fits_nothing(link_game: Path, link_forge: LinkForge, name: str) -> None:
    """Such a name leaves nothing to compare and must not match every other one like it."""
    link_forge.list_mod(7, "???")
    link_forge.sync(link_game)
    adopt(link_game, plugin_files(name, b"MZ"))

    assert link_forge.suggest(link_game) == services.LinkSuggestions()


def test_the_app_gets_the_same_suggestions(link_game: Path, link_forge: LinkForge) -> None:
    """``suggest_links`` answers over RPC with every field of the suggestion."""
    listing = link_forge.list_mod(7, "Cool", author="Ada")
    link_forge.publish(listing, "2.0.0")
    link_forge.sync(link_game)
    write_files(link_game, {f"{MODS}/Cool/package.json": '{"name": "Cool", "version": "1.0.0", "author": "Ada"}'})
    services.adopt_mod(link_game, Path(MODS, "Cool"))

    exit_code, lines = invoke_rpc("suggest_links", {"path": str(link_game)})

    candidate = {"mod_id": 7, "name": "Cool", "author": "Ada", "latest_version": "2.0.0", "reason": "name"}
    suggestion = {"name": "Cool", "author": "Ada", "installed_version": "1.0.0", "source": f"{MODS}/Cool"}
    assert exit_code == 0
    assert lines[-1]["data"] == {
        "suggestions": [
            {**suggestion, "candidates": [{**candidate, "detail_url": detail_url(listing)}], "clear": True}
        ],
        "notice": "",
    }
