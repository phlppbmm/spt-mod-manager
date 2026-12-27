"""What becomes of a link when a mod is switched, removed, shared or set back.

The link belongs to the mod, so it goes where the mod goes: through mod sets
and exported lists, and through the return to setup, which changes files but
not what a mod is.
"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import invoke_rpc
from game_sequences import MODS, mod_states, package_json
from introduction import plan_return, return_to_setup, set_up
from link_forge import CLIENT, SERVER, LinkForge, Listing, adopt, adopt_halves, content, detail_url, links, mod_content
from spt_installation import SERIES_4_1, build_installation
from sptmod.core import services

# Every change waits until the disk has written everything, which a slow one can take seconds for.
pytestmark = pytest.mark.timeout(60)

type Edit = Callable[[Path, LinkForge, Listing], None]


def _link_both(root: Path, forge: LinkForge) -> None:
    """Link both halves to the mod they are."""
    services.link_mods(root, [services.ModLink(name, 7) for name in (SERVER, CLIENT)], db_path=forge.db_path)


def test_a_link_stays_while_the_mod_is_switched_and_goes_with_it(link_game: Path, link_forge: LinkForge) -> None:
    """Disabling and enabling keep the link; a mod of that name installed after removal has none."""
    listing = link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    files = {f"{MODS}/Cool/package.json": package_json("Cool", "1.0.0")}
    adopt(link_game, files)
    link_forge.link(link_game, "Cool", listing)

    services.disable_mod(link_game, "Cool")
    assert links(link_game) == {"Cool": "7"}
    services.enable_mod(link_game, "Cool")
    assert links(link_game) == {"Cool": "7"}
    assert mod_content(link_game) == content(files)
    services.remove_mod(link_game, "Cool")
    assert mod_content(link_game) == {}
    adopt(link_game, files)

    assert links(link_game) == {"Cool": ""}


def test_a_mod_set_keeps_the_halves_of_one_mod_apart(
    link_game: Path, link_forge: LinkForge, mod_set_store: Path
) -> None:
    """Both entries of the set have the same Forge ID and still mean one half each."""
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    services.save_mod_set(link_game, "Both", store_path=mod_set_store)
    services.disable_mod(link_game, CLIENT)
    entries = [services.ModSetEntry("7", SERVER, "1.0.0", False), services.ModSetEntry("7", CLIENT, "1.0.0", True)]
    services.save_mod_set(link_game, "Client only", entries=entries, store_path=mod_set_store)

    applied = services.apply_mod_set(link_game, "Client only", store_path=mod_set_store)

    assert (applied.enabled, applied.disabled) == ([CLIENT], [SERVER])
    states = {name: state for name, (_, state) in mod_states(link_game).items()}
    assert states == {SERVER: "disabled", CLIENT: "enabled"}

    services.apply_mod_set(link_game, "Both", store_path=mod_set_store)

    states = {name: state for name, (_, state) in mod_states(link_game).items()}
    assert states == {SERVER: "enabled", CLIENT: "enabled"}


@pytest.mark.parametrize("is_wanted", [True, False], ids=["wanted", "turned-off"])
def test_a_mod_set_does_not_take_one_half_for_the_missing_other(
    link_game: Path, link_forge: LinkForge, mod_set_store: Path, is_wanted: bool
) -> None:
    """With the client half gone its entry stands for nothing, least of all for the server half.

    Taken for it, a set that turns the client half off would turn off the server half.
    """
    adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)
    entries = [services.ModSetEntry("7", SERVER, "1.0.0", True), services.ModSetEntry("7", CLIENT, "1.0.0", is_wanted)]
    services.save_mod_set(link_game, "Both", entries=entries, store_path=mod_set_store)
    services.remove_mod(link_game, CLIENT)

    plan = services.plan_mod_set(link_game, "Both", store_path=mod_set_store)

    assert [entry.name for entry in plan.missing] == ([CLIENT] if is_wanted else [])
    assert (plan.enable, plan.disable) == ([], [])


def test_a_mod_set_finds_a_linked_mod_under_another_name(
    link_game: Path, link_forge: LinkForge, mod_set_store: Path
) -> None:
    """A set from another player names the mod its way; the Forge ID says which one is meant."""
    listing = link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    adopt(link_game, {f"{MODS}/Cool/package.json": package_json("My Cool", "1.0.0")})
    link_forge.link(link_game, "My Cool", listing)
    entries = [services.ModSetEntry("7", "Cool", "1.0.0", True)]
    services.save_mod_set(link_game, "Shared", entries=entries, store_path=mod_set_store)

    plan = services.plan_mod_set(link_game, "Shared", store_path=mod_set_store)

    assert (plan.missing, plan.unchanged) == ([], ["My Cool"])


def _exported(root: Path, forge: LinkForge, *, client_only: bool = False) -> dict[str, str]:
    """Return the link of every mod in the exported list."""
    text = services.export_mods(root, "json", client_only, db_path=forge.db_path)
    return {entry["name"]: entry["link"] for entry in json.loads(text)["mods"]}


def test_an_exported_list_has_the_page_of_a_linked_mod(link_game: Path, link_forge: LinkForge) -> None:
    """A mod under a name of the player's own gets the address its link leads to."""
    listing = link_forge.list_mod(7, "Cool")
    link_forge.sync(link_game)
    adopt(link_game, {f"{MODS}/Cool/package.json": package_json("My Cool", "1.0.0")})
    assert _exported(link_game, link_forge) == {"My Cool": ""}

    link_forge.link(link_game, "My Cool", listing)

    assert _exported(link_game, link_forge) == {"My Cool": detail_url(listing)}


@pytest.mark.parametrize("client_only", [False, True], ids=["all", "client-only"])
def test_an_exported_list_has_the_page_of_both_halves(
    link_game: Path, link_forge: LinkForge, client_only: bool
) -> None:
    """Both halves are linked, so both have the address, above all in the list for a Fika client."""
    listing = adopt_halves(link_game, link_forge)
    _link_both(link_game, link_forge)

    names = [CLIENT] if client_only else [SERVER, CLIENT]
    assert _exported(link_game, link_forge, client_only=client_only) == dict.fromkeys(names, detail_url(listing))


# --- return to setup ----------------------------------------------------------

GOOD = f"{SERIES_4_1.runtime}/user/mods/Good"
AT_SETUP = {f"{GOOD}/package.json": package_json("Good", "1.0.0").encode(), f"{GOOD}/mod.js": b"at setup"}


@pytest.fixture
def good(tmp_path: Path, link_forge: LinkForge) -> tuple[Path, Listing]:
    """A folder set up with the mod Good adopted, and the Forge mod of that name in a newer version."""
    root = build_installation(tmp_path / "installed", SERIES_4_1)
    for path, text in AT_SETUP.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(text)
    listing = link_forge.list_mod(7, "Good")
    link_forge.publish(listing, "1.0.0")
    link_forge.publish(
        listing,
        "2.0.0",
        {"SPT/user/mods/Good/package.json": package_json("Good", "2.0.0"), "SPT/user/mods/Good/mod.js": "theirs"},
    )
    link_forge.sync(root)
    set_up(root, adopt=True)
    return root, listing


def _good_files(root: Path) -> dict[str, bytes]:
    """Return the files in the folder of the mod."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in (root / GOOD).iterdir()}


@pytest.mark.parametrize("is_linked", [True, False], ids=["linked", "declined"])
def test_an_answer_alone_is_nothing_to_go_back_from(
    good: tuple[Path, Listing], link_forge: LinkForge, is_linked: bool
) -> None:
    """No file changed since setup, so there is nothing to do, and the answer is kept."""
    root, listing = good
    if is_linked:
        link_forge.link(root, "Good", listing)
    else:
        services.unlink_mod(root, "Good")
    steps = len(services.history(root))

    plan = plan_return(root)
    notice = return_to_setup(root)

    assert (plan.going, plan.coming_back) == ([], [])
    assert "Nothing has changed" in notice
    assert len(services.history(root)) == steps
    assert links(root) == {"Good": "7" if is_linked else ""}
    assert not link_forge.suggest(root).suggestions


def test_a_linked_and_updated_mod_comes_back_old_and_linked(
    good: tuple[Path, Listing], link_forge: LinkForge
) -> None:
    """It has the version and files of setup again, with the ID of that version, and can be updated anew."""
    root, listing = good
    link_forge.link(root, "Good", listing)
    link_forge.update(root, "Good")
    assert _good_files(root)[f"{GOOD}/mod.js"] == b"theirs"

    return_to_setup(root)

    (mod,) = services.list_mods(root)
    assert (mod.version, mod.forge_id, mod.forge_version_id) == ("1.0.0", "7", "700")
    assert _good_files(root) == AT_SETUP
    assert link_forge.update(root, "Good").version == "2.0.0"


def test_a_mod_linked_after_the_update_comes_back_without_the_id_of_that_version(
    good: tuple[Path, Listing], link_forge: LinkForge
) -> None:
    """The last answer is about version 2.0.0, so its version ID does not fit the one that returns."""
    root, listing = good
    link_forge.link(root, "Good", listing)
    link_forge.update(root, "Good")
    services.unlink_mod(root, "Good")
    link_forge.link(root, "Good", listing)

    return_to_setup(root)

    (mod,) = services.list_mods(root)
    assert (mod.version, mod.forge_id, mod.forge_version_id) == ("1.0.0", "7", "")


def _answer_for_the_replacement(root: Path, forge: LinkForge, listing: Listing) -> None:
    """Take the link of the Forge mod away and give it back."""
    services.unlink_mod(root, "Good")
    forge.link(root, "Good", listing)


def _leave_the_replacement(root: Path, forge: LinkForge, listing: Listing) -> None:
    """Say nothing about the Forge mod."""
    del root, forge, listing


@pytest.mark.parametrize("answer", [_leave_the_replacement, _answer_for_the_replacement])
def test_a_fork_replaced_by_the_forge_mod_comes_back_as_a_fork(
    good: tuple[Path, Listing], link_forge: LinkForge, answer: Edit
) -> None:
    """Whatever was said about the Forge mod of that name does not count for the fork from setup."""
    root, listing = good
    services.remove_mod(root, "Good")
    link_forge.install(root, listing)
    answer(root, link_forge, listing)
    assert links(root) == {"Good": "7"}

    return_to_setup(root)

    assert links(root) == {"Good": ""}
    assert _good_files(root) == AT_SETUP


def test_a_declined_mod_stays_declined_after_the_return(good: tuple[Path, Listing], link_forge: LinkForge) -> None:
    """The files change back, the question does not come back."""
    root, _ = good
    services.unlink_mod(root, "Good")
    (root / GOOD / "mod.js").write_text("edited since")
    services.disable_mod(root, "Good")

    return_to_setup(root)

    assert _good_files(root) == AT_SETUP
    assert links(root) == {"Good": ""}
    assert link_forge.suggest(root) == services.LinkSuggestions()


def test_the_return_works_twice_with_a_link_in_between(good: tuple[Path, Listing], link_forge: LinkForge) -> None:
    """The state a return leaves is as good a base for the next one as setup was."""
    root, listing = good
    (root / GOOD / "mod.js").write_text("edited since")
    return_to_setup(root)
    link_forge.link(root, "Good", listing)
    services.remove_mod(root, "Good")

    return_to_setup(root)

    assert links(root) == {"Good": "7"}
    assert _good_files(root) == AT_SETUP


def test_the_history_names_the_answers(good: tuple[Path, Listing], link_forge: LinkForge) -> None:
    """The app shows each answer as a step of the mod, in plain words."""
    root, listing = good
    link_forge.link(root, "Good", listing)
    services.unlink_mod(root, "Good")

    _, lines = invoke_rpc("history", {"path": str(root), "name": "Good"})

    subjects = [commit["subject"] for commit in lines[-1]["data"]]
    assert subjects[:2] == ["mod: Good not linked to the Forge", "mod: Good linked to Good on the Forge"]
